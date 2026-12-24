"""Read the usage of a worker with a short call. Used when a worker is registered or started, when the last reading is old,
and for workers that are waiting. When it fails, the reason is returned (shown on the page). The call costs one request
to the smallest model. Readings are kept in a file per account so that workers of the same account on this machine can
use them across runs."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

from . import engines
from . import config, places
from . import slots
from .i18n import msg
from .plugins import engines as registry



def disabled():
    return os.environ.get('AGENT_FLEET_USAGE_PROBE', 'on') == 'off'


def _folder():
    folder = config.state_dir() / 'usage-probe'
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def probe(runner, run=subprocess.run, now=None):
    """(the usage that was read, or None; the reason it could not be read). Never raises. Engines that have no usage
    to read are not called."""
    now = time.time() if now is None else now
    engine = registry.get(runner.get('engine'))
    if disabled() or engine is None or not engine.reads_usage:
        return None, ''
    try:
        return engine.probe(runner, run, now, _folder())
    except subprocess.TimeoutExpired:
        return None, msg('msg.usage.probe_timeout')
    except FileNotFoundError as exc:
        return None, msg('msg.usage.probe_no_command', reason=str(exc)[:200])
    except (OSError, ValueError) as exc:
        return None, str(exc)[:200]


# ---- sharing readings of the same account ----

def shared_path(runner, run_id):
    """The file that shares readings. A shell worker without account is separated by run and worker."""
    key = slots.account_key(runner) or f'{run_id}/{runner["name"]}'
    return config.state_dir() / 'usage' / f'{places.short_hash(key)}.json'


def read_shared(path):
    """{read_at, run, usage, error}, or None when missing or broken."""
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get('read_at'), (int, float)) else None


def write_shared(path, run_id, usage, error='', read_at=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'{path.name}.{os.getpid()}-{time.monotonic_ns()}.tmp')
    temp.write_text(json.dumps({'read_at': time.time() if read_at is None else read_at, 'run': run_id, 'usage': usage, 'error': error}, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, path)


def read_account(runner, run_id, since):
    """The usage of this worker's account as (value, time read, reason it failed). A value read on this machine after
    `since` is used without calling. The same account is not read concurrently (the later caller waits and uses the value
    read first)."""
    path = shared_path(runner, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        shared = read_shared(path)
        if shared and shared['read_at'] >= since:
            return shared.get('usage'), shared['read_at'], shared.get('error') or ''
        try:
            usage = engines.read_usage(runner)
        except (OSError, ValueError):
            usage = None
        fetched, reason = probe(runner)
        if fetched:
            usage = engines.merge_readings(usage, fetched)
        elif disabled():
            reason = msg('msg.usage.probe_off')
        write_shared(path, run_id, usage, reason)
        return usage, time.time(), reason
