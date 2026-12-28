"""The exchange with the progress page: per-page records, the plan of what to write to the DB, whether the page's updater
is running, and notifications to the main session.

- Registration: for each artifact (slug), this machine records the runs shown on that page and the owner's user id.
- Status: split into parts (parts.py). Only parts whose content changed are uploaded as artifact assets, and the DB holds
  the map from part name to asset id. The content behind an id never changes, so one write of the reference document
  switches old to new and parts of different versions never mix.
- Replies: only the items of changed requests are written to a document per viewer. Anyone who can view the page can read
  an asset whose URL they know, so replies are not put in assets.
- File contents: only files the owner opened become assets, and the id is written only in the replies to the owner (status).
  Other people cannot read them because they do not know the id.
- Uploads and DB writes are done by the page's updater (an agent that can use the MCP tools). This module only decides
  the content and the versions (ifVersion).
- Notifications: the periodic step sends one combined message, only when the main session needs to act. notifier.py sends it.

Shapes of the DB documents (<run> is a run id):
  requests/<viewer id>   {<request id>: request}. Written by the page. Cancelled and cleared requests become null
  status/<viewer id>     {<request id>: state of acceptance and application, and the result}
  runs/<run>             {title, rev, parts: {<part name>: asset id}}. Only the changed parts are written
"""
from __future__ import annotations

import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from . import changes, config, i18n, names, notifier, pace, packing, places, parts as parts_module
from .i18n import msg, t
from .ops import OPEN_STATES
from .queue import read_json, write_json

MAX_OPS = 50            # cap on ops in one db_write
MAX_UPLOADS = 25        # cap on files in one upload_asset
MAX_UPLOAD_BYTES = 60 << 20  # keeps one upload_asset within its size limit (64 MiB)
MIN_DELETES = 10        # assets deleted per round; more when they pile up, up to MAX_DELETES
MAX_DELETES = 25
AIM_SECONDS = 600       # a status still not fully sent after this many seconds is rebuilt from the current one (uploaded parts are reused)
REPLY_BYTES = 12_000    # rough size of the replies in one db_write; the updater copies them out, so keep it small and leave the rest for the next round
MAX_STATUS_BYTES = 240_000   # cap on the size of status/<viewer id> (one DB document holds up to 256 KiB)
STATE_KEYS = {'state', 'result', 'closed_at', 'waiting', 'why', 'asset', 'size', 'mtime', 'asking'}   # the fields of a reply that change as the request progresses
PASTED_DAYS = 7         # days to keep replies to pasted requests
OPEN_KEEP = 30          # opened files kept per viewer; assets are deleted from the oldest
OPEN_DAYS = 7           # days to keep the content of an opened file
CLOSED_KEEP = 10        # finished requests kept per viewer
RUNNING_SECONDS = 180   # the updater counts as running while its last beat is newer than this
SESSION_SECONDS = 15    # how often the state of the main session is read while something waits for it
OPEN_OP_SECONDS = 3600  # a request still open this long after it was accepted no longer keeps the updater running
SLUG = re.compile(r'[A-Za-z0-9_-]{1,100}')
DB_ID = re.compile(r'[A-Za-z0-9_.~:@+-]{1,200}')
ASSET_ID = re.compile(r'[A-Za-z0-9_.-]{1,200}')


seconds = pace.seconds


# ---- registration of pages and the records of this machine ----

def _folder():
    return config.state_dir() / 'live'


def _file(slug, kind, ext):
    if not SLUG.fullmatch(slug or ''):
        raise ValueError(t('cli.live.bad_slug', slug=slug))
    return _folder() / f'{kind}-{slug}.{ext}'


def load_memory(slug):
    """The record of one page.
    runs, owner: the registered runs and the owner.
    docs: path of a document in the DB -> version. replies: viewer -> hashes of the replies written (request id -> [state, content of the request]; for a viewer with no entry the DB content is unknown).
    items: run -> part number -> {name, hash, asset}. The number names the uploaded file and is never reused (number is the last one). asset is filled after the upload.
    shown: run -> the status the page is reading (parts and previous are part name -> number; rev, at, title; and the content hashes core, names, whole: core is the gist of events, names the file names in folders, whole everything including the values that come along.
    unknown means the content of the DB reference is unknown and the whole has to be rewritten). revs: rev per run.
    aim: run -> the status being sent (same fields as shown). The reference is written after all parts are uploaded, and on confirmation it becomes shown.
    plan: the plan waiting to be confirmed by --ok. garbage: assets to delete. doubts: assets of discarded records (moved to garbage at the next confirmation).
    updater: the updater's start time, the number of rounds (rounds) and of returns with nothing to do (empties), the time of the last event (event_at) and of the last request from a person (human_at), and so on.
    opens: files opened on the page. request id -> {viewer, run, target, at, taken_at, closed_at, state, result, why, no, size, mtime}. no is a number in files.
    files: number -> {run, target, hash, asset, ops}. Content made into assets. Numbers are shared with items. ops are the requests whose reply carries this asset.
    requests: request ids remaining in the DB's requests. pasted: ids and times of requests that arrived by pasting. rejected: replies to refused requests (they are not in the ledger, so they stay here)."""
    try:
        memory = read_json(_file(slug, 'db', 'json'))
    except (OSError, ValueError):
        memory = {}
    for key, empty in (('runs', []), ('owner', ''), ('docs', {}), ('replies', {}), ('items', {}), ('number', 0), ('shown', {}),
                       ('aim', {}), ('revs', {}), ('plan', {}), ('garbage', []), ('doubts', {}), ('updater', {}), ('requests', {}), ('pasted', {}), ('rejected', {}), ('opens', {}), ('files', {})):
        memory.setdefault(key, empty)
    return memory


@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def editing(slug):
    """Read the record of a page and write it on exit. The updater and the main session both write, so only one process at a time."""
    with locked(_file(slug, 'db', 'lock')):
        memory = load_memory(slug)
        yield memory
        write_json(_file(slug, 'db', 'json'), memory)


def valid_id(value):
    """Is the string usable as the id of a DB document?"""
    return isinstance(value, str) and bool(DB_ID.fullmatch(value)) and value not in {'.', '..'}


def register(slug, owner=None, add=(), remove=()):
    """Register the runs shown on a page and the owner's user id. The next round deletes the references and assets of unregistered runs."""
    if owner is not None and not valid_id(owner):
        raise ValueError(t('cli.live.bad_user', user=owner))
    with editing(slug) as memory:
        unknown = [run_id for run_id in remove if run_id not in memory['runs']]
        if unknown:
            raise ValueError(t('cli.live.unknown_runs', runs=', '.join(unknown)))
        if owner is not None:
            memory['owner'] = owner
        memory['runs'] = [r for r in memory['runs'] if r not in remove]
        memory['runs'] += [r for r in dict.fromkeys(add) if r not in memory['runs']]
    return {'slug': slug, 'owner': memory['owner'], 'runs': memory['runs']}


def registered(slug):
    """Check the registration and return the record; stop if it is incomplete. After all runs are removed, let it pass so the remaining references can be deleted."""
    memory = load_memory(slug)
    if not memory['owner'] or not any(memory[key] for key in ('runs', 'docs', 'items', 'garbage')):
        raise ValueError(t('cli.live.unregistered', slug=slug, tool=names.TOOL))
    return memory


def all_pages():
    """Slugs of the pages that have runs registered."""
    slugs = [path.stem[len('db-'):] for path in sorted(_folder().glob('db-*.json'))]
    return [slug for slug in slugs if load_memory(slug)['runs']]


def pages_of(run_id):
    """Slugs of the pages that show this run."""
    return [slug for slug in all_pages() if run_id in load_memory(slug)['runs']]


# ---- the page's updater ----

def beat(slug):
    """Record that the updater is running."""
    path = _file(slug, 'updater', 'beat')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def last_beat(slug):
    try:
        return _file(slug, 'updater', 'beat').stat().st_mtime
    except OSError:
        return 0


def running(slug):
    """Is the updater running? After it was told to end it counts as not running, even if the time is new."""
    updater = load_memory(slug)['updater']
    # The main session's own commands (page plan, page versions) write the time too, so the time alone does not tell.
    # An updater is one that called page next (token) or is being started with the brief just printed (briefed)
    known = 'token' in updater or 'briefed' in updater
    return known and not updater.get('stopped') and time.time() - last_beat(slug) < RUNNING_SECONDS


def poke(slug):
    """End the updater's wait. Returns whether the updater is running or has to be started."""
    if not load_memory(slug)['runs']:
        raise ValueError(t('cli.live.unknown_page', slug=slug))
    path = _file(slug, 'poke', 'at')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(time.time_ns()))
    alive = running(slug)
    return {'slug': slug, 'updater': t('cli.live.updater.running') if alive else t('cli.live.updater.needed'), 'updater_running': alive}


def poked(slug):
    """The mark of the last poke (time of the call in nanoseconds)."""
    try:
        return _file(slug, 'poke', 'at').read_text()
    except OSError:
        return ''


def poked_at(mark):
    """The time of a poke mark, in seconds."""
    return int(mark) / 1e9 if mark.isdigit() else 0


# ---- comparing the status ----

def _gone(memory, replies):
    """Documents to delete from the DB. Only the references of registered runs and the documents of viewers who have replies are kept."""
    keep = {'runs/' + r for r in memory['runs']} | {'status/' + v for v in replies}
    return sorted(p for p in memory['docs'] if p not in keep)


def survey(memory, marks, replies, active=(), now=None):
    """See whether there is anything to write. marks is run id -> hashes of the current status, replies is the value of viewer_docs, active the runs with activity.
    events: reasons for events to write now. loose: reasons why the values that come along are due for runs with activity. uploads: runs whose status is sent on writing
    (runs with only such values are sent along when writing for another reason). write: there is something besides status to write to the DB. pending: an event waits for the gap. answered: the replies changed."""
    now = time.time() if now is None else now
    uploads, events, loose, pending = [], [], [], False
    if _unsent(memory):
        events.append(t('cli.live.why.files'))
    for run_id, mark in marks.items():
        shown = memory['shown'].get(run_id) or {}
        age = now - shown.get('at', 0)
        if aimed(memory, run_id, now):
            why = t('cli.live.why.continue')
        elif stale_opens(memory, run_id, mark.get('stamps') or {}):   # a file open on the page is newer: send the list without waiting for the gap
            why = t('cli.live.why.opened')
        elif any(mark.get(key) != shown.get(key) for key in ('core', 'names')):
            pending = True
            why = t('cli.live.why.changed') if age >= seconds('GAP') else ''
        else:
            if mark['whole'] != shown.get('whole') and age >= seconds('LOOSE_GAP'):
                uploads.append(run_id)
                if run_id in active:
                    loose.append(t('cli.live.why.loose'))
            continue
        if why:
            uploads.append(run_id)
            events.append(why)
    answered = write = bool(_reply_ops(memory, replies)[0])
    if write:
        events.append(t('cli.live.why.replies'))
        # send the values that results of requests produced (usage read again, and so on) along with the replies
        uploads += [r for r, mark in marks.items() if r not in uploads and mark['whole'] != (memory['shown'].get(r) or {}).get('whole') and now - (memory['shown'].get(r) or {}).get('at', 0) >= seconds('GAP')]
    if _gone(memory, replies) or _missing(memory):
        write = True
        events.append(t('cli.live.why.references'))
    unique = lambda items: tuple(dict.fromkeys(items))
    return {'uploads': uploads, 'files': _unsent(memory), 'write': write, 'answered': answered, 'pending': pending or bool(events),
            'events': unique(events), 'loose': unique(loose)}


def _missing(memory):
    """Runs that have a fully sent status but no reference in the DB (when the DB was recreated)."""
    return [r for r in memory['runs'] if (memory['shown'].get(r) or {}).get('parts') and 'runs/' + r not in memory['docs']]


# ---- parts of the status ----

def aimed(memory, run_id, now=None):
    """The status being sent (None if there is none or it was started long ago)."""
    aim = memory['aim'].get(run_id)
    return aim if aim and (now or time.time()) - aim['at'] < AIM_SECONDS else None


def _left(memory, run_id):
    """Numbers of the parts not uploaded yet. base goes last, so parts that rarely change are sent first."""
    items, aim = memory['items'].get(run_id, {}), memory['aim'].get(run_id) or {'parts': {}}
    return [no for no in aim['parts'].values() if not items[no]['asset']]


def upload_path(folder, no):
    """The file that is uploaded as an asset. Its content is packed (packing.py), the form the page reads from /_blob/<id>."""
    return folder / f'{no}.txt'


def files_ready(memory, run_id, folder):
    """Do the files of the parts not sent yet remain?"""
    return all(upload_path(folder, no).exists() for no in _left(memory, run_id))


def ready(memory):
    """Is there a status whose parts are all sent and whose reference waits to be written?"""
    return any(r in memory['runs'] and not _left(memory, r) for r in memory['aim'])


def aim(memory, run_id, title, public, marks, folder, trees=None):
    """Decide the status to send next and write the files to upload into folder. Content equal to a current part is not uploaded again.
    Parts stay the same until one status has been sent, even if the ledger changes (so writing always ends, even with more parts than one round can send)."""
    items = memory['items'].setdefault(run_id, {})
    now = {}
    for parts in ((memory['shown'].get(run_id) or {}).get('parts') or {}, (memory['aim'].get(run_id) or {}).get('parts') or {}):
        now |= {name: no for name, no in parts.items() if items[no]['asset']}

    def before(name):
        try:
            return packing.unpack_text(upload_path(folder, now[name]).read_text(encoding='utf-8'))
        except (KeyError, OSError, ValueError):
            return None
    chosen = {}
    for name, text in parts_module.cut(public, before, trees).items():
        mark = text and hashlib.sha256(text.encode()).hexdigest()[:20]
        if text is None or name in now and items[now[name]]['hash'] == mark:
            chosen[name] = now[name]
            continue
        memory['number'] += 1
        chosen[name] = no = str(memory['number'])
        items[no] = {'name': name, 'hash': mark, 'asset': ''}
        upload_path(folder, no).write_text(packing.pack_text(text), encoding='utf-8')
    # The page drops a status with a smaller rev. Never below the clock, so losing the records of this machine does not reuse an earlier number
    memory['revs'][run_id] = max(memory['revs'].get(run_id, 0) + 1, int(time.time()))
    memory['aim'][run_id] = {'parts': chosen, 'rev': memory['revs'][run_id], 'title': title, 'at': time.time(), **{k: marks.get(k) for k in ('core', 'names', 'whole')}}
    for op_id, stamp in stale_opens(memory, run_id, marks.get('stamps') or {}).items():
        memory['opens'][op_id]['told'] = stamp
    _tidy(memory, run_id)


def _tidy(memory, run_id):
    """Drop from items everything but the parts the page reads (current and previous) and the parts being sent, and queue the assets for deletion.
    The previous parts stay because a page that got the reference change late still reads them."""
    shown, items = memory['shown'].get(run_id) or {}, memory['items'].get(run_id, {})
    keep = {*(shown.get('parts') or {}).values(), *(shown.get('previous') or {}).values(), *(memory['aim'].get(run_id) or {'parts': {}})['parts'].values()}
    gone = [items.pop(no)['asset'] for no in [n for n in items if n not in keep]]
    used = {item['asset'] for item in items.values()}   # do not delete an asset in use, even when the same content got the same id
    memory['garbage'] += [asset for asset in gone if asset and asset not in used]
    if not items:
        memory['items'].pop(run_id, None)


# ---- replies ----

def _short(entry):
    args = entry.get('args') or {}
    return entry | {'text': i18n.clip(entry.get('text'), 200), 'result': i18n.clip(entry.get('result'), 200),
                    'args': args if len(json.dumps(args, ensure_ascii=False)) <= 500 else {}}


def _is_open(entry):
    return entry.get('state') in OPEN_STATES


def _bytes(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


def _fit(entries):
    """Fit into one document. If too large, cut the texts, then reduce finished requests to their state only (no request is left without a reply).
    If still too large, drop from the oldest (finished ones first)."""
    if _bytes(entries) <= MAX_STATUS_BYTES:
        return entries
    entries = {op_id: _short(entry) for op_id, entry in entries.items()}
    if _bytes(entries) > MAX_STATUS_BYTES:
        # merge keeps the fields that are not written, so large fields are overwritten with null
        small = lambda e: {k: e.get(k) for k in ('run', 'kind', 'state')} | {'text': None, 'result': None, 'args': None}
        entries = {i: e if _is_open(e) else small(e) for i, e in entries.items()}
    for op_id in sorted(entries, key=lambda i: (_is_open(entries[i]), entries[i].get('closed_at') or entries[i].get('taken_at') or '')):
        if _bytes(entries) <= MAX_STATUS_BYTES:
            break
        del entries[op_id]
    return entries


def _picked(memory, viewer, entries):
    """Requests returned to a viewer: open ones, ones the page waits a reply for (still in the DB's requests, or arrived by pasting), and recently finished ones."""
    closed = sorted((i for i, e in entries.items() if not _is_open(e)), key=lambda i: entries[i].get('closed_at') or '')
    keep = set(memory['requests'].get(viewer, [])) | set(memory['pasted'].get(viewer, {})) | set(closed[-CLOSED_KEEP:])
    return {i: e for i, e in entries.items() if _is_open(e) or i in keep}


def viewer_docs(slug, memory, rows):
    """Replies to requests (viewer id -> {request id: reply}). rows is run id -> list of requests (ops.Store.rows).
    Requests added without going through the page are treated as the owner's."""
    entries = {}
    for run_id, items in rows.items():
        asked = questions(run_id)
        for row in items:
            page = row.get('page')
            viewer = row.get('by') if page == slug else '' if page else memory['owner']
            if not valid_id(viewer):
                continue
            # every field is written even when empty (merge keeps the previous value of a field that is not written)
            entries.setdefault(viewer, {})[row['id']] = {'run': run_id} | {
                k: row.get(k) for k in ('kind', 'target', 'args', 'text', 'at', 'state', 'result', 'taken_at', 'closed_at', 'host', 'waiting')} | {
                'asking': _asking(row, asked, viewer == memory['owner'])}
    for viewer, items in memory['rejected'].items():
        for op_id, entry in items.items():
            entries.setdefault(viewer, {}).setdefault(op_id, entry)
    picked = {viewer: _picked(memory, viewer, items) for viewer, items in entries.items()}
    for op_id, opened in memory['opens'].items():
        if opened['run'] in rows:
            asset = (memory['files'].get(opened['no']) or {}).get('asset', '')
            picked.setdefault(opened['viewer'], {})[op_id] = {k: opened[k] for k in ('run', 'target', 'at', 'taken_at', 'closed_at', 'state', 'result', 'why', 'size', 'mtime')} | {k: opened.get(k, '') for k in ('format', 'via')} | {'kind': FILE_OPEN, 'asset': asset}
    return {viewer: _fit(items) for viewer, items in picked.items()}


# ---- waiting for the user's answer ----

def _questions_file(run_id):
    return _folder() / f'asking-{run_id}.json'


def questions(run_id):
    """What the main session asked the user before it goes on with a request (request id -> question). Kept on this machine, where the session and the page's updater are."""
    try:
        found = read_json(_questions_file(run_id))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def set_question(run_id, op_id, text=''):
    """Record the question about a request, or remove it (empty text)."""
    _folder().mkdir(parents=True, exist_ok=True)
    with locked(_folder() / 'asking.lock'):
        found = {k: v for k, v in questions(run_id).items() if k != op_id} | ({op_id: text} if text else {})
        if found:
            write_json(_questions_file(run_id), found)
        else:
            _questions_file(run_id).unlink(missing_ok=True)


def _asking(row, asked, owner):
    """Why an open request that the agent handles waits for the user, or ''. Only the owner is told, who is the one to answer."""
    if not owner or row.get('state') not in OPEN_STATES or row.get('handler') != 'agent':
        return ''
    if text := asked.get(row['id']):
        return text
    return {'permission': msg('msg.op.session_permission'), 'input': msg('msg.op.session_input')}.get(session_state(), '')


_session = {'at': 0.0, 'key': None, 'state': ''}


def session_state():
    """What the main session does, as `claude agents --json` tells: idle, busy, permission (waits for the user to allow something),
    input (waits for another answer), or '' when unknown. Read again after SESSION_SECONDS."""
    target = '' if config.notify_command() else notify_target()
    if not target:
        return ''
    if _session['key'] != target or time.monotonic() - _session['at'] >= SESSION_SECONDS:
        found = next((a for a in notifier.sessions() if a['sessionId'] == target), {})
        state = found.get('status')
        if state == 'waiting':
            state = 'permission' if found.get('waitingFor') in ('permission prompt', 'sandbox request') else 'input'
        _session.update(at=time.monotonic(), key=target, state=state if state in ('idle', 'busy', 'permission', 'input') else '')
    return _session['state']


# ---- files opened on the page ----

FILE_OPEN = 'file.open'


def _unsent(memory):
    """Numbers of the files not uploaded yet."""
    return [no for no, item in memory['files'].items() if not item['asset']]


def stale_opens(memory, run_id, stamps):
    """Opened files updated after they were sent (request id -> current [size, mtime]). Ones already told through the list are left out."""
    now = {i: stamps.get(o['target']) for i, o in memory['opens'].items() if o['run'] == run_id and o['state'] == 'applied'}
    return {i: stamp for i, stamp in now.items() if stamp and stamp != [memory['opens'][i]['size'], memory['opens'][i]['mtime']] and stamp != memory['opens'][i].get('told')}


def open_file(memory, viewer, op_id, item, found, folder):
    """Record a file opened on the page. found is the value of files.read, or why it could not be read (files.Unreadable). If the same content was sent before, its asset is used."""
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    text = lambda key, size: (item[key] if isinstance(item.get(key), str) else '')[:size].encode('utf-8', 'replace').decode()
    opened = {'viewer': viewer, 'run': item['run'], 'target': text('target', 1000), 'at': text('at', 40), 'taken_at': stamp, 'closed_at': '',
              'state': 'accepted', 'result': '', 'why': '', 'no': '', 'size': 0, 'mtime': 0, 'format': '', 'via': ''}
    memory['opens'].pop(op_id, None)      # keep newer records later in the order
    memory['opens'][op_id] = opened
    if not isinstance(found, dict):
        opened.update(state='failed', why=found.why, result=found.message, closed_at=stamp)
        return
    opened.update(size=found['size'], mtime=found['mtime'], format=found.get('format', ''), via=found.get('via', ''))
    content = json.dumps({'text': found['text'], 'encoding': found['encoding']}, ensure_ascii=False)
    mark = hashlib.sha256(content.encode('utf-8', 'replace')).hexdigest()[:20]
    same = next((no for no, f in memory['files'].items() if (f['run'], f['target'], f['hash']) == (item['run'], opened['target'], mark)), '')
    if not same:
        memory['number'] += 1
        same = str(memory['number'])
        memory['files'][same] = {'run': item['run'], 'target': opened['target'], 'hash': mark, 'asset': '', 'ops': []}
        upload_path(folder, same).write_text(packing.pack_text(content), encoding='utf-8')
    opened['no'] = same
    memory['files'][same]['ops'].append(op_id)
    _close_opens(memory)


def _close_opens(memory):
    """Mark as applied the file requests whose assets are ready."""
    for opened in memory['opens'].values():
        if opened['state'] == 'accepted' and (memory['files'].get(opened['no']) or {}).get('asset'):
            opened.update(state='applied', closed_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))


def tidy_opens(memory, allowed, folder):
    """Drop old records and those of runs no longer shown. Reopening a file drops the earlier record. allowed is the ids of runs whose files are shown.
    Requests still in the DB's requests are kept, because dropping them would accept them again next round."""
    keep, seen, count = {}, set(), {}
    for op_id, opened in reversed(memory['opens'].items()):
        name, viewer = (opened['viewer'], opened['run'], opened['target']), opened['viewer']
        waiting = op_id in memory['requests'].get(viewer, ())
        old = name in seen or count.get(viewer, 0) >= OPEN_KEEP or time.time() - _epoch(opened['taken_at']) > OPEN_DAYS * 86400
        if opened['run'] not in allowed or old and not waiting:
            continue
        seen.add(name)
        count[viewer] = count.get(viewer, 0) + 1
        if opened['state'] == 'accepted' and not upload_path(folder, opened["no"]).exists():   # the file waiting to be sent is gone
            opened.update(state='failed', why='error', result=msg('msg.live.send_failed'), closed_at=opened['taken_at'])
        keep[op_id] = opened
    memory['opens'] = dict(reversed(keep.items()))
    _drop_files(memory)


def _epoch(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


def _drop_files(memory):
    """Queue the assets of files no longer used for deletion. Ones still in DB replies stay until the replies are deleted."""
    used = {o['no'] for o in memory['opens'].values() if o['state'] != 'failed'}
    told = {op_id for known in memory['replies'].values() for op_id in known}
    for no in [n for n, f in memory['files'].items() if n not in used and not (f['asset'] and told & set(f['ops']))]:
        asset = memory['files'].pop(no)['asset']
        if asset:
            memory['garbage'].append(asset)


def remember_requests(memory, seen, pasted, rejected):
    """Record what intake found. seen: viewer id -> request ids remaining in the DB's requests; pasted: viewer id -> ids of requests that arrived by pasting;
    rejected: viewer id -> replies to refused requests. A request present before and absent now was cancelled or cleared by the page."""
    cleared = {v: set(memory['requests'].get(v, [])) - set(ids) for v, ids in seen.items()}
    memory['requests'] = {v: ids for v, ids in (memory['requests'] | seen).items() if ids}
    stamp = time.time()
    for viewer, ids in pasted.items():
        memory['pasted'].setdefault(viewer, {}).update(dict.fromkeys(ids, stamp))
    memory['pasted'] = {v: kept for v, ids in memory['pasted'].items()
                        if (kept := {i: at for i, at in ids.items() if stamp - at < PASTED_DAYS * 86400 and i not in cleared.get(v, ())})}
    for viewer, items in rejected.items():
        memory['rejected'].setdefault(viewer, {}).update(items)
    memory['rejected'] = {v: kept for v, items in memory['rejected'].items() if (kept := _picked(memory, v, items))}


def _marks(entry):
    """Hashes of a reply, split into the fields that change as it progresses and those fixed after acceptance."""
    return [changes.digest({k: v for k, v in entry.items() if (k in STATE_KEYS) == part}) for part in (True, False)]


def _reply_ops(memory, replies):
    """The ops for reply documents, and what to record when they are confirmed (viewer -> {all: the whole document was written, items: {request id: hash or None}}).
    Only items of changed requests are written with merge (merge goes into nested items, so a request whose state alone moved gets only its state fields). A document of unknown content is rewritten with set. What does not fit in one call waits for the next round."""
    ops, wrote, budget = [], {}, REPLY_BYTES
    for viewer, entries in sorted(replies.items()):
        path = 'status/' + viewer
        version, known = (memory['docs'].get(path) or {}).get('version'), memory['replies'].get(viewer)
        fresh = version is None or known is None
        if not entries and version is None:
            continue
        have = {} if fresh else known
        hashes = {op_id: _marks(entry) for op_id, entry in entries.items()}
        data, items = {}, {}
        for op_id in sorted((i for i in entries if hashes[i] != have.get(i)), key=lambda i: str(entries[i].get('at') or '')):
            same = have.get(op_id, [None, None])[1] == hashes[op_id][1]
            entry = {k: v for k, v in entries[op_id].items() if k in STATE_KEYS} if same else entries[op_id]
            weight = _bytes({op_id: entry})
            if budget < weight and (ops or data):
                break
            data[op_id], items[op_id] = entry, hashes[op_id]
            budget -= weight
        for op_id in have:
            if op_id not in entries:
                data[op_id], items[op_id] = {'__delete__': True}, None
        if not data and (entries or not fresh):
            continue
        ops.append({'op': 'set' if fresh else 'merge', 'path': path, 'data': data} | ({'ifVersion': version} if version else {}))
        wrote[viewer] = {'all': fresh, 'items': items}
        if budget <= 0 or len(ops) >= MAX_OPS - MAX_UPLOADS:
            break
    return ops, wrote


# ---- the plan of one round ----

def confirm(memory, plan_id):
    """Confirm the plan of the previous round. If the id passed differs from the last plan, whether it was written is unknown, so it is treated as not written
    (if it was, the next write is refused for a version mismatch and page versions fixes it). Uploaded assets are used in the next round either way. True if confirmed."""
    plan, memory['plan'] = memory['plan'], {}
    if not plan or not plan_id or plan.get('id') != plan_id:
        _drop_removed(memory)
        return False
    wrote = plan.get('wrote') or {}
    memory['garbage'] = [a for a in memory['garbage'] if a not in plan.get('delete', [])]
    for path, version in wrote.get('docs', {}).items():
        if version is None:
            memory['docs'].pop(path, None)
            memory['replies'].pop(path.removeprefix('status/'), None)
        else:
            memory['docs'][path] = {'version': version}
    for viewer, value in wrote.get('replies', {}).items():
        have = {} if value['all'] else memory['replies'].get(viewer, {})
        memory['replies'][viewer] = {i: h for i, h in (have | value['items']).items() if h}
    for run_id, info in wrote.get('shown', {}).items():
        before = memory['shown'].get(run_id) or {}
        same = before.get('parts') == info['parts']
        memory['shown'][run_id] = info | {'previous': before.get('previous', {}) if same else before.get('parts', {}), 'at': time.time()}
        if (memory['aim'].get(run_id) or {}).get('rev') == info['rev']:
            del memory['aim'][run_id]
        memory['garbage'] += memory['doubts'].pop(run_id, [])
        _tidy(memory, run_id)
    _drop_removed(memory)
    _drop_files(memory)
    return True


def _drop_removed(memory):
    """Discard the part records of runs that are unregistered and whose reference is gone, and queue their assets for deletion."""
    for run_id in [r for r in {*memory['shown'], *memory['items'], *memory['doubts']} if r not in memory['runs'] and 'runs/' + r not in memory['docs']]:
        memory['shown'].pop(run_id, None)
        memory['aim'].pop(run_id, None)
        memory['garbage'] += memory['doubts'].pop(run_id, [])
        _tidy(memory, run_id)


def propose(memory, runs, folder):
    """Make the plan of one round. runs are the runs whose status is sent. Returns the plan (uploads is number -> run id) and the list of files to upload."""
    uploads, files, size = {}, [], 0
    for no in _unsent(memory):         # someone is waiting on the page, so these go before the parts of the status
        path = upload_path(folder, no)
        if len(files) < MAX_UPLOADS and path.exists():
            uploads[no] = memory['files'][no]['run']
            size += path.stat().st_size
            files.append({'key': no, 'name': path.name, 'path': str(path)})
    for run_id in runs:
        for no in _left(memory, run_id):
            path = upload_path(folder, no)
            size += path.stat().st_size
            if len(files) >= MAX_UPLOADS or (files and size > MAX_UPLOAD_BYTES):
                break
            uploads[no] = run_id
            files.append({'key': no, 'name': path.name, 'path': str(path)})
    count = min(MAX_DELETES, max(MIN_DELETES, len(memory['garbage']) // 4))
    memory['plan'] = {'id': uuid.uuid4().hex[:8], 'uploads': uploads, 'delete': memory['garbage'][:count]}
    return memory['plan'], files


def _take_assets(memory, plan, assets):
    """Record the ids of uploaded assets. Refused unless count and shape match, so that one miscopied id cannot leave a part unreadable forever."""
    assets = {key: asset.rsplit('/', 1)[-1] for key, asset in assets.items()}
    unknown = [key for key in assets if key not in plan['uploads']]
    if unknown:
        raise ValueError(t('cli.live.asset.unknown', numbers=', '.join(unknown)))
    missing = [key for key in plan['uploads'] if key not in assets]
    if missing:
        raise ValueError(t('cli.live.asset.missing', numbers=', '.join(missing)))
    bad = [asset for asset in assets.values() if not ASSET_ID.fullmatch(asset)]
    if bad or len({len(a) for a in assets.values()}) > 1 or len(set(assets.values())) < len(assets):
        raise ValueError(t('cli.live.asset.invalid', detail=', '.join(bad) or t('cli.live.asset.mismatch')))
    for key, asset in assets.items():
        item = memory['items'].get(plan['uploads'][key], {}).get(key) or memory['files'].get(key)
        if item:
            item['asset'] = asset
            memory['garbage'] = [a for a in memory['garbage'] if a != asset]
        else:   # a run unregistered after the plan
            memory['garbage'].append(asset)
    _close_opens(memory)


def _ref_op(memory, run_id, info):
    """The op that writes a reference. If the DB content is known, only the changed parts are written."""
    items, shown = memory['items'].get(run_id, {}), memory['shown'].get(run_id) or {}
    ids = {name: items[no]['asset'] for name, no in info['parts'].items()}
    if 'runs/' + run_id not in memory['docs'] or shown.get('unknown') or not shown.get('parts'):
        return 'set', {'title': info['title'], 'rev': info['rev'], 'parts': ids}
    before = shown['parts']
    changed = {name: ids[name] for name, no in info['parts'].items() if before.get(name) != no}
    changed |= {name: {'__delete__': True} for name in before if name not in ids}
    return 'merge', {'rev': info['rev'], 'parts': changed} | ({'title': info['title']} if info['title'] != shown.get('title') else {})


def compose(memory, replies, assets=None):
    """Make the ops to write to the DB and add them to the plan. assets is part number -> id of the uploaded asset.
    replies is a function that builds the replies; it is called after the uploads are recorded (so replies for files just sent are written in the same round).
    The ops go in one db_write (they pass or are refused together)."""
    plan = memory['plan'] = memory['plan'] or {'uploads': {}, 'delete': []}
    if assets:
        _take_assets(memory, plan, assets)
    replies = replies()
    ops, wrote_replies = _reply_ops(memory, replies)
    docs, shown = {}, {}
    version = lambda path: (memory['docs'].get(path) or {}).get('version')
    for op in ops:
        docs[op['path']] = (op.get('ifVersion') or 0) + 1

    def add(op, path, **fields):
        if len(ops) < MAX_OPS:
            ops.append({'op': op, 'path': path, **fields} | ({'ifVersion': version(path)} if version(path) else {}))
            docs[path] = None if op == 'delete' else (version(path) or 0) + 1
            return True
        return False

    refs = {r: aim for r, aim in memory['aim'].items() if r in memory['runs'] and not _left(memory, r)}
    for run_id in _missing(memory):
        refs.setdefault(run_id, memory['shown'][run_id])
    for run_id, info in refs.items():
        op, data = _ref_op(memory, run_id, info)
        if add(op, 'runs/' + run_id, data=data):
            shown[run_id] = {k: info[k] for k in ('title', 'rev', 'parts', 'core', 'names', 'whole')}
    for path in _gone(memory, replies):
        add('delete', path)
    # The id stays the same for one round. If it changed midway, the updater that passed the id from page next to --ok could not confirm its write
    plan.update(id=plan.get('id') or uuid.uuid4().hex[:8], wrote={'docs': docs, 'replies': wrote_replies, 'shown': shown})
    # replies can carry texts that never passed the ledger (refusals): replace this machine's paths here
    return {'plan': plan['id'], 'ops': places.scrub_data(ops)}


def versions(memory, found):
    """Learn again the versions of the documents of a collection, from the versions read from the DB (path -> version). Documents absent from the collection read are taken to be absent from the DB.
    Their content is unknown from then on, so the next plan rewrites them whole."""
    for path, version in found.items():
        kind, _, doc_id = path.partition('/')
        if kind not in {'runs', 'status'} or not valid_id(doc_id) or type(version) is not int or version < 1:
            raise ValueError(t('cli.live.bad_version', path=path, version=version))
    for kind in {p.split('/')[0] for p in found}:
        for path in [p for p in memory['docs'] if p.startswith(kind + '/') and p not in found]:
            del memory['docs'][path]
        if kind == 'status':
            memory['replies'] = {}
        for shown in memory['shown'].values() if kind == 'runs' else ():
            shown['unknown'] = True
    memory['docs'].update({p: {'version': v} for p, v in found.items()})


def forget(memory):
    """Discard all remembered versions and uploaded asset ids (when the DB was recreated, or the page cannot read the assets). The next round sends every part again.
    Registration, rev and replies to requests stay. Old assets are deleted after the new references are written."""
    for run_id, items in memory['items'].items():
        memory['doubts'].setdefault(run_id, []).extend(i['asset'] for i in items.values() if i['asset'])
    memory['garbage'] += [f['asset'] for f in memory['files'].values() if f['asset']]
    memory.update(docs={}, replies={}, items={}, shown={}, aim={}, opens={}, files={})


# ---- notifications to the main session ----

def notify_target():
    """Who is told about changes: notify.command in the settings, else notify.session (the main session). Without either,
    nothing is sent."""
    if os.environ.get(names.env('NOTIFY'), '').lower() == 'off':
        return ''
    return config.notify_command() or config.notify_session()


def _queue_notice(**item):
    with locked(_folder() / 'outbox.lock'), open(_folder() / 'outbox.jsonl', 'a', encoding='utf-8') as fp:
        fp.write(json.dumps({'at': time.time(), **item}, ensure_ascii=False) + '\n')


def _outbox():
    try:
        return [json.loads(line) for line in (_folder() / 'outbox.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    except OSError:
        return []


def _seen(run_id):
    try:
        return read_json(_folder() / f'seen-{run_id}.json')
    except (OSError, ValueError):
        return None


def record_change(run_id, title, data, public):
    """Compare the digest of a status with the previous one and, if it changed, add one line to the list of unsent notifications (outbox.jsonl). A run seen for the first time is only remembered."""
    new, old = changes.signature(data), _seen(run_id)
    write_json(_folder() / f'seen-{run_id}.json', new | {'core': changes.digests(public)['core']})
    found = changes.changes(old, new) if old else []
    if found and pages_of(run_id):   # a change in a run that no page shows does not wake the session
        _queue_notice(run=run_id, title=title, changes=found, attention=changes.attention(old, new))
    return found


def record_requests(run_id, title, op_ids):
    """Add to the unsent list that requests handled by the agent have been accepted."""
    _queue_notice(run=run_id, title=title, ops=list(op_ids))


def requests_waiting():
    """Does the list still hold a notification of requests handled by the agent?"""
    return any(item.get('ops') for item in _outbox())


def take_requests():
    """On a machine with no notification target, take the notifications of requests handled by the agent out of the list (run id -> request ids)."""
    found = {}
    with locked(_folder() / 'outbox.lock'):
        items = _outbox()
        for item in items:
            if item.get('ops'):
                found.setdefault(item['run'], []).extend(item['ops'])
        _keep([item for item in items if not item.get('ops')])
    return found


def _keep(items):
    box = _folder() / 'outbox.jsonl'
    if not items:
        box.unlink(missing_ok=True)
        return
    temp = box.with_suffix('.tmp')
    temp.write_text(''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in items), encoding='utf-8')
    temp.replace(box)


def _sort_notices(items):
    """Split the lines of the list into those to send now and those waiting for the updater to write, and find the pages whose updater has to be started.
    While the updater runs, only changes that need a decision and requests handled by the agent are sent."""
    send, wait, start = [], [], set()
    for item in items:
        pages = pages_of(item['run'])
        if not pages:   # unregistered after the change
            continue
        now = (_seen(item['run']) or {}).get('core')
        behind = [p for p in pages if (load_memory(p)['shown'].get(item['run']) or {}).get('core') != now]
        stopped = [p for p in behind if not running(p)]
        start.update(stopped)
        texts = (item.get('changes') or []) if stopped else (item.get('attention') or [])
        if texts or item.get('ops'):
            send.append(item | {'texts': texts})
        if behind and not stopped:
            wait.append({k: v for k, v in item.items() if k not in ('attention', 'ops')})
    return send, wait, sorted(start)


def message(items, start):
    """Combine the lines to send into a notification with one line per run. The tool composes the text; it holds no text written by users."""
    runs = {}
    for item in items:
        entry = runs.setdefault(item['run'], {'title': item.get('title') or item['run'], 'texts': [], 'ops': []})
        entry['texts'] += [x for x in map(i18n.render, item['texts']) if x not in entry['texts']]
        entry['ops'] += item.get('ops') or []
    lines = [t('cli.live.notice.header', count=len(runs)), notifier.QUOTE_NOTE]
    if start:
        lines.append(t('cli.live.notice.start', tool=names.TOOL, pages=', '.join(start)))
    for run_id, entry in runs.items():
        parts = [', '.join(entry['texts'])[:400]] if entry['texts'] else []
        if entry['ops']:
            parts.append(t('cli.live.notice.requests', count=len(entry['ops']), tool=names.TOOL, run=run_id))
        lines.append(f'- {notifier.quote(entry["title"])} ({run_id}): ' + '; '.join(parts))
    return '\n'.join(lines)


def flush(dry_run=False):
    """Combine the unsent list into one message and send it. Nothing is sent, and lines pile up, until a set time (AGENT_FLEET_NOTIFY_SECONDS, default 60) has passed since the last one.
    What cannot be sent stays in the list and is retried next time."""
    if not _outbox():
        return {'sent': False, 'reason': t('cli.live.flush.no_change')}
    with locked(_folder() / 'outbox.lock'):
        items = _outbox()
        target = notify_target()
        if not target:
            _keep([item for item in items if item.get('ops')])   # on a machine with no target, keep only the requests the updater hands back to the main session
            return {'sent': False, 'reason': t('cli.live.flush.no_target')}
        send, wait, start = _sort_notices(items)
        if not send:
            if not dry_run:
                _keep(wait)
            return {'sent': False, 'reason': t('cli.live.flush.waiting') if wait else t('cli.live.flush.no_change')}
        state_path = _folder() / 'notify-state.json'
        try:
            state = read_json(state_path)
        except (OSError, ValueError):
            state = {}
        gap = float(os.environ.get(names.env('NOTIFY_SECONDS'), '60'))
        if time.time() - state.get('sent_at', 0) < gap:
            return {'sent': False, 'reason': t('cli.live.flush.too_soon'), 'pending': len(send)}
        text = message(send, start)
        if dry_run:
            return {'sent': False, 'reason': t('cli.live.flush.preview'), 'message': text}
        command = config.notify_command()
        if command:
            name = 'command'
            ok, err = notifier.send_command(command, text)
        else:
            name, why = notifier.find(target)
            if not name:
                return {'sent': False, 'reason': why, 'pending': len(send)}
            ok, err = notifier.send(name, text)
        if not ok:
            return {'sent': False, 'reason': t('cli.live.flush.failed', error=err), 'pending': len(send)}
        _keep(wait)
        write_json(state_path, {'sent_at': time.time(), 'to': name})
        return {'sent': True, 'to': name, 'runs': len({i['run'] for i in send})}

