"""One round of the exchange with the progress page (an artifact): take in requests, and plan the writes of status and replies.

Reading and writing the DB and uploading assets is done by the updater, which can use the MCP tools. The updater passes what this
module returns to the tools as it is.
  page next      confirm the previous round and wait until there is something to do; return the files of the status parts that
                 changed (to upload as assets) and the assets to delete
  page plan      take the requests from the DB into the ledger, and return the ops that write the references and the replies
  page take      the main session's own way to take in requests at once, from the file its tool saved the DB's requests in
  page versions  when a write was refused for a version mismatch, learn the versions again and rebuild the ops
The only things the updater copies out are the ids of assets and the replies of the requests that changed.
"""
import json
import os
import shlex
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from . import changes, dispatcher, files, live, localstop, names, ops, pace, places, status, uiitems
from .i18n import msg, t

TICK = 2            # while waiting, how often the modification times of the ledger folders are checked (seconds)
REREAD = 60         # how often to aggregate again even without new ledger files (seconds); some things, like "not responding", change with time


# ---- registration and taking in requests ----

def register_page(slug, owner=None, add=(), remove=()):
    """Register the runs shown on the page and its owner. Only runs that are in the ledger and can be read can be added."""
    for run_id in add:
        dispatcher.open_queue(run_id)
    return live.register(slug, owner=owner, add=add, remove=remove)


def page_queues(memory):
    """The queues of the runs registered on the page (run id → Queue). Stop if any cannot be read (writing without it would remove replies from the page)."""
    queues = {}
    for run_id in memory['runs']:
        try:
            queues[run_id] = dispatcher.open_queue(run_id)
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError(t('cli.page.run_unreadable', run=run_id, reason=str(exc))) from exc
    return queues


# how many new requests are accepted from one person in one take-in
TAKE_LIMIT = {'owner': 200, 'others': 20}
OPEN_LIMIT, OPEN_SECONDS = 20, 60   # most files read in one take-in, and most time spent reading them (seconds)


def _reply(item, reason):
    """The reply to a refused request. Malformed values are brought into a shape the page can read and that can be recorded."""
    item = item if isinstance(item, dict) else {}
    text = lambda key, size: (item[key] if isinstance(item.get(key), str) else '')[:size].encode('utf-8', 'replace').decode()
    try:
        args = item.get('args') if isinstance(item.get('args'), dict) else {}
        if len(json.dumps(args, ensure_ascii=False, allow_nan=False).encode()) > 1000:
            args = {}
    except (ValueError, RecursionError):
        args = {}
    return {'run': text('run', 200), 'kind': text('kind', 40), 'target': text('target', 200), 'args': args,
            'text': text('text', 4000), 'at': text('at', 40), 'state': 'rejected', 'result': reason, 'taken_at': dispatcher.now(), 'closed_at': dispatcher.now()}


def take_in(slug, requests=None, text=None):
    """Take in the requests of the page. requests is the content of the DB's requests (viewer id → {request id: request}), text is
    text pasted by a user. The requester of a DB request is the id of its document; that of a pasted line is its viewer (the
    owner if it has none). Only comments are accepted from anyone but the owner. A pasted line with the slug of another page is
    refused. One broken request must not stop the others from being taken in."""
    memory = live.registered(slug)
    owner, queues = memory['owner'], page_queues(memory)
    seen, pasted, rejected, waiting = {}, {}, {}, []
    result = {'accepted': [], 'rejected': [], 'known': 0, 'ignored': 0, 'agent': [], 'opens': []}
    direct = set()   # requests read from the DB's requests (not pasted text)

    def refuse(viewer, op_id, item, reason):
        rejected.setdefault(viewer, {})[op_id] = _reply(item, reason)
        result['rejected'].append({'id': op_id, 'result': reason})

    if wrong := [doc for doc in requests or {} if doc in queues]:
        raise ValueError(t('cli.page.runs_as_requests', docs=', '.join(wrong)))
    for viewer, data in (requests or {}).items():
        if not live.valid_id(viewer) or not isinstance(data, dict):
            result['ignored'] += 1
            continue
        seen[viewer] = []
        for op_id, item in data.items():
            if item is None:
                continue   # a request the page cancelled or tidied away
            if not ops.ID_PATTERN.fullmatch(op_id):
                result['ignored'] += 1
            else:
                seen[viewer].append(op_id)
                direct.add((viewer, op_id))
                waiting.append((viewer, op_id, item))
    for doc in ops.parse_text(text or ''):
        op_id, item = doc['id'], doc['data']
        if not isinstance(op_id, str) or not ops.ID_PATTERN.fullmatch(op_id):
            result['ignored'] += 1
        elif item.get('slug', slug) != slug:
            result['rejected'].append({'id': op_id, 'result': msg('msg.page.reject.other_page')})
        else:
            viewer = item.get('viewer', owner)
            known_viewer = live.valid_id(viewer)
            pasted.setdefault(viewer if known_viewer else owner, []).append(op_id)
            if known_viewer:
                waiting.append((viewer, op_id, item))
            else:
                refuse(owner, op_id, item, msg('msg.page.reject.bad_viewer'))
    # the order inside a document need not be the order they were made, so accept them in the order of the page times (so that the start of an added worker does not come before its addition)
    waiting.sort(key=lambda r: ops._when(r[2].get('at') if isinstance(r[2], dict) else ''))
    accepted = {run_id: {op['id'] for op in ops.Store(q).accepted()} for run_id, q in queues.items()}
    mine, taken = {}, {}
    for viewer, op_id, item in waiting:
        run_id = item.get('run') if isinstance(item, dict) else None
        if op_id in memory['rejected'].get(viewer, {}):
            result['known'] += 1
        elif not isinstance(item, dict):
            refuse(viewer, op_id, item, msg('msg.page.reject.malformed'))
        elif not isinstance(run_id, str) or run_id not in queues:
            refuse(viewer, op_id, item, msg('msg.page.reject.unregistered_run'))
        elif viewer != owner and item.get('kind') != 'comment':
            refuse(viewer, op_id, item, msg('msg.page.reject.owner_only'))
        elif item.get('kind') == live.FILE_OPEN and (viewer, op_id) in direct:   # only for showing something on the page, so it is not kept in the ledger
            if op_id in memory['opens']:
                result['known'] += 1
            else:
                result['opens'].append((viewer, op_id, item))
        else:
            if op_id not in accepted[run_id]:
                limit = TAKE_LIMIT['owner' if viewer == owner else 'others']
                if taken.get(viewer, 0) >= limit:
                    refuse(viewer, op_id, item, msg('msg.page.reject.too_many', limit=limit))
                    continue
                taken[viewer] = taken.get(viewer, 0) + 1
            data = {k: item.get(k) for k in ('run', 'kind', 'target', 'args', 'text', 'at')} | {'id': op_id, 'by': viewer, 'page': slug}
            mine.setdefault(run_id, []).append({'id': op_id, 'data': data})
    for run_id, docs in mine.items():
        value = ops.Store(queues[run_id]).sync(docs)
        queues[run_id].save_seen()
        for doc, outcome in zip(docs, value['outcomes'], strict=True):
            if outcome['state'] == 'rejected':
                refuse(doc['data']['by'], doc['id'], doc['data'], outcome['result'])
            elif outcome.get('known'):
                result['known'] += 1
            else:
                result['accepted'].append({'run': run_id, **outcome})
        result['agent'] += [a | {'run': run_id, 'from_owner': a['by'] == owner} for a in value['agent']]
    with live.editing(slug) as memory:
        live.remember_requests(memory, seen, pasted, rejected)
    if result['opens']:
        _read_files(slug, queues, result['opens'])
    return result


def _read_files(slug, queues, opens):
    """Read the files opened on the page and turn them into files to upload in the next round."""
    folder, end, found = _folder(slug), time.monotonic() + OPEN_SECONDS, []
    for n, (viewer, op_id, item) in enumerate(opens):
        try:
            left = end - time.monotonic()
            if n >= OPEN_LIMIT or left <= 0:
                raise files.Unreadable('error', msg('msg.page.file.too_many'))
            value = files.read(queues[item['run']], item.get('target'), min(files.READ_SECONDS, left))
        except files.Unreadable as exc:
            value = exc
        found.append((viewer, op_id, item, value))
    with live.editing(slug) as memory:
        for viewer, op_id, item, value in found:
            live.open_file(memory, viewer, op_id, item, value, folder)


def take_file(text):
    """Take in the text pasted from a page without a page id (one opened as a file without publishing).
    A line with a slug or a viewer is a request of a published page and needs the owner and registration checks, so it is only
    accepted by a take-in with --slug."""
    result = {'accepted': [], 'rejected': [], 'known': 0, 'ignored': 0, 'agent': []}
    for item in ops.parse_text(text):
        op_id, data = item['id'], item['data']
        if not isinstance(op_id, str) or not ops.ID_PATTERN.fullmatch(op_id):
            result['ignored'] += 1
            continue
        refuse = lambda reason: result['rejected'].append({'id': op_id, 'result': reason})
        if 'slug' in data or 'viewer' in data:
            refuse(msg('msg.page.reject.published_page'))
            continue
        run_id = data.get('run')
        if not isinstance(run_id, str):
            refuse(msg('msg.page.reject.unreadable_run', reason=msg('msg.page.reject.run_not_text')))
            continue
        try:
            q = dispatcher.open_queue(run_id)
        except (OSError, ValueError, KeyError) as exc:
            refuse(msg('msg.page.reject.unreadable_run', reason=str(exc)[:200].encode('utf-8', 'replace').decode()))
            continue
        value = ops.Store(q).sync([{'id': op_id, 'data': {k: v for k, v in data.items() if k not in {'by', 'page'}}}])
        q.save_seen()
        [outcome] = value['outcomes']
        if outcome['state'] == 'rejected':
            refuse(outcome['result'])
        elif outcome.get('known'):
            result['known'] += 1
        else:
            result['accepted'].append({'run': run_id, **outcome})
        result['agent'] += [a | {'run': run_id, 'from_owner': True} for a in value['agent']]
    return result


# ---- one round of the updater ----

def _ledger_mark(q):
    """Modification times of the ledger folders. They change when files such as events and heartbeats are added."""
    folders = [q.ledger.dir / name for name in ('def', 'hb', 'bundle', 'ev')]
    try:
        folders += [Path(e.path) for e in os.scandir(q.ledger.dir / 'ev') if e.is_dir()]
    except OSError:
        pass
    marks = []
    for folder in folders:
        try:
            marks.append((folder.name, folder.stat().st_mtime_ns))
        except OSError:
            continue
    for name, path in (('hosts', q.ledger.dir / 'hosts'), ('ui', uiitems.store(q.run_id))):   # other machines' engines; the values of UI items
        try:
            marks.append((name, path.stat().st_mtime_ns))
        except OSError:
            continue
    return sorted(marks)


class Board:
    """The present status and requests of the runs registered on the page. Aggregated again only when ledger files are added."""

    def __init__(self):
        self.queues, self.marks, self.read_at = {}, {}, 0
        self.public, self.rows, self.digests = {}, {}, {}
        self.trees, self.tree_marks, self.status_marks = {}, {}, {}   # folder listings
        self.watched = set()

    def refresh(self, memory, watching=False):
        """watching: a person used the page a moment ago. Keep scanning folders, to see updates of opened files."""
        runs = memory['runs']
        self.watched = {o['run'] for o in memory['opens'].values() if o['state'] == 'applied'} if watching else set()
        self.queues = {r: q for r, q in self.queues.items() if r in runs}
        due = time.monotonic() - self.read_at >= pace.seconds('REREAD', REREAD)
        if set(self.queues) != set(runs):
            self.queues |= page_queues({'runs': [r for r in runs if r not in self.queues]})
        for run_id in runs:
            mark = _ledger_mark(self.queues[run_id])
            old = self.marks.get(run_id)
            if mark == old and not due and run_id in self.public:
                self._look(run_id)
                continue
            if old and dict(mark).get('def') != dict(old).get('def'):
                self.queues[run_id] = dispatcher.open_queue(run_id)   # the version of the job definition went up
            self.queues[run_id].forget_overlay()
            _, data = dispatcher.snapshot_data(run_id, self.queues[run_id])
            self.public[run_id] = status.public_status(data)
            self.rows[run_id] = data['ops']
            self.status_marks[run_id] = changes.digests(self.public[run_id])
            self.marks[run_id] = mark
            self.tree_marks.pop(run_id, None)
            self._look(run_id)
        for table in (self.public, self.rows, self.digests, self.marks, self.trees, self.tree_marks, self.status_marks):
            for run_id in [r for r in table if r not in runs]:
                del table[run_id]
        if due:
            self.read_at = time.monotonic()

    def _look(self, run_id):
        """Read the saved folder listing and start a scan if it is old.
        Added and removed files are events; changes of size and time only are accompanying values. Nothing is scanned while
        nothing moves, so files added or removed for reasons unrelated to the run do not wake the updater."""
        q, mark = self.queues[run_id], files.mark(run_id)
        if run_id not in self.trees or self.tree_marks.get(run_id) != mark:
            self._read_tree(run_id, q, mark)
        at = self.trees[run_id]['at']
        events = max((stamp for name, stamp in self.marks[run_id] if name not in ('hb', 'bundle')), default=0)
        took = self.trees[run_id]['took']
        if not pace.scan_due(time.time(), self.moving(run_id), events / 1e9, at, took, run_id in self.watched):
            return
        if localstop.stopped(run_id):   # `stop` on this machine: start nothing for this run
            return
        files.refresh(q, at, took, events / 1e9 > at - took, [str(dispatcher.entry()), 'page', 'scan'])
        if files.mark(run_id) != mark:
            self._read_tree(run_id, q, files.mark(run_id))

    def _read_tree(self, run_id, q, mark):
        on = files.enabled(q.job)
        found = files.load(run_id) if on else {'roots': {}}
        roots = {root: tree | {'max': files.MAX_BYTES} for root, tree in found['roots'].items()} if found else dict.fromkeys(files.ROOTS)   # if not looked at yet, keep the listing already sent
        own, view = self.status_marks[run_id], lambda key: {root: tree[key] for root, tree in roots.items()} if found else None
        self.trees[run_id] = {'at': (found or {}).get('at', 0), 'took': (found or {}).get('took', 0), 'roots': roots}
        self.digests[run_id] = {
            'core': own['core'], 'names': changes.digest(view('names')), 'whole': changes.digest([own['whole'], view('all')]),
            'stamps': {f'{root}:{row[0]}': row[1:3] for root, tree in roots.items() for row in map(json.loads, (tree or {}).get('lines', ()))}}
        self.tree_marks[run_id] = mark

    def moving(self, run_id):
        """Is there a running task, or an open request accepted a moment ago? Tasks not responding and requests left open for long do not count."""
        fresh = lambda row: row['state'] in ops.OPEN_STATES and time.time() - ops._when(row['taken_at']).timestamp() < live.OPEN_OP_SECONDS
        return (any(t['state'] == 'running' and not t.get('stale') for t in self.public[run_id]['tasks']) or any(fresh(row) for row in self.rows[run_id]))

    def active(self):
        """The runs that are moving."""
        return {run_id for run_id in self.public if self.moving(run_id)}


def _stop(slug, code, reason, report, **extra):
    """End the updater. code tells why in every language: handover, duplicate, agent_requests, no_change."""
    with live.editing(slug) as memory:
        memory['updater']['stopped'] = {'code': code, 'reason': reason, 'report': report, 'requests': [], **extra}
        return {'stop': memory['updater']['stopped']}


def next_round(slug, ok='', start=False):
    """Confirm the plan of the previous round and wait until there is something to do. Returns when pace.decide decides to write or to end, or when the wait limit is reached (with nothing to do)."""
    live.registered(slug)
    token, now = uuid.uuid4().hex, time.time()
    with live.editing(slug) as memory:
        live.confirm(memory, ok)
        updater = memory['updater']
        if start or 'started' not in updater:
            updater.clear()
            updater.update(started=now, rounds=0, empties=0, event_at=now, human_at=0, polled_at=0, poked='')
        elif updater.get('stopped'):
            return {'stop': updater['stopped']}
        updater['token'] = token   # the one called later goes on and the one already waiting ends
        updater = dict(updater)
    live.beat(slug)
    dispatcher.ensure_tend()
    if pace.spent(updater['rounds'], updater['empties']) >= pace.seconds('ROUNDS'):
        return _stop(slug, 'handover', t('cli.page.stop.rotate.reason'), t('cli.page.stop.rotate.report', restart=t('cli.page.stop.restart')))
    notice, handover = None, live.requests_waiting()
    if handover and live.notify_target():
        handover, notice = False, threading.Thread(target=live.flush)   # wait for the next request without waiting for the send to finish
        notice.start()
    try:
        return _wait(slug, token, updater, Board(), handover)
    finally:
        if notice:
            notice.join()


def _wait(slug, token, updater, board, handover):
    """Gather the facts, give them to pace.decide and do what it decides. What an event is is decided by live.survey (changes.py),
    how long to wait by pace.py.
    handover: there are requests for the agent but no session to notify. After writing what there is to write, end and hand them
    back to the main session."""
    begun, trouble = time.monotonic(), None
    event_at, human_at = updater['event_at'], updater['human_at']
    while True:
        live.beat(slug)
        memory = live.load_memory(slug)
        if memory['updater'].get('token') != token:
            return {'stop': {'code': 'duplicate', 'reason': t('cli.page.stop.duplicate.reason'), 'report': t('cli.page.stop.duplicate.report'), 'requests': []}}
        now, poked = time.time(), live.poked(slug)
        human_at = max(human_at, memory['updater'].get('human_at', 0), live.poked_at(poked))
        try:
            board.refresh(memory, watching=pace.warm(now, human_at))
            trouble = None
        except (OSError, ValueError, KeyError) as exc:
            trouble = exc   # a sync may be in progress and reading fails; read again next time
        if trouble is None:
            found = live.survey(memory, board.digests, live.viewer_docs(slug, memory, board.rows), board.active(), now)
            event_at = now if found['pending'] else event_at
            human_at = now if found['answered'] else human_at
            active = bool(board.active())
            engaged = not active and pace.warm(now, human_at) and live.session_state() not in ('', 'idle')
            todo, why = pace.decide(pace.Facts(
                now=now, active=active, engaged=engaged, events=found['events'], loose=found['loose'], poked=poked != updater['poked'], garbage=bool(memory['garbage']),
                polled_at=updater['polled_at'], event_at=event_at, human_at=human_at))
            clocks = {'event_at': event_at, 'human_at': human_at}
            if todo == pace.WRITE:
                return _issue(slug, board, found, why, poked, clocks)
            if handover and (requests := live.take_requests()):
                return _stop(slug, 'agent_requests', t('cli.page.stop.agent.reason'), t('cli.page.stop.agent.report', restart=t('cli.page.stop.restart')), requests=requests)
            if todo == pace.END and (stop := _finish(slug, poked)):
                return stop
        if time.monotonic() - begun >= pace.seconds('WAIT'):
            if trouble is not None:
                raise ValueError(t('cli.page.runs_unreadable', reason=str(trouble)))
            with live.editing(slug) as memory:
                memory['updater'].update(clocks, empties=memory['updater'].get('empties', 0) + 1)
            return {'plan': '', 'upload': [], 'delete': [], 'requests': False, 'write': False, 'why': [t('cli.page.why.unchanged')]}
        time.sleep(pace.seconds('TICK', TICK))


def _finish(slug, poked):
    """Record the end. After recording, read the mark of page poke again, and if it was called while deciding, cancel and go on.
    page poke reads the record of the end after writing its mark. The order is reversed, so one of the two always notices the other."""
    stop = _stop(slug, 'no_change', t('cli.page.stop.idle.reason'), t('cli.page.stop.idle.report'))
    if live.poked(slug) == poked:
        return stop
    with live.editing(slug) as memory:
        memory['updater'].pop('stopped', None)
    return None


def _folder(slug):
    """Where the files to upload are put. The updater copies the paths, so the names are short."""
    folder = dispatcher.shared_dir() / 'live' / places.short_hash(slug, 4)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _issue(slug, board, found, why, poked, clocks):
    folder = _folder(slug)
    with live.editing(slug) as memory:
        runs = [r for r in found['uploads'] if r in memory['runs']]
        for run_id in runs:
            if not live.aimed(memory, run_id) or not live.files_ready(memory, run_id, folder):
                public = board.public[run_id]
                live.aim(memory, run_id, public['job'].get('title') or public['job'].get('name') or run_id, public, board.digests[run_id], folder, board.trees[run_id]['roots'])
        plan, files = live.propose(memory, runs, folder)
        used = {no for items in memory['items'].values() for no in items} | set(found['files'])
        updater = memory['updater']
        updater.update(rounds=updater.get('rounds', 0) + 1, polled_at=time.time(), poked=poked, **clocks)
        ready = live.ready(memory) or any(not (folder / f'{no}.json').exists() for no in found['files'])   # a file that vanished before it was sent is reported in the reply
    for path in folder.glob('*.json'):
        if path.stem not in used:
            path.unlink(missing_ok=True)
    return {'plan': plan['id'], 'upload': files, 'delete': plan['delete'], 'requests': True, 'write': found['write'] or ready, 'why': why}


def _compose(slug, assets=None, change=None):
    """Update the record (change) and build the ops to write to the DB from the present ledger."""
    with live.editing(slug) as memory:
        if change:
            change(memory)
        queues = page_queues(memory)
        live.tidy_opens(memory, {r for r, q in queues.items() if files.enabled(q.job)}, _folder(slug))
        return live.compose(memory, lambda: live.viewer_docs(slug, memory, {r: ops.Store(q).rows() for r, q in queues.items()}), assets)


def _take(slug, notify=True, **source):
    """Take in requests and apply this machine's part at once. Newly accepted requests for the agent (fresh_agent) are added to the notice to the main session,
    unless it is the one taking them in (notify=False)."""
    result = take_in(slug, **source)
    fresh = {(a['run'], a['id']) for a in result['accepted']}
    dispatcher.tend_now([run for run, _ in fresh])
    if result['accepted'] or result['opens']:
        with live.editing(slug) as memory:
            if memory['updater']:
                memory['updater']['human_at'] = time.time()
    agent, result['fresh_agent'] = {}, [item for item in result['agent'] if (item['run'], item['id']) in fresh]
    for item in result['fresh_agent'] if notify else ():
        agent.setdefault(item['run'], []).append(item['id'])
    for run_id, ids in agent.items():
        job = dispatcher.open_queue(run_id).job
        live.record_requests(run_id, job.get('title') or job['name'], ids)
    return result


def plan_round(slug, assets=None, requests=None):
    """Take in requests and return the ops that write references and replies. requests is the content of the DB's requests (None: not read this time)."""
    live.registered(slug)
    live.beat(slug)
    result = _take(slug, requests=requests) if requests else {'accepted': [], 'rejected': [], 'ignored': 0}
    return _compose(slug, assets) | {k: len(result[k]) if isinstance(result[k], list) else result[k] for k in ('accepted', 'rejected', 'ignored')}


def paste(slug, text):
    """Take in the requests in text pasted by a user. The updater writes the replies to the DB."""
    if not slug:
        return take_file(text)
    result = _take(slug, text=text)
    del result['fresh_agent']
    return result | {'page': live.poke(slug)}


def _saved_requests(text):
    """The content of the DB's requests from a saved db_list: one JSON object per line with id and data."""
    found = {}
    for line in filter(str.strip, text.split('\n')):   # splitlines would also split at U+2028 and the like inside a text
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            doc = None
        if not isinstance(doc, dict) or not isinstance(doc.get('id'), str) or not isinstance(doc.get('data'), dict):
            raise ValueError(t('cli.page.take.form'))
        found[doc['id']] = doc['data']
    return found


def take(slug, text):
    """Take in the requests the main session saved, and tell it what is left to do. A running updater writes the replies; without
    one, the ops that write them are returned, so that the page answers before an updater has started."""
    live.registered(slug)
    alive = live.running(slug)
    result = _take(slug, notify=False, requests=_saved_requests(text))
    value = {'accepted': [{k: a[k] for k in ('run', 'id')} for a in result['accepted']], 'rejected': [r['id'] for r in result['rejected']],
             'updater_running': alive}
    todo = []
    if alive:
        live.poke(slug)
    else:
        plan = _compose(slug, change=lambda memory: live.confirm(memory, ''))
        if plan['ops']:
            value['ops'] = plan['ops']
            todo.append(t('cli.page.take.write', slug=slug))
        todo.append(t('cli.page.take.start', command=f'{_tool()} page brief --slug {slug}' + (f' --ok {plan["plan"]}' if plan['ops'] else '')))
    if agent := [{k: a[k] for k in ('run', 'id', 'kind', 'target', 'text', 'from_owner')} for a in result['fresh_agent']]:
        value['agent'] = agent
        todo.append(t('cli.page.take.agent'))
    return value | {'next': todo}


def versions_round(slug, pairs=(), forget=False):
    live.registered(slug)
    live.beat(slug)
    found = {}
    for pair in pairs:
        path, sep, version = pair.rpartition('=')
        if not sep or not version.isdigit():
            raise ValueError(t('cli.page.versions.format', pair=pair))
        found[path] = int(version)
    if not found and not forget:
        raise ValueError(t('cli.page.versions.none'))

    def change(memory):
        if forget:
            live.forget(memory)
        live.versions(memory, found)
    return _compose(slug, change=change)


def show(slug):
    memory = live.load_memory(slug)
    at = live.last_beat(slug)
    iso = lambda value: time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(value)) if value else ''
    return {'slug': slug, 'owner': memory['owner'], 'runs': memory['runs'],
            'shown': {r: {'parts': len(s.get('parts') or {}), 'rev': s.get('rev'), 'at': iso(s.get('at'))} for r, s in memory['shown'].items()},
            'sending': {r: f'{sum(bool(memory["items"][r][no]["asset"]) for no in a["parts"].values())}/{len(a["parts"])}' for r, a in memory['aim'].items()},
            'to_delete': memory['garbage'] + [a for items in memory['doubts'].values() for a in items],
            'updater': {'running': live.running(slug), 'last': iso(at), 'rounds': memory['updater'].get('rounds', 0), 'empties': memory['updater'].get('empties', 0), 'stopped': memory['updater'].get('stopped')},
            'tending': dispatcher.ensure_tend()}


# ---- the brief for the updater ----

def _tool():
    """How to call this tool: by name if the same one is on PATH, otherwise by the file's location."""
    path, found = dispatcher.entry(), shutil.which(names.TOOL)
    if found:
        # The command on PATH is used by name when it is the launcher itself or the wrapper `shim --dir` made for it
        try:
            same = Path(found).resolve() == path.resolve() or str(path) in Path(found).read_text(encoding='utf-8', errors='replace')
        except OSError:
            same = False
        if same:
            return names.TOOL
    return shlex.quote(str(path))

def _brief_text(slug, tool):
    """The brief, one text per section."""
    return '\n\n'.join([
        t('cli.page.brief.intro', slug=slug),
        t('cli.page.brief.rules'),
        t('cli.page.brief.first', slug=slug),
        t('cli.page.brief.wait', slug=slug, tool=tool),
        t('cli.page.brief.tools'),
        t('cli.page.brief.plan', slug=slug, tool=tool),
        t('cli.page.brief.write'),
        t('cli.page.brief.trouble', slug=slug, tool=tool),
        t('cli.page.brief.end'),
    ])


def brief(slug, ok=''):
    """The brief given to the updater. The main session passes this output as it is to a haiku sub-agent run in the background.
    ok: the plan of page take, once its ops were written."""
    live.registered(slug)
    if not live.running(slug):   # while one is running, only print the brief; the handover is settled when the next updater calls page next --start
        with live.editing(slug) as memory:
            live.confirm(memory, ok)
            memory['updater'] = {'briefed': time.time()}   # so that a page poke before it starts does not ask for a second start
        live.beat(slug)
    return _brief_text(slug, _tool()).strip()


# ---- commands ----

def read_requests(text):
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ValueError(t('cli.page.requests.not_json', reason=str(exc))) from None
    if not isinstance(value, dict):
        raise ValueError(t('cli.page.requests.shape'))
    return value


def command(args):
    """Dispatch of agent-fleet page <command>."""
    name, slug = args.page_command, getattr(args, 'slug', '')
    if name == 'set':
        return register_page(slug, owner=args.owner, add=args.add, remove=args.remove)
    if name == 'next':
        return next_round(slug, ok=args.ok, start=args.start)
    if name == 'plan':
        if args.text:
            return paste(slug, sys.stdin.read() if args.text == '-' else Path(args.text).read_text(encoding='utf-8'))
        if not slug:
            raise ValueError(t('cli.page.slug_required'))
        assets = {}
        for pair in args.asset:
            key, sep, asset = pair.partition('=')
            if not sep or not asset:
                raise ValueError(t('cli.page.asset_format'))
            assets[key] = asset
        requests = None if args.requests is None else read_requests(sys.stdin.read() if args.requests == '-' else args.requests)
        return plan_round(slug, assets, requests)
    if name == 'versions':
        return versions_round(slug, args.found, forget=args.forget)
    if name == 'scan':
        os.nice(10)
        return files.scan(dispatcher.open_queue(args.run_id)) or {'run_id': args.run_id, 'skipped': t('cli.page.scan_busy')}
    if name == 'poke':
        return live.poke(slug) if slug else [live.poke(s) for s in live.all_pages()]
    if name == 'brief':
        return brief(slug, ok=args.ok)
    if name == 'take':
        return take(slug, sys.stdin.read() if args.file == '-' else Path(args.file).read_text(encoding='utf-8'))
    return show(slug)
