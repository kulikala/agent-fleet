"""The ledger for coordination. In the folder of a run each machine only adds new files; claims, states, requests and heartbeats are expressed by them.

<ledger>/runs/<run ID>/
  def/<version, 4 digits>_<hash, 8 digits>.json             frozen definition, added by the machine that starts the run; a change is a new file with a higher version
  owner/<machine name>.json                                  mark of the machine that writes under that name (one, written first)
  ev/<YYYYMMDD>/<machine name>_<sequence, 8 digits>_<kind>[_<task>].json  events, one file each
  hosts/<machine name>_<sequence, 8 digits>.json             each machine's record (usable engines and so on), added only when it changes
  hb/<machine name>_<sequence, 8 digits>.json                heartbeats (the worker is in the content); the adding machine keeps the newest 3 per worker and deletes older ones
  bundle/<machine name>_<first sequence>-<last>.json         that machine's events bundled; bundled originals are deleted days later

There is no folder per machine: the writing machine is in the file name and in the content. Names do not collide, being made of the machine name and a sequence number.
No existing file is opened and rewritten. Only old heartbeats that this machine added and originals already bundled are deleted.
When a file of the same name already exists, nothing is written and the tool stops (two machines using one name, for example).
"""
import contextlib
import datetime as dt
import errno
import fcntl
import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, names, places
from .i18n import t

EV_SCHEMA = names.EVENT_SCHEMA
DEF_SCHEMA = names.DEF_SCHEMA
FORMAT = names.LEDGER_FORMAT
ID = re.compile(names.ID_PATTERN)
KINDS = {'op.accepted', 'op.result', 'claim.offer', 'claim.withdraw', 'claim.start', 'claim.yield',
         'task.note', 'task.paused', 'task.failed', 'task.released', 'task.done',
         'worker.up', 'worker.down'}


def own_name(host):
    """The pattern of this machine's event file names (machine name_sequence_kind...)."""
    return re.compile(re.escape(host) + r'_(\d{8})_([a-z]+\.[a-z]+)(?:_(.+))?\.json')


EV_NAME = re.compile(r'.+_\d{8}_[a-z]+\.[a-z]+(?:_.+)?\.json')
KEEP_HEARTBEATS = 3
PARALLEL = 16   # files read and deleted in parallel; a folder on the Windows side makes each one slow


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


class FormatError(ValueError):
    """The ledger was written in a format this tool does not know."""


def check_format(base, value=None):
    """Stop when the ledger (or one record of it) has a format this tool does not know. Nothing is written after that.
    value is the `format` of a record; without it, <ledger>/format.json is read (a ledger without the file is new)."""
    if value is None:
        path = Path(base) / 'format.json'
        try:
            text = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise FormatError(t('cli.ledger.format_unreadable', path=places.display(path), reason=str(exc.strerror or exc))) from None
        try:
            value = json.loads(text).get('format')
        except (ValueError, AttributeError):
            raise FormatError(t('cli.ledger.format_syncing', path=places.display(path))) from None
    if value != FORMAT:
        raise FormatError(t('cli.ledger.format_newer', path=places.display(base), format=repr(value), tool=names.TOOL, version=names.VERSION,
                            known=FORMAT))
    return True


def ensure_format(base):
    """Before the first write: check the ledger's format, and record it when the ledger is new."""
    if not check_format(base):
        try:
            create(Path(base) / 'format.json', {'format': FORMAT}, scrub=False)
        except FileExistsError:
            check_format(base)


def create(path, data, scrub=True):
    """Write a new file; FileExistsError when the name is taken (nothing is ever rewritten).
    The text is written to .<name>.tmp in the same folder first, so that a half-written file never syncs, and gets its
    name with a hard link, which fails when the name exists. Where links cannot be made, the name is checked and then given.
    Every text in the data has this machine's paths replaced (places.scrub_data) unless scrub is False: this is the one
    place where records for the shared folders are written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if scrub:
        data = places.scrub_data(data)
    temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    try:
        try:
            os.link(temp, path)
        except OSError as exc:
            if isinstance(exc, FileExistsError) or exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, errno.EACCES):
                raise
            if path.exists():
                raise FileExistsError(errno.EEXIST, t('cli.ledger.file_exists'), str(path)) from None
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def _read(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def parallel(function, items):
    """Run file operations that each involve waiting in parallel and return the results in the order of items."""
    if len(items) < 2:
        return [function(item) for item in items]
    with ThreadPoolExecutor(min(PARALLEL, len(items))) as pool:
        return list(pool.map(function, items))


def event_name(event):
    """The file name of an event, decided by its content alone."""
    task = re.sub(r'[^A-Za-z0-9_.-]', '_', event.get('task') or '')[:60]
    return f'{event["host"]}_{event["seq"]:08d}_{event["kind"]}' + (f'_{task}' if task else '') + '.json'


def order(event):
    """The order of the ledger, the same on every machine."""
    return (event['lc'], event['host'], event['seq'])


def list_runs(root=None):
    """The IDs of the runs in the ledger."""
    top = Path(root) if root else places.ledger_root()
    check_format(top)
    base = top / 'runs'
    try:
        return sorted(e.name for e in os.scandir(base) if e.is_dir() and not e.name.startswith('.'))
    except OSError:
        return []


class Ledger:
    def __init__(self, run_id, host, root=None):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', run_id or ''):
            raise ValueError(t('cli.ledger.bad_run_id', run=run_id))
        self.run_id, self.host = run_id, host
        self.base = Path(root) if root else places.ledger_root()
        check_format(self.base)
        self.dir = self.base / 'runs' / run_id
        # Events are only added, never rewritten, so what was read once is kept and only unread files are read
        self.log = []           # events read or written (in the order received)
        self._found = {}        # (host, seq) -> event
        self._seqs = {}         # host -> set of sequence numbers
        self._sorted, self._sorted_count = [], 0
        self._gaps = {}
        self._known = set()     # names of event files already read (including the originals of events in bundles)
        self._bundles = {}      # name of a bundle already read -> {made, seqs}
        self._beats, self._def = {}, (None, None)
        self.max_lc = 0
        self._owner_ok = False
        self._warned = set()

    # ---- local record of this machine (sequence number and logical clock) ----

    def _counter_path(self):
        return config.state_dir() / 'ledger' / f'{self.run_id}--{places.short_hash(self.host)}.json'

    @contextlib.contextmanager
    def _counter(self):
        path = self._counter_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix('.lock').open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            data = _read(path) or {}
            if not isinstance(data.get('seq'), int):
                # When the record is lost, continue from the highest of this machine's folder and bundles
                data = {'seq': self._max_own_seq(), 'lc': 0, 'hb': 0}
            box = {'data': data}
            yield box
            temp = path.with_name(path.name + '.tmp')
            temp.write_text(json.dumps(box['data']), encoding='utf-8')
            temp.replace(path)

    def _own_events(self):
        """This machine's event files: sequence number -> path."""
        pattern, found = own_name(self.host), {}
        for day in _dirs(self.dir / 'ev'):
            for name in _files(day):
                m = pattern.fullmatch(name)
                if m:
                    found[int(m[1])] = f'{day}/{name}'
        return found

    def _own_bundles(self):
        pattern = re.compile(re.escape(self.host) + r'_(\d{8})-(\d{8})\.json')
        return [(int(m[1]), int(m[2]), n) for n in _files(self.dir / 'bundle') if (m := pattern.fullmatch(n))]

    def _max_own_seq(self):
        top = max(self._own_events(), default=0)
        return max([top] + [last for _, last, _ in self._own_bundles()])

    def _check_owner(self):
        """Stop when another machine uses the same name (the assumption that only one writes it would break)."""
        if self._owner_ok:
            return
        if not ID.fullmatch(self.host or ''):
            raise ValueError(t('cli.ledger.bad_host', host=repr(self.host)))
        ensure_format(self.base)
        me = config.machine_id()
        path = self.dir / 'owner' / f'{self.host}.json'
        record = _read(path)
        if record is None and not path.exists():
            try:
                create(path, {'host': self.host, 'machine': me, 'at': now()})
                record = {'machine': me}
            except FileExistsError:
                record = _read(path)
        if not isinstance(record, dict):
            raise ValueError(t('cli.ledger.owner_unreadable', host=self.host))
        if record.get('machine') != me:
            raise ValueError(t('cli.ledger.owner_other', host=self.host))
        self._owner_ok = True

    # ---- writing ----

    def append(self, kind, task='', gen=0, runner='', claim='', data=None):
        if kind not in KINDS:
            raise ValueError(t('cli.ledger.unknown_kind', kind=kind))
        self._check_owner()
        try:
            return self._append(kind, task, gen, runner, claim, data)
        except FileExistsError:
            # The sequence is old (stopped before saving the record, say): continue from the highest in the folder
            with self._counter() as box:
                box['data']['seq'] = max(box['data']['seq'], self._max_own_seq())
            return self._append(kind, task, gen, runner, claim, data)

    def _append(self, kind, task, gen, runner, claim, data):
        with self._counter() as box:
            seq = box['data']['seq'] + 1
            lc = max(self.max_lc, box['data'].get('lc', 0)) + 1
            stamp = now()
            event = {'schema': EV_SCHEMA, 'format': FORMAT, 'run': self.run_id, 'host': self.host, 'seq': seq, 'lc': lc, 'at': stamp,
                     'kind': kind, 'task': task, 'gen': gen, 'runner': runner, 'claim': claim, 'data': data or {}}
            name = event_name(event)
            create(self.dir / 'ev' / stamp[:10].replace('-', '') / name, event)
            box['data'].update(seq=seq, lc=lc)
        self._push(event)
        self._known.add(name)
        self.max_lc = max(self.max_lc, lc)
        return event

    def heartbeat(self, runner, data):
        """Add a heartbeat as a new file and delete this worker's old heartbeats, keeping the newest 3."""
        self._check_owner()
        with self._counter() as box:
            n = box['data'].get('hb', 0) + 1
            box['data']['hb'] = n
        folder = self.dir / 'hb'
        create(folder / f'{self.host}_{n:08d}.json', {'schema': names.BEAT_SCHEMA, 'run': self.run_id, 'host': self.host,
                                                      'runner': runner, 'version': names.VERSION, 'n': n, 'at': now(), 'data': data})
        pattern = re.compile(re.escape(self.host) + r'_(\d{8})\.json')
        own = []
        for name in _files(folder):
            if pattern.fullmatch(name):
                record = self._beat(name)
                if isinstance(record, dict) and record.get('host') == self.host and record.get('runner') == runner:
                    own.append((record.get('n', 0), name))
        for _, name in sorted(own)[:-KEEP_HEARTBEATS]:
            (folder / name).unlink(missing_ok=True)
        return n

    # ---- what each machine tells about itself (hosts/<host>_<seq8>.json) ----

    def hosts(self):
        """{host: data} of the newest record of each machine."""
        folder, latest = self.dir / 'hosts', {}
        for name in _files(folder):
            found = re.fullmatch(r'(.+)_(\d{8})\.json', name)
            if found and ID.fullmatch(found[1]) and (found[1] not in latest or name > latest[found[1]]):
                latest[found[1]] = name
        self._hosts = {name: value for name, value in getattr(self, '_hosts', {}).items() if name in latest.values()}
        out = {}
        for host, name in latest.items():
            if name not in self._hosts:
                record = _read(folder / name)
                if not isinstance(record, dict):
                    continue   # still syncing: read it the next time
                self._hosts[name] = record
            record = self._hosts[name]
            if record.get('host') == host and isinstance(record.get('data'), dict):
                out[host] = record['data']
        return out

    def write_host(self, data):
        """Append this machine's record when it differs from its newest one. True when a file was written."""
        data = json.loads(json.dumps(places.scrub_data(data), ensure_ascii=False, default=str))
        if self.hosts().get(self.host) == data:
            return False
        self._check_owner()
        ensure_format(self.base)
        folder = self.dir / 'hosts'
        pattern = re.compile(re.escape(self.host) + r'_(\d{8})\.json')
        seq = max([int(m[1]) for name in _files(folder) if (m := pattern.fullmatch(name))], default=0)
        for _ in range(100):
            seq += 1
            try:
                create(folder / f'{self.host}_{seq:08d}.json', {'schema': names.HOST_SCHEMA, 'format': FORMAT, 'run': self.run_id,
                                                                'host': self.host, 'n': seq, 'at': now(), 'data': data})
                # only the newest record is read: this machine removes its own older ones (it keeps one before the newest,
                # for a reader that listed the folder just before)
                for name in _files(folder):
                    found = pattern.fullmatch(name)
                    if found and int(found[1]) < seq - 1:
                        with contextlib.suppress(OSError):
                            (folder / name).unlink()
                return True
            except FileExistsError:
                continue
        raise OSError(t('cli.ledger.no_sequence'))

    def write_def(self, definition):
        version = definition['version']
        text = json.dumps(definition, ensure_ascii=False, sort_keys=True)
        path = self.dir / 'def' / f'{version:04d}_{places.short_hash(text)}.json'
        ensure_format(self.base)
        # The definition is what the person who starts the run wrote (commands, prompt); it is kept word for word
        create(path, dict(definition, schema=DEF_SCHEMA, format=FORMAT), scrub=False)
        return path

    # ---- reading ----

    def read_def(self):
        """The frozen definition with the highest version; None when there is none."""
        names = sorted(n for n in _files(self.dir / 'def') if re.fullmatch(r'\d{4}_[0-9a-f]{8}\.json', n))
        for name in reversed(names):
            if name == self._def[0]:
                return self._def[1]
            data = _read(self.dir / 'def' / name)
            if isinstance(data, dict) and data.get('schema') == DEF_SCHEMA:
                check_format(self.base, data.get('format', FORMAT))
                self._def = (name, data)
                return data
        return None

    def _push(self, event):
        key = (event['host'], event['seq'])
        if key not in self._found:
            self._found[key] = event
            self._seqs.setdefault(event['host'], set()).add(event['seq'])
            self.log.append(event)

    def _load_bundles(self):
        folder = self.dir / 'bundle'
        names = [n for n in _files(folder) if n.endswith('.json') and n not in self._bundles]
        for name, data in zip(names, parallel(lambda n: _read(folder / n), names)):
            if not isinstance(data, dict) or not isinstance(data.get('events'), list):
                continue   # a bundle still syncing is read the next time
            events = [e for e in data['events'] if self._usable(e, name)]
            self._bundles[name] = {'made': data.get('made', ''), 'seqs': [e['seq'] for e in events]}
            for event in events:
                self._push(event)
                self._known.add(event_name(event))

    def update(self):
        """Read the events not yet read and add them to log. The originals of events in bundles count as read without being opened."""
        before = len(self.log)
        self._load_bundles()
        todo = []
        for day in _dirs(self.dir / 'ev'):
            todo += [(name, f'{day}/{name}') for name in _names(day) - self._known if EV_NAME.fullmatch(name)]
        for (name, _), event in zip(todo, parallel(lambda item: _read(item[1]), todo)):
            if not self._usable(event, name) or not name.startswith(f'{event["host"]}_{event["seq"]:08d}_'):
                continue   # an unreadable file counts as not arrived and is read again next time
            self._push(event)
            self._known.add(name)
        if len(self.log) > before:
            self.max_lc = max([self.max_lc] + [e['lc'] for e in self.log[before:]])
            # Sync gaps: the sequence numbers missing up to the highest that arrived
            self._gaps = {host: sorted(set(range(1, max(seqs) + 1)) - seqs) for host, seqs in self._seqs.items() if len(seqs) < max(seqs)}

    def _usable(self, event, source):
        """A well-formed event of a known format whose names are safe to use in paths and commands.
        An unknown format stops the tool; a record with an unusable name is skipped with one warning."""
        if isinstance(event, dict) and event.get('schema') == EV_SCHEMA and 'format' in event:
            check_format(self.base, event['format'])
        if not _valid(event):
            return False
        bad = [key for key in ('host', 'task', 'runner') if event.get(key) and not (isinstance(event[key], str) and ID.fullmatch(event[key]))]
        if bad:
            self._warn(source, t('cli.ledger.unusable', fields=', '.join(bad)))
            return False
        return True

    def _warn(self, source, why):
        if source not in self._warned:
            self._warned.add(source)
            print(t('cli.ledger.ignored', tool=names.TOOL, reason=why, record=f'{self.run_id}/{source}'), file=sys.stderr)

    def events(self):
        """All events read, in ledger order."""
        fresh = self.log[self._sorted_count:]
        if fresh:
            self._sorted += fresh
            if len(fresh) > 1 or len(self._sorted) > 1 and order(self._sorted[-2]) > order(fresh[0]):
                self._sorted.sort(key=order)
            self._sorted_count = len(self.log)
        return list(self._sorted)

    def gaps(self):
        """Sync gaps: {machine: [sequence numbers not arrived...]} (without those filled by bundles)."""
        return dict(self._gaps)

    def read(self):
        """Read all events and return (events, sync gaps). The same (machine, sequence) counts once."""
        self.update()
        return self.events(), self.gaps()

    def _beat(self, name):
        """The content of a heartbeat file. It is never rewritten, so reading it once is enough."""
        data = self._beats.get(name)
        if data is None:
            data = _read(self.dir / 'hb' / name)
            if isinstance(data, dict):
                self._beats[name] = data
        return data

    def heartbeats(self):
        """The newest heartbeat of each (machine, worker)."""
        latest = {}
        names = [n for n in _files(self.dir / 'hb') if re.fullmatch(r'.+_\d{8}\.json', n)]
        self._beats = {n: self._beats[n] for n in names if n in self._beats}
        for name, data in zip(names, parallel(self._beat, names)):
            if not isinstance(data, dict) or not isinstance(data.get('host'), str) or not name.startswith(data['host'] + '_'):
                continue
            if not ID.fullmatch(data['host']) or not (isinstance(data.get('runner'), str) and ID.fullmatch(data['runner'])):
                self._warn(f'hb/{name}', t('cli.ledger.unusable', fields='host, runner'))
                continue
            key = (data['host'], data.get('runner', ''))
            if key not in latest or data.get('n', 0) > latest[key].get('n', 0):
                latest[key] = dict(data, file=name)
        return latest

    # ---- tidying ----

    def compact(self, threshold=300, age_hours=24, keep_hours=48, final=False):
        """Bundle this machine's events and delete originals some days after bundling. Only this machine's own files are deleted."""
        self._load_bundles()
        own = [n for _, _, n in self._own_bundles()]
        result = {'bundled': 0, 'removed': 0}
        if any(n not in self._bundles for n in own):
            return result   # while an own bundle cannot be read, it cannot be told which events are bundled
        files = self._own_events()
        bundled = {seq for n in own for seq in self._bundles[n]['seqs']}
        loose = sorted(seq for seq in files if seq not in bundled)
        # Written in sequence order, so the first file is the oldest
        if loose and (final or len(loose) >= threshold or time.time() - _mtime(files[loose[0]]) >= age_hours * 3600):
            events = [self._found.get((self.host, seq)) for seq in loose]
            missing = [i for i, e in enumerate(events) if e is None]
            for i, event in zip(missing, parallel(lambda i: _read(files[loose[i]]), missing)):
                events[i] = event
            events = events[:next((i for i, e in enumerate(events) if not _valid(e)), len(events))]   # bundle what comes before the first unreadable event
            if events:
                create(self.dir / 'bundle' / f'{self.host}_{events[0]["seq"]:08d}-{events[-1]["seq"]:08d}.json',
                       {'schema': names.BUNDLE_SCHEMA, 'host': self.host, 'made': now(), 'events': events})
                result['bundled'] = len(events)   # originals are deleted days later, once the bundle has synced
        cutoff = time.time() - keep_hours * 3600
        old = []
        for name in own:
            try:
                when = dt.datetime.fromisoformat(self._bundles[name]['made']).timestamp()
            except (TypeError, ValueError):
                continue
            if when <= cutoff:
                old += [files[seq] for seq in self._bundles[name]['seqs'] if seq in files]
        parallel(lambda path: Path(path).unlink(missing_ok=True), old)
        result['removed'] = len(old)
        return result


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return time.time()


def _valid(event):
    return (isinstance(event, dict) and event.get('schema') == EV_SCHEMA and event.get('kind') in KINDS
            and isinstance(event.get('host'), str) and type(event.get('seq')) is int and type(event.get('lc')) is int)


def _dirs(path):
    try:
        return sorted(Path(e.path) for e in os.scandir(path) if e.is_dir() and not e.name.startswith('.'))
    except OSError:
        return []


def _names(path):
    """The set of names in a folder, used to leave out the ones already read in a folder with many files."""
    try:
        return set(os.listdir(path))
    except OSError:
        return set()


def _files(path):
    try:
        return sorted(e.name for e in os.scandir(path) if e.is_file() and not e.name.startswith('.'))
    except OSError:
        return []
