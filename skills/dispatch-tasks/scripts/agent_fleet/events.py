"""The event ledger: milestones of runs (a task stopped, nothing is left to take, progress) as append-only files.

  <events>/<YYYYMMDD>/<host>_<seq8>_<kind>.json
      {"schema", "format", "kind", "title", "run_id", "time", "host", "seq", "fields": {...}}

<events> is the `events` setting (a place, or {dir, command}); without it, <ledger>/events/.
Several processes of one machine write at once (the periodic step and the workers), so a sequence number is taken
under a lock of this machine and the file is made with an exclusive create; a taken name means the number is retried.
An agent that waits for a milestone reads them with `events wait`. Each record is also handed to the receivers of this
machine (a bridge to other notification tools): the entries of `events.command` and of <plugin folder>/events/*.yaml,
which get the JSON on standard input, and the functions listed in SINKS by a plugin file, which get the record.
An entry is a command, or {command, kinds: [<kind>], timeout: <seconds>}; `events.command` is one entry or a list.
In a file of a plugin folder, a command that starts with ./ runs a file of that folder.
"""
import contextlib
import copy
import datetime as dt
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

import yaml

from . import config, ledger, names, places, plugins, shim

KIND = re.compile(r'[a-z][a-z0-9_]*')
NAME = re.compile(r'(' + names.ID_PATTERN + r')_(\d{8})_([a-z][a-z0-9_]*)\.json')
COMMAND_SECONDS = 60


def enabled():
    return os.environ.get(names.env('EVENTS'), '') != 'off'


def events_dir():
    """The folder of the event ledger on this machine."""
    given = os.environ.get(names.env('EVENTS'))
    if given and given != 'off':
        return places.resolve(given) if places.check(given) else places.absolute(given)
    place, _ = config.events_setting()
    if place:
        if not places.shared_form(place):
            raise ValueError(f'events must be written as ~/... or <root>:<relative>: {place}')
        return places.resolve(place)
    return places.ledger_root() / 'events'


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


@contextlib.contextmanager
def _counter(host):
    path = config.state_dir() / 'events' / f'{places.short_hash(host)}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            box = {'seq': int(json.loads(path.read_text(encoding='utf-8'))['seq'])}
        except (OSError, ValueError, KeyError, TypeError):
            box = {'seq': None}
        yield box
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(json.dumps({'seq': box['seq']}), encoding='utf-8')
        temp.replace(path)


def _days(base):
    try:
        return sorted(e.name for e in os.scandir(base) if e.is_dir() and re.fullmatch(r'\d{8}', e.name))
    except OSError:
        return []


def _names(folder):
    try:
        return sorted(n for n in os.listdir(folder) if NAME.fullmatch(n))
    except OSError:
        return []


def _max_seq(base, host):
    """The largest sequence number this host has written (from the newest day that has one)."""
    for day in reversed(_days(base)):
        own = [int(m[2]) for n in _names(base / day) if (m := NAME.fullmatch(n)) and m[1] == host]
        if own:
            return max(own)
    return 0


def emit(kind, title, run_id='', fields=None, host=None, run_name=''):
    """Write one milestone. Returns {'emitted': bool, ...}; a failure to write never stops the caller's work."""
    if not enabled():
        return {'emitted': False, 'reason': 'events are off'}
    try:
        if not KIND.fullmatch(kind or ''):
            raise ValueError(f'an event kind uses lower-case letters, digits and "_": {kind}')
        host = host or config.host()
        if not re.fullmatch(names.ID_PATTERN, host):
            raise ValueError(f'the name of this machine is not usable: {host}')
        base = events_dir()
        ledger.ensure_format(base)
        stamp = now()
        record = {'schema': names.MILESTONE_SCHEMA, 'format': names.LEDGER_FORMAT, 'kind': kind, 'title': str(title), 'run_id': run_id or '',
                  'time': stamp, 'host': host, 'fields': {k: v for k, v in (fields or {}).items() if v not in (None, '')}}
        day = base / stamp[:10].replace('-', '')
        with _counter(host) as box:
            seq = max(box['seq'] or 0, _max_seq(base, host) if box['seq'] is None else 0)
            taken = {int(m[2]) for n in _names(day) if (m := NAME.fullmatch(n)) and m[1] == host}
            for _ in range(1000):
                seq += 1
                if seq in taken:
                    continue   # the saved counter was behind: another kind already uses this number
                try:
                    path = ledger.create(day / f'{host}_{seq:08d}_{kind}.json', record | {'seq': seq})
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError('no free sequence number')
            box['seq'] = seq
    except (OSError, ValueError) as exc:
        return {'emitted': False, 'reason': places.scrub(str(exc))[:300]}
    result = {'emitted': True, 'id': path.stem, 'kind': kind}
    return result | _deliver(places.scrub_data(record | {'seq': seq}), run_name)


# ---- receivers ----

def run_command(command, text, timeout):
    """Run a shell command of this machine's settings with `text` on standard input: (returncode or None, the end of what it
    said when it failed). A command that runs too long is ended together with what it started."""
    try:
        with subprocess.Popen(command, shell=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, errors='replace', env=shim.child_env(), start_new_session=True) as proc:
            try:
                out, err = proc.communicate(text, timeout=timeout)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                raise
    except subprocess.TimeoutExpired:
        return None, f'timed out after {timeout:g} seconds'
    except (OSError, subprocess.SubprocessError) as exc:
        return None, places.scrub(str(exc))[:300]
    return proc.returncode, places.scrub((err or out).strip()[-300:]) if proc.returncode else ''


def _entry(value):
    """(command, kinds or None, timeout) of one receiver entry, or ValueError that says what is wrong."""
    entry = {'command': value} if isinstance(value, str) else value
    if not isinstance(entry, dict) or set(entry) - {'command', 'kinds', 'timeout'}:
        raise ValueError('a receiver is a command or {command, kinds, timeout}')
    command, kinds, timeout = entry.get('command'), entry.get('kinds'), entry.get('timeout', COMMAND_SECONDS)
    if not isinstance(command, str) or not command.strip():
        raise ValueError('command must be a text')
    if kinds is not None and not (isinstance(kinds, list) and all(isinstance(k, str) for k in kinds)):
        raise ValueError('kinds must be a list of milestone kinds')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
        raise ValueError('timeout must be a number of seconds up to 3600')
    return command, kinds, timeout


def _command_receivers(given, label, folder=None):
    """[(label, kinds or None, timeout, call)] of one entry or a list of entries. An unusable entry becomes a receiver
    that only reports what is wrong with it."""
    found = []
    for index, value in enumerate(given if isinstance(given, list) else [given]):
        name = f'{label}[{index + 1}]' if isinstance(given, list) else label
        try:
            command, kinds, timeout = _entry(value)
            if folder and command.lstrip().startswith('./'):   # a shell command: only the folder put before it is quoted
                command = shlex.quote(plugins.local_word('./', folder)) + command.lstrip()[2:]
        except ValueError as exc:
            reason = str(exc)
            found.append((name, None, COMMAND_SECONDS, lambda record, reason=reason: (None, reason)))
            continue
        found.append((name, kinds, timeout, lambda record, c=command, s=timeout:
                      run_command(c, json.dumps(record, ensure_ascii=False) + '\n', s)))
    return found


def _sink(function):
    def call(record):
        try:
            function(record)
        except BaseException as exc:   # a plugin that fails must not stop the run
            return None, places.scrub(f'{type(exc).__name__}: {exc}')[:300]
        return 0, ''
    return call


def receivers(run_name=''):
    """The receivers for a run: those of the settings, then those of the plugin folders that apply to it."""
    _, command = config.events_setting()
    found = _command_receivers(command, 'events.command') if command else []
    folders = [f.path for f in plugins.for_run(run_name)]
    for path in [*plugins.files('events/*.yaml', run_name), *plugins.files('events/*.yml', run_name)]:
        label = f'{path.parent.parent.name}/events/{path.name}'
        try:
            given = yaml.safe_load(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            plugins.warn(path, f'{type(exc).__name__}: {exc}'[:200])
            continue
        found += _command_receivers(given, label, path.parent.parent)
    for path, module in plugins.modules():
        sinks = getattr(module, 'SINKS', None) if path.parent in folders else None
        if sinks is None:
            continue
        if not isinstance(sinks, (list, tuple)) or not all(callable(s) for s in sinks):
            plugins.warn(path, 'SINKS must be a list of functions')
            continue
        found += [(f'{path.name}:{getattr(s, "__name__", type(s).__name__)}', None, COMMAND_SECONDS, _sink(s)) for s in sinks]
    return found


def _call_all(chosen, record):
    """Call the receivers side by side, so that a slow one does not delay the others: [(label, returncode, output)]."""
    results = [(label, None, f'timed out after {timeout:g} seconds') for label, _, timeout, _ in chosen]

    def one(index, label, call):
        code, output = call(copy.deepcopy(record))
        results[index] = (label, code, output)

    threads = [(threading.Thread(target=one, args=(i, label, call), daemon=True), timeout)
               for i, (label, _, timeout, call) in enumerate(chosen)]
    began = time.monotonic()
    for thread, _ in threads:
        thread.start()
    for thread, timeout in threads:
        thread.join(max(0, began + timeout + 5 - time.monotonic()))   # a command ends itself at its limit
    return list(results)


def _new_failures(kind, results):
    """The failures not reported yet for this kind. A receiver that works again is reported the next time it fails."""
    path = config.state_dir() / 'events' / 'failed-receivers.json'
    try:
        try:
            told = set(json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            told = set()
        now_told, fresh = set(told), []
        for label, code, output in results:
            key = f'{label} {kind}'
            if code == 0:
                now_told.discard(key)
            elif key not in now_told:
                now_told.add(key)
                fresh.append({'receiver': label, 'returncode': code, 'output': output})
        if now_told != told:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f'{path.name}.{uuid.uuid4().hex[:8]}.tmp')
            temp.write_text(json.dumps(sorted(now_told)), encoding='utf-8')
            temp.replace(path)
    except OSError:
        return [{'receiver': label, 'returncode': code, 'output': output} for label, code, output in results if code != 0]
    return fresh


def _deliver(record, run_name):
    """Hand a written milestone to the receivers. The keys to add to the result of emit: `command` for an
    events.command that is one command, `receivers` for the other receivers that newly failed. Never raises."""
    try:
        chosen = [r for r in receivers(run_name) if r[1] is None or record['kind'] in r[1]]
        results = _call_all(chosen, record)
        added = {}
        _, command = config.events_setting()
        if isinstance(command, str) and results and chosen[0][0] == 'events.command':
            _, code, output = results.pop(0)
            added['command'] = {'returncode': code} | ({'output': output} if code != 0 else {})
        failed = _new_failures(record['kind'], results)
        return added | ({'receivers': failed} if failed else {})
    except Exception as exc:   # the milestone is written; what goes wrong afterwards is only reported
        return {'receivers': [{'receiver': 'events', 'returncode': None, 'output': places.scrub(f'{type(exc).__name__}: {exc}')[:300]}]}


def _since(value):
    """--since as a time: an ISO 8601 time, or a span back from now such as 90s, 15m, 6h, 2d."""
    if not value:
        return None
    found = re.fullmatch(r'(\d+(?:\.\d+)?)([smhd])', value)
    if found:
        return time.time() - float(found[1]) * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}[found[2]]
    try:
        stamp = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError(f'--since takes an ISO 8601 time or a span such as 15m, 6h, 2d: {value}') from None
    return (stamp if stamp.tzinfo else stamp.astimezone()).timestamp()


def _time(record):
    try:
        return dt.datetime.fromisoformat(record['time']).timestamp()
    except (KeyError, ValueError, TypeError):
        return 0


def read(run_id=None, since=None, known=None):
    """Milestones in the order they were written (time, host, sequence). known is a set of file names already seen;
    files in it are not opened again, and the names read now are added to it."""
    base = events_dir()
    ledger.check_format(base)
    after = _since(since) if isinstance(since, str) else since
    days = _days(base)
    if after:
        first = time.strftime('%Y%m%d', time.gmtime(after))
        days = [d for d in days if d >= first]
    found = []
    for day in days:
        for name in _names(base / day):
            if known is not None:
                if name in known:
                    continue
            try:
                record = json.loads((base / day / name).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue   # still syncing: read it the next time
            if known is not None:
                known.add(name)
            if not isinstance(record, dict) or record.get('schema') != names.MILESTONE_SCHEMA:
                continue
            ledger.check_format(base, record.get('format'))
            if (run_id and record.get('run_id') != run_id) or (after and _time(record) < after):
                continue
            found.append(record | {'id': name[:-len('.json')]})
    return sorted(found, key=lambda r: (r.get('time', ''), r.get('host', ''), r.get('seq', 0)))


def wait(run_id=None, timeout=0, poll=None):
    """Wait until a milestone is written after this call began, and return what arrived."""
    poll = float(os.environ.get(names.env('EVENTS_POLL'), '5')) if poll is None else poll
    known = set()
    read(known=known)
    end = time.monotonic() + timeout if timeout else None
    while True:
        fresh = [r for r in read(known=known) if not run_id or r.get('run_id') == run_id]
        if fresh:
            return {'events': fresh}
        if end and time.monotonic() >= end:
            return {'events': [], 'timeout': True}
        time.sleep(poll)
