"""Collect the usage of workers that are not running, and handle reload requests from the page (usage.refresh, fleet.refresh).

A running supervisor reads its worker's usage itself, and always reads again at start before taking a task, so the
interval here only decides how fresh the display is. A call uses one model request, so workers of the same account share
one reading across runs (probe.read_account).
"""
import concurrent.futures
import fcntl
import os
import subprocess
import time

from . import config, engines, i18n, ops, probe, supervisor
from .i18n import msg

EVERY = 1800         # seconds between usage readings of a worker that is not running
OLD_SECONDS = 1800   # a value read longer ago than this is old (same as OLD_MS in lib/caps.ts of the page)
AT_ONCE = 4          # number of accounts read at once
ADOPT_SECONDS = 20   # longest wait in seconds for a running supervisor to take in a new reading


def _epoch(value):
    return engines._epoch(value) if value else 0


def outdated(usage, at):
    """Would the page show this usage as old or unavailable at time `at` (same conditions as usageInfo in lib/caps.ts)?
    Only the reset times of the 5-hour and 7-day windows are looked at. Other windows, such as Fable's 7-day window, may
    not come back even when read again."""
    if usage.get('error'):
        return True
    read_at = _epoch(usage.get('read_at')) or _epoch(usage.get('at'))
    if not read_at:
        return False
    windows = usage.get('windows') or {}
    resets = [(w or {}).get('resets_at') or (w or {}).get('resets') for name in ('five_hour', 'seven_day') for w in (windows.get(name), usage.get(name))]
    return at - read_at > OLD_SECONDS or any(0 < _epoch(value) <= at for value in resets)


def readable(runner):
    """Does the worker have the usage of an outside account?"""
    return not runner.get('released') and engines.reads_usage(runner)


def _beat(q, runner, reading, previous):
    """Append a reading to the ledger as a heartbeat that says the worker is not running."""
    usage, read_at, reason = reading
    usage = usage or {k: previous.get(k) for k in ('five_hour', 'seven_day', 'at')}   # keep the previous values when the read failed
    snapshot = supervisor._snapshot(runner, usage, '', alive=False, previous=previous, read=(read_at, reason))
    q.ledger.heartbeat(runner['name'], {'alive': False, 'usage': snapshot, 'hold': '', 'running': {}})


def _current(q, runner):
    data = (q.ledger.heartbeats().get((q.host, runner['name'])) or {}).get('data') or {}
    return data, data['usage'] if isinstance(data.get('usage'), dict) else {}


def refresh_idle(q, runner, now=None):
    """Read the usage of a worker that is not running: when it is registered (no heartbeat yet) and when a set time has
    passed since the last reading. The reason of a failure is kept too. The interval is AGENT_FLEET_USAGE_IDLE_EVERY
    (default EVERY). Return True when something was appended to the ledger."""
    now = time.time() if now is None else now
    if not readable(runner) or probe.disabled():
        return False
    data, previous = _current(q, runner)
    if data.get('alive', False) and q.worker_alive(q.host, runner['name']):
        return False
    since = now - float(os.environ.get('AGENT_FLEET_USAGE_IDLE_EVERY', EVERY))
    if _epoch(previous.get('read_at')) > since:
        return False
    reading = probe.read_account(runner, q.run_id, since)
    if supervisor.running_here(q, runner['name']):   # it started while we were reading; the supervisor writes the usage
        return False
    _beat(q, runner, reading, previous)
    return True


# ---- reload requests ----

def waiting(q):
    """Reload requests for which this machine has not written a result yet."""
    store = ops.Store(q)
    results, runners = store.results(), q.runners()
    return [op for op in store.accepted() if op['kind'] in ops.USAGE_KINDS and q.host in store.confirmers(op, runners)
            and not any(r.get('host') == q.host for r in results.get(op['id'], []))]


def _when(value):
    stamp = ops._when(value)
    return stamp.timestamp() if stamp.year > 1 else 0


def _reread(q, runner, previous, since):
    """Read one worker again and return the result. A running supervisor takes the value from the shared file."""
    reading = probe.read_account(runner, q.run_id, since)
    if not supervisor.running_here(q, runner['name']):
        return reading, previous
    end = time.time() + ADOPT_SECONDS
    while time.time() < end and supervisor.running_here(q, runner['name']):
        if _epoch(_current(q, runner)[1].get('read_at')) >= since:
            break
        time.sleep(.5)
    return reading, None


def refresh(q):
    """Read again every worker of this machine whose value was old when requested (fleet.refresh: every worker), and record a
    result per request. Return the IDs of the requests answered. Does nothing while another process is reading."""
    folder = config.state_dir() / 'usage'
    folder.mkdir(parents=True, exist_ok=True)
    done = []
    with open(folder / f'refresh-{q.key}.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return done
        while True:
            q.forget_overlay()   # also handle requests that arrived while reading
            found = [op for op in waiting(q) if op['id'] not in done]
            if not found:
                return done
            closed = q.overlay()['closed']
            since = min(_when(op['taken_at']) for op in found)
            mine = [r for r in q.runners() if r['host'] == q.host and readable(r)]
            usages = {r['name']: _current(q, r)[1] for r in mine}
            asked = {op['id']: [r['name'] for r in mine if op['kind'] == 'fleet.refresh' or outdated(usages[r['name']], _when(op['requested_at']) or _when(op['taken_at']))] for op in found}
            names = set() if closed else {name for some in asked.values() for name in some}
            errors = {}
            with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
                jobs = {pool.submit(_reread, q, r, usages[r['name']], since): r for r in mine if r['name'] in names}
                for job in concurrent.futures.as_completed(jobs):
                    runner = jobs[job]
                    try:
                        reading, previous = job.result()
                        if previous is not None and not supervisor.running_here(q, runner['name']):
                            _beat(q, runner, reading, previous)
                        errors[runner['name']] = reading[2]
                    except (OSError, ValueError, RuntimeError) as exc:
                        errors[runner['name']] = str(exc)[:200] or type(exc).__name__
            for op in found:
                everything = op['kind'] == 'fleet.refresh'
                some = [name for name in asked[op['id']] if name in names]
                failed = [name for name in some if errors.get(name)]
                if closed:
                    text = msg('msg.usage.run_closed')
                elif not some:
                    text = msg('msg.op.confirmed_on' if everything else 'msg.usage.none_outdated', host=q.host)
                elif failed:
                    listed = i18n.join([msg('msg.usage.failed_worker', name=name, reason=i18n.clip(errors[name], 100)) for name in failed[:5]])
                    text = (msg('msg.usage.failed_more', workers=listed, more=msg('msg.usage.and_more', count=len(failed) - 5))
                            if len(failed) > 5 else msg('msg.usage.failed', workers=listed))
                else:
                    text = msg('msg.usage.read', count=len(some), host=q.host)
                # the state itself is refreshed even when a usage cannot be read; the worker shows that
                ops.Store(q).record(op['id'], 'failed' if failed and not everything else 'applied', text)
                done.append(op['id'])


def start_refresh(q, command):
    """If there are reload requests, handle them in another process. Reading can take about a minute, so the command that
    accepted the request does not wait. AGENT_FLEET_USAGE_REFRESH=inline handles them in place and off does nothing
    (both are for tests)."""
    mode = os.environ.get('AGENT_FLEET_USAGE_REFRESH', 'spawn')
    if mode == 'off' or not waiting(q):
        return
    if mode == 'inline':
        refresh(q)
        return
    subprocess.Popen([*command, q.run_id], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
