"""Concurrency slots of one account on one machine, counted across runs.

The slot record is ~/.local/state/agent-fleet/slots/<account key>.json. Each row is one run and holds the PID and start
time of its process (identity). Rows whose process is gone are removed every time they are counted.
If the supervisor dies, a child run that remains keeps being counted, and the slot frees itself when the child ends.

The order is: reserve a slot, claim a task, start it, replace the reservation with the child's identity. A reservation
row holds the supervisor's identity. The reservation is returned when there is no task to take or the start fails.
"""
import contextlib
import fcntl
import json
import re
import uuid
from pathlib import Path

from . import config, osdeps, places


def account_key(runner):
    """The key of an account: the engine and the account (claude login or token name, codex login).
    shell has no outside account, so only workers that write `account` share slots; without it, None (not counted)."""
    from .plugins import engines
    engine = engines.get(runner.get('engine', 'shell'))
    if engine is None:   # an engine this machine does not know cannot run here; count it by its name
        return f'{runner.get("engine")}:{runner.get("account") or "login"}'
    return engine.cap_key(runner)


def limit_for(runner):
    """The number of slots: the machine setting (~/.config/agent-fleet/slots.json, {"<engine>:<account>": number}) if any,
    otherwise the worker's concurrency."""
    try:
        data = json.loads((config.config_dir() / 'slots.json').read_text(encoding='utf-8'))
        value = data.get(account_key(runner)) if isinstance(data, dict) else None
        if type(value) is int and value > 0:
            return value
    except (OSError, ValueError):
        pass
    return int(runner.get('concurrency') or 1)


def _path(key):
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', key)
    return config.state_dir() / 'slots' / f'{safe}-{places.short_hash(key)}.json'


@contextlib.contextmanager
def _locked(key):
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            rows = json.loads(path.read_text(encoding='utf-8'))
            rows = rows if isinstance(rows, list) else []
        except (OSError, ValueError):
            rows = []
        box = {'rows': rows}
        yield box
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(json.dumps(box['rows'], ensure_ascii=False, indent=1), encoding='utf-8')
        temp.replace(path)


def _alive(rows):
    return [r for r in rows if isinstance(r, dict) and osdeps.same(r.get('identity'))]


def used(key):
    with _locked(key) as box:
        box['rows'] = _alive(box['rows'])
        return len(box['rows'])


def rows(key):
    with _locked(key) as box:
        box['rows'] = _alive(box['rows'])
        return list(box['rows'])


def all_rows():
    """The live rows of every account on this machine (read without the lock: for `stop`, which must not wait)."""
    found = []
    try:
        paths = sorted((config.state_dir() / 'slots').glob('*.json'))
    except OSError:
        paths = []
    for path in paths:
        try:
            rows_ = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        found += _alive(rows_ if isinstance(rows_, list) else [])
    return found


def reserve(key, limit, owner, run_id, runner):
    """Add a reservation row and return its ID if a slot is free, else None. With key None (not counted) it always succeeds."""
    if key is None:
        return 'unlimited'
    with _locked(key) as box:
        box['rows'] = _alive(box['rows'])
        if len(box['rows']) >= limit:
            return None
        ticket = uuid.uuid4().hex
        box['rows'].append({'ticket': ticket, 'identity': owner, 'run': run_id, 'runner': runner, 'task': ''})
        return ticket


def bind(key, ticket, child_identity, task):
    """Replace the reservation with the identity of the started child. If it cannot be read, return the reservation."""
    if key is None:
        return
    with _locked(key) as box:
        old = next((r for r in box['rows'] if isinstance(r, dict) and r.get('ticket') == ticket), {})
        rest = [r for r in _alive(box['rows']) if r.get('ticket') != ticket]
        if child_identity:
            rest.append(dict(old, ticket=ticket, identity=child_identity, task=task))
        box['rows'] = rest


def adopt(key, child_identity, run_id, runner, task):
    """Count an adopted child (a running run). No row is added twice; it is added even over the limit (nothing is stopped)."""
    if key is None:
        return
    if not child_identity:
        return
    with _locked(key) as box:
        box['rows'] = _alive(box['rows'])
        if not any(r['identity'] == child_identity for r in box['rows']):
            box['rows'].append({'ticket': uuid.uuid4().hex, 'identity': child_identity, 'run': run_id, 'runner': runner, 'task': task})


def release(key, ticket=None, child_identity=None):
    if key is None:
        return
    with _locked(key) as box:
        box['rows'] = [r for r in _alive(box['rows'])
                       if not ((ticket and r.get('ticket') == ticket) or (child_identity and r.get('identity') == child_identity))]
