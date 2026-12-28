"""The version of the tool that each worker runs, and what an older one means for a run.

A supervisor puts its version in its heartbeats and a machine puts the installed one in its record (hosts/). Versions
up to 0.3.0 wrote neither, so a record without a version means one of those.

An older worker is harmless for most runs and is only reported. Where a run would go wrong on it (NEEDS), a newer
machine sends worker.stop, a request that every version follows: tasks in progress run to the end. After the update the
worker's own machine starts it again."""
import hashlib
import re

from . import names, shellvalues
from .i18n import t

NUMBER = re.compile(r'(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:[-+][0-9A-Za-z.+-]{1,40})?')
LAST_UNRECORDED = '0.3.0'
RELOAD_SECONDS = 600     # a supervisor of an updated machine is given this long to restart itself with the new version

# (first version that is right, does this run need it on this worker). Add a row when a version changes what a run
# relies on in a way that an older worker gets wrong; a missing feature alone is no reason to stop one.
NEEDS = [
    # Right since 0.3.0, but a worker on 0.3.0 cannot be told from an earlier one
    ('0.4.0', lambda q, runner: shellvalues.needs_quoting(q.job, q.base_definitions, runner)),
]


def number(text):
    match = NUMBER.fullmatch(text) if isinstance(text, str) else None
    return tuple(map(int, match.groups())) if match else ()


def needed(q, runner):
    """The oldest version that runs this run's tasks correctly on this worker, or '' when any does."""
    key = (runner.get('engine'), runner.get('engine_command'))
    if key not in q.needed_versions:
        q.needed_versions[key] = max((v for v, applies in NEEDS if applies(q, runner)), key=number, default='')
    recorded = runner.get('stopped_needs') or ''     # what a machine with a newer version asked for when it stopped the worker
    return max(q.needed_versions[key], recorded, key=number)


def _known(value):
    return value if number(value) else ''


def _installed(q):
    """{machine: the version it recorded}, for every machine that joined the run, with workers or without."""
    return {host: _known(data.get('version')) for host, data in q.ledger.hosts().items()} | {q.host: names.VERSION}


def survey(q):
    """{worker: {version, state, needed, restart}}. version is '' for one that did not record it. state is current, old,
    unsupported (this run would go wrong on it), updating (its machine is updated, and it is about to restart itself) or
    unknown (its machine has not joined the run). restart: its machine is updated, but it goes on with the older version."""
    beats, installed = q.ledger.heartbeats(), _installed(q)
    found = {}
    for runner in q.runners():
        name, host = runner['name'], runner['host']
        beat, running = beats.get((host, name)), q.worker_alive(host, name)
        version = _known(beat.get('version')) if running or beat and host not in installed else installed.get(host)
        found[name] = (runner, version, running)
    newest = max(map(number, [*installed.values(), *(version for _, version, _ in found.values() if version)]))
    out = {}
    for name, (runner, version, running) in found.items():
        need, host, restart = needed(q, runner), runner['host'], False
        if version is None:
            state = 'unknown'
        elif newest == number(version) >= number(need):
            state = 'current'
        else:
            # The files are replaced in place, and the supervisor restarts itself; an update into another folder
            # (a plugin cache) leaves it on the old files until it is stopped and started
            updated = running and newest == number(installed.get(host)) >= number(need)
            state = 'unsupported' if number(version) < number(need) else 'old'
            if updated and q._observed_age(f'version/{host}/{name}', installed[host]) <= RELOAD_SECONDS:
                state = 'updating'
            elif updated and state == 'old':
                restart = True
        out[name] = {'version': version or '', 'state': state, 'needed': need, 'restart': restart}
    return out


def old_machines(q, found):
    """[{host, version}]: machines with an older version that no worker's row tells about, such as the one of the session
    that manages the run. found: survey(q). A machine whose workers are all released has left, unless it is this one."""
    installed, runners = _installed(q), q.runners()
    newest = max(map(number, [*installed.values(), *(row['version'] for row in found.values())]))
    active = {r['host'] for r in runners if not r.get('released')}
    left = {r['host'] for r in runners} - {q.host}
    return [{'host': host, 'version': version} for host, version in sorted(installed.items())
            if number(version) < newest and host not in active | left]


def enforce(q, running_here):
    """Stop the started workers that this run would go wrong on, and start again those of this machine that were stopped
    for it and are updated now. Returns {worker: 'stopped' or 'started'}."""
    from . import ops as ops_module
    store, done, found = ops_module.Store(q), {}, survey(q)
    fleet_stopped = q.overlay()['fleet_stopped']
    for runner in q.runners():
        name, state = runner['name'], found[runner['name']]
        if runner.get('released'):
            continue
        if state['state'] == 'unsupported' and runner.get('stopped') is False:
            kind = 'worker.stop'
        elif (runner.get('stopped') and runner.get('stopped_by') == 'version' and runner['host'] == q.host and not fleet_stopped
              and state['state'] != 'unsupported' and not running_here(q, name)):
            kind = 'worker.start'
        else:
            continue
        # Two machines that see the same thing at once make the same id, and the ledger counts an id once
        last = next((op['id'] for op in reversed(store.accepted()) if op['kind'] in ops_module.FLEET_KINDS or op['target'] == name), '')
        op_id = 'ver-' + hashlib.sha256('|'.join((q.run_id, name, kind, last)).encode()).hexdigest()[:20]
        if store.own(op_id, kind, name, reason='version', needs=state['needed']):
            done[name] = 'stopped' if kind == 'worker.stop' else 'started'
    return done


def label(version):
    return version or t('cli.versions.unrecorded', version=LAST_UNRECORDED)


def outdated(rows, machines=()):
    """What to update, for a command's output, from the runners and old_machines of a status."""
    found = []
    for row in rows:
        tool = row.get('tool_version') or {}
        if not row.get('released') and tool.get('state') in ('old', 'unsupported'):
            stopped = tool['state'] == 'unsupported'
            note = t('cli.versions.unsupported', needed=tool['needed']) if stopped else t('cli.versions.restart' if tool.get('restart') else 'cli.versions.old')
            found.append({'worker': row['name'], 'host': row['host'], 'version': label(tool['version']), 'state': tool['state'], 'note': note})
    found += [{'worker': '', 'host': m['host'], 'version': label(m['version']), 'state': 'old', 'note': t('cli.versions.machine')} for m in machines]
    return found


def where(row):
    """A row of outdated() by name."""
    return f"{row['worker']} ({row['host']}, {row['version']})" if row['worker'] else f"{row['host']} ({row['version']})"
