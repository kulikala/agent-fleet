"""Stopping this machine's part by hand, and keeping it stopped.

`stop` acts on this machine only. It stops the `tend --loop` process (with --all), the workers' supervisors and the
engine processes they started, hands the tasks this machine held back to the pool so that other machines can take
them, and leaves a flag in the state folder. While the flag is there, nothing on this machine starts a worker or a
periodic step for that run (or for any run), whatever requests arrive through the ledger. `resume` removes the flag.
"""
import contextlib
import json
import re
import time
from pathlib import Path

from . import config, names, osdeps
from .i18n import msg, t

STOP_MEMO = msg('msg.memo.stopped_here')


def _folder():
    return config.state_dir() / 'stopped'


def _flag(run_id=None):
    return _folder() / ('all' if run_id is None else f'run-{run_id}')


def stopped(run_id=None):
    """Is this machine stopped for every run (run_id None), or for this run (by its own flag or the one for all)?"""
    if _flag().exists():
        return True
    return run_id is not None and _flag(run_id).exists()


def flags():
    try:
        found = sorted(p.name for p in _folder().iterdir())
    except OSError:
        found = []
    return {'all': 'all' in found, 'runs': [n[len('run-'):] for n in found if n.startswith('run-')]}


def check(run_id):
    """Refuse to start anything for a stopped run."""
    if stopped(run_id):
        if stopped():
            raise ValueError(t('cli.stop.blocked_all', command=f'{names.TOOL} resume --all'))
        raise ValueError(t('cli.stop.blocked_run', run=run_id, command=f'{names.TOOL} resume {run_id}'))


def _set(run_id=None):
    path = _flag(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(time.strftime('%Y-%m-%dT%H:%M:%SZ\n', time.gmtime()), encoding='utf-8')


def _record(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def loop_pidfile():
    return config.state_dir() / 'tend-loop.pid'


def stop_loop():
    """Stop the `tend --loop` process of this machine. True when one was running."""
    record = _record(loop_pidfile())
    if not osdeps.same(record):
        return False
    osdeps.stop_one(record)
    return True


def hooks_dir(local_dir):
    """Where the records of a run's running hook commands lie (osdeps.run_hook)."""
    return local_dir / 'hooks'


def _records_dir():
    return config.state_dir() / 'supervisors'


def note_supervisor(run_id, runner, local_dir, lock_path):
    """Remember where a supervisor of this machine works, so that `stop` finds its processes without the ledger."""
    path = lock_path.with_suffix('.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{path.name}.tmp')
    temp.write_text(json.dumps({'run': run_id, 'runner': runner, 'local': str(local_dir)}), encoding='utf-8')
    temp.replace(path)


def _noted():
    """[(path, record)] of the supervisors that were started on this machine."""
    found = []
    try:
        paths = sorted(_records_dir().glob('*.json'))
    except OSError:
        paths = []
    for path in paths:
        record = _record(path)
        if isinstance(record, dict) and isinstance(record.get('run'), str) and isinstance(record.get('local'), str):
            found.append((path, record))
    return found


def local_runs():
    """The runs that have had a supervisor on this machine."""
    return sorted({record['run'] for _, record in _noted()})


def _stop_processes(run_id, result):
    """Stop what this machine runs for a run, using only this machine's own files: the supervisors, the hook commands
    and the engine processes. The ledger is not read, so this works while the ledger cannot be."""
    from . import slots
    folders, supervisors = [], []
    for path, record in _noted():
        if record['run'] == run_id:
            folder = Path(record['local'])
            if folder not in folders:
                folders.append(folder)
            supervisors.append(path.with_suffix('.pid'))
    for folder in folders:
        supervisors += sorted(folder.glob('supervisor_*.pid'))
    stopped = []
    for path in supervisors:
        record = _record(path)
        if osdeps.same(record) and record not in stopped:
            osdeps.stop_one(record)
            stopped.append(record)
    result['supervisors'] += len(stopped)
    # Hook commands and engine processes run in their own process groups and outlive a supervisor that was told to stop
    for folder in folders:
        for path in sorted(hooks_dir(folder).glob('*.json')):
            if osdeps.stop_group(_record(path)):
                result['hooks'] += 1
            with contextlib.suppress(OSError):
                path.unlink()
    seen = []
    for folder in folders:
        for path in sorted(folder.glob('*/*/process.json')):
            record = (_record(path) or {}).get('identity')
            if record and record not in seen:
                seen.append(record)
    for row in slots.all_rows():
        if row.get('run') == run_id and row.get('task') and row.get('identity') not in seen:
            seen.append(row['identity'])
    for record in seen:
        if osdeps.same(record) and osdeps.stop_group(record):
            result['engines'] += 1


def _release(run_id, result):
    """Hand the tasks this machine held back to the pool. This needs the ledger."""
    from . import queue as queue_module
    q = queue_module.Queue(run_id, host=config.host())
    mine = {r['name']: r for r in q.runners() if r['host'] == q.host}
    q.refresh(force=True)
    held = [t for t in q.raw_states() if t.get('host') == q.host and t.get('runner') in mine and t['state'] in ('running', 'paused')]
    for name in mine:
        with contextlib.suppress(ValueError, OSError):
            q.abandon_claims(name)
    for task in held:
        try:
            q.set(task['id'], task['runner'], 'pending', memo=STOP_MEMO)
            result['released'].append(task['id'])
        except (ValueError, OSError) as exc:
            result.setdefault('errors', []).append(f'{task["id"]}: {exc}')
    q.save_seen()


def _stop_run(run_id):
    result = {'run_id': run_id, 'supervisors': 0, 'hooks': 0, 'engines': 0, 'released': []}
    _stop_processes(run_id, result)
    try:
        _release(run_id, result)
    except (OSError, ValueError, KeyError) as exc:
        # the processes are stopped; the tasks stay with this machine in the ledger until it can be read again
        result['error'] = str(exc)[:300]
        result['not_released'] = t('cli.stop.not_released', tool=names.TOOL)
    return result


def stop(run_id=None, everything=False):
    """Stop this machine's part of one run, or of every run this machine ran or the ledger lists."""
    from . import ledger
    if everything == bool(run_id):
        raise ValueError(t('cli.stop.need_run'))
    if run_id and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', run_id):
        raise ValueError(t('cli.stop.bad_run_id', run=run_id))
    _set(None if everything else run_id)   # first, so that nothing is started while the processes are being stopped
    result = {'stopped': 'all' if everything else run_id, 'runs': []}
    runs = [run_id]
    if everything:
        result['loop'] = stop_loop()
        runs = local_runs()             # what this machine knows it ran, whether or not the ledger can be read
        try:
            runs = sorted(set(runs) | set(ledger.list_runs()))
        except (OSError, ValueError) as exc:
            result['ledger_error'] = str(exc)[:300]
    for item in runs:
        result['runs'].append(_stop_run(item))
    return result


def resume(run_id=None, everything=False):
    """Remove the flag. The next periodic step starts the workers that the ledger asks for."""
    if everything == bool(run_id):
        raise ValueError(t('cli.stop.need_run'))
    removed = []
    for path in ([_flag()] + sorted(_folder().glob('run-*')) if everything else [_flag(run_id)]):
        if path.exists():
            path.unlink()
            removed.append(path.name)
    return {'resumed': 'all' if everything else run_id, 'removed': removed, 'still_stopped': flags()}
