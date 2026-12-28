"""The single command `agent-fleet`: start runs, move this machine's part forward, and pass requests and status to the page.

Runs are coordinated through the shared ledger (<ledger>/runs/<run id>/): every machine only adds new files there.
Where a run reads its input and writes its results is set per run in the job definition (job.yaml: input, output).

Called by the main session: start, op, reply, ops, wait, page (set, poke, brief, show), snapshot, notify, events, stop, resume.
Called by the page updater (a background sub-agent the main session starts): page next, page plan, page versions (page.py).
Called by fixed processes, never by a model: tend (from the timer, or from `tend --loop`).
Per-run commands used by workers and by hand: run <run-id> <subcommand> (cli.py).
Setup of this machine: config, where, lang, timer, shim, doctor.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import changes as changes_module
from . import config
from . import engines as engines_module
from . import events as events_module
from . import job as job_module
from . import ledger as ledger_module
from . import listing
from . import live as live_module
from . import localstop
from . import names
from . import ops as ops_module
from . import places
from . import shim
from . import status as status_module
from . import timer as timer_module
from . import uiitems
from . import versions
from . import i18n
from .i18n import msg, t
from . import supervisor as supervisor_module
from . import usage as usage_module
from . import osdeps
from .queue import Queue, read_json, write_json

OPEN = changes_module.OPEN

config_dir = config.config_dir
state_dir = config.state_dir
host_name = config.host
absolute = places.absolute


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def tilde(path):
    """A path as it is shown in this command's output: the written form (<root>:... or ~/...) when there is one."""
    return places.display(path)


def shared_dir():
    """This machine's work folder for things that belong to no single run (page files to upload)."""
    return config.work_dir() / '_shared'


# ---- milestones (events.py) ----

def emit(kind, title, q, dry_run=False, **fields):
    """Write a milestone of a run to the event ledger. A failure to write never stops the periodic step."""
    if dry_run:
        return {'emitted': False, 'dry_run': True, 'kind': kind, 'title': title}
    return events_module.emit(kind, title, q.run_id, fields | {'output': q.job['output']['dir']}, host=q.host, run_name=q.job['name'])


def plugins_listing():
    """The engines and link providers this machine knows, with where each was defined and whether it can run here."""
    from .plugins import extras, folders, links, manifest, openers
    from .plugins import engines as engine_plugins
    engines_replaced, links_replaced = engine_plugins.registry.replaced(), links.replaced()
    rows = []
    for engine in engine_plugins.all_engines().values():
        ok, reason = engine.available(None)
        rows.append({'name': engine.name, 'label': i18n.render(engine.label) or engine.name, 'source': engine.source,
                     'available': bool(ok), 'reason': '' if ok else i18n.render(reason)} | ({'replaced': engines_replaced[engine.name]} if engine.name in engines_replaced else {}))
    return {'folders': [str(folder) for folder in folders()],
            'plugin_dirs': [{'path': str(f.path), 'name': f.entry or f.name, 'manifest_name': f.name, 'loaded': f.loaded, 'missing': f.missing,
                             'skipped': f.skipped, 'requires': f.requires, 'runs': f.runs} for f in manifest.configured()],
            'engines': rows,
            'links': [{'name': p.name, 'label': i18n.render(p.label) or p.name, 'source': p.source} | ({'replaced': links_replaced[p.name]} if p.name in links_replaced else {})
                      for p in links.providers().values()],
            **(more := extras()), 'openers': openers.listing(more['openers'])}


# ---- starting a run ----

def start(def_dir, dry_run=False, language=''):
    """Check the folder of a job definition, expand its tasks and add the frozen definition to the ledger. Nothing is added
    when the content is the same as the previous version."""
    host = host_name()
    warnings = []
    definition = job_module.freeze(def_dir, host, warnings)
    job = definition['job']
    if language:   # the language of the user who starts the run, over what the job definition says
        job['language'] = language
    known = i18n.packs()
    if job.get('language') and (not config.LANGUAGE.fullmatch(str(job['language'])) or job['language'] not in known):
        raise ValueError(t('cli.start.language_unknown', code=str(job['language']), known=', '.join(sorted(known))))
    planner = job.get('assignment', {}).get('planner_host')
    if planner and planner != host:
        raise ValueError(t('cli.dispatcher.start.planner_host', host=planner))
    lg = ledger_module.Ledger(definition['run_id'], host)
    current = lg.read_def()
    result = {'run': job['name'], 'run_id': definition['run_id'], 'tasks': len(definition['tasks']),
              'hosts': sorted({r['host'] for r in job['runners']}), 'this_host': host,
              'output_dir': job['output']['dir'], 'input_dir': (job.get('input') or {}).get('dir', ''),
              'ledger': tilde(lg.dir)}
    if job.get('language'):
        result['language'] = job['language']
    told = [i18n.render(item) for item in warnings]   # what only another machine can settle (its engines)
    for field, place in (('input.dir', result['input_dir']), ('output.dir', result['output_dir'])):
        if len(result['hosts']) > 1 and places.below_home(place):
            told.append(t('cli.start.home_place', field=field, place=place, hosts=', '.join(result['hosts'])))
    if told:
        result['warnings'] = told
    if job_module.same_content(current, definition):
        return result | {'version': current['version'], 'changed': False}
    definition['version'] = (current or {}).get('version', 0) + 1
    if not dry_run:
        lg.write_def(definition)
    return result | {'version': definition['version'], 'changed': True, 'dry_run': dry_run}


def run_ids():
    return ledger_module.list_runs()


def open_queue(run_id):
    return Queue(run_id, host=host_name())


# ---- the periodic step of each machine ----

def spawn_mode():
    """How a worker's supervisor is started: 'systemd' (a transient user unit with limits) when systemd-run is there and
    the user bus can be reached from this session, else 'direct' (a detached child process)."""
    mode = os.environ.get(names.env('SPAWN'))
    if mode:
        return mode
    return 'systemd' if sys.platform.startswith('linux') and shutil.which('systemd-run') and timer_module.systemd_state()[1] else 'direct'


def entry():
    """The command that outlives this process: the launcher in the state folder (shim.py)."""
    return shim.ensure()


def worker_unit(q, runner):
    return f'{names.WORKER_UNIT_PREFIX}-{q.key}-{hashlib.sha256(runner.encode()).hexdigest()[:8]}'


worker_alive = supervisor_module.running_here


def launch_worker(q, runner):
    """Start a worker's supervisor detached from the periodic step. With systemd it is a transient unit (with memory and CPU
    limits)."""
    localstop.check(q.run_id)
    command = [str(entry()), 'run', q.run_id, '--host', q.host, 'supervise', '--runner', runner]
    q.local_dir.mkdir(parents=True, exist_ok=True)
    if spawn_mode() == 'systemd':
        keep = {k: v for k, v in os.environ.items() if k.startswith(names.ENV_PREFIX) or k in ('PATH', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME')}
        env = [f'--setenv={k}={v}' for k, v in keep.items()]
        limits = ['-p', 'MemoryMax=' + os.environ.get(names.env('MEMORY_MAX'), '12G'), '-p', 'CPUWeight=50']
        result = subprocess.run(shlex.split(os.environ.get(names.env('SYSTEMD_RUN'), 'systemd-run --user'))
                                + ['--collect', '--quiet', '--unit', worker_unit(q, runner)] + limits + env + command,
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout).strip()[-500:])
        return 'systemd'
    with (q.local_dir / f'supervisor_{runner}.out').open('a') as log:
        subprocess.Popen(command, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    return 'direct'


def _notes_path(q):
    return state_dir() / f'notes_{q.key}.json'


def notify(q, data, dry_run=False):
    """Write milestones to the event ledger (events.py), each one only once. A waiting agent receives them with events wait."""
    try:
        notes = read_json(_notes_path(q))
    except (OSError, ValueError):
        notes = {}
    sent, events = set(notes.get('sent', [])), []
    title = q.job.get('title') or q.job['name']
    hosts = sorted({r['host'] for r in data['runners'] if not r.get('released')})
    first = bool(hosts) and hosts[0] == q.host   # a milestone every machine sees alike is written only by the first machine in name order
    marks = changes_module.milestones(data, q.host)

    def once(key, kind, text, **fields):
        if key not in sent:
            event = emit(kind, text, q, dry_run=dry_run, **fields) | {'key': key}
            events.append(event)
            if event.get('emitted'):
                sent.add(key)   # a milestone that could not be written is written again next time

    # newly failed tasks go into one event however many there are (one command per task would keep the periodic step from
    # ending when there are many)
    failed = {f'failed:{t["id"]}:{t.get("gen", 0)}:{t.get("attempt", 0)}': t for t in marks['failed']}
    failed = {key: t for key, t in failed.items() if key not in sent}
    if failed:
        key, task = next(iter(failed.items()))
        more = ' ' + t('cli.dispatcher.milestone.and_more', count=len(failed) - 1) if len(failed) > 1 else ''
        once(key, 'work_stopped', t('cli.dispatcher.milestone.task_stopped', title=title, tasks=f'{task["id"]}{more}'),
             reason=i18n.clip(i18n.render(task.get('memo') or t('cli.dispatcher.milestone.stopped_reason')), 300))
        if key in sent:
            sent.update(failed)
    for task in marks['auth']:
        once(f'auth:{task.get("runner")}', 'work_stopped', t('cli.dispatcher.milestone.auth', title=title, worker=str(task.get('runner'))),
             reason=i18n.clip(i18n.render(task['memo']), 300))
    if first and marks['conflicts']:
        conflicts = [i18n.render(item) for item in marks['conflicts']]
        once('conflict:' + hashlib.sha256('\n'.join(conflicts).encode()).hexdigest()[:12], 'work_stopped',
             t('cli.dispatcher.milestone.sync_wait', title=title), reason=', '.join(conflicts[:5])[:300])
    stale = marks['stale']
    if first and stale:
        once('stale:' + ','.join(stale), 'work_stopped', t('cli.dispatcher.milestone.stale', title=title),
             reason=t('cli.dispatcher.milestone.stale_reason', tasks=', '.join(stale[:10])))
    # an older version does not write these, so its machine does not count as the first
    able = sorted({r['host'] for r in data['runners'] if not r.get('released') and (r.get('tool_version') or {}).get('state') == 'current'})
    teller = able[0] == q.host if able else q.host not in {r['host'] for r in versions.outdated(data['runners'], marks['old_machines'])}
    if teller and not q.overlay()['closed']:
        for key, kind, text in (('unsupported', 'work_stopped', 'cli.dispatcher.milestone.version_stopped'), ('old', 'change_detected', 'cli.dispatcher.milestone.version_old'),
                                ('old_machines', 'change_detected', 'cli.dispatcher.milestone.version_machines')):
            if rows := versions.outdated([], marks[key]) if key == 'old_machines' else versions.outdated(marks[key]):
                shown = ', '.join(map(versions.where, rows))
                once(f'version-{key}:{hashlib.sha256(shown.encode()).hexdigest()[:12]}', kind, t(text, title=title),
                     reason=i18n.clip(f'{rows[0]["note"]}: {shown}', 300))
    totals = data['totals']
    if marks['ended'] and first:
        once(f'completed:{totals["done"]}:{totals["failed"]}:{totals["skipped"]}', 'work_completed',
             t('cli.dispatcher.milestone.completed', title=title, done=totals['done'], failed=totals['failed'], skipped=totals['skipped']))
    else:
        done_here = sum(t['state'] == 'done' and t.get('host') == q.host for t in data['tasks'])
        minutes = float(os.environ.get('AGENT_FLEET_PROGRESS_MINUTES', '30'))
        if done_here > notes.get('done_here', 0) and time.time() - notes.get('progress_at', 0) >= minutes * 60:
            text = t('cli.dispatcher.milestone.progress', title=title, done=totals['done'], total=totals['all'] - totals['skipped'])
            event = emit('change_detected', text, q, dry_run=dry_run) | {'key': 'progress'}
            events.append(event)
            if event.get('emitted'):
                notes.update(done_here=done_here, progress_at=time.time())
    if not dry_run:
        notes['sent'] = sorted(sent)
        write_json(_notes_path(q), notes)
    return events


@contextlib.contextmanager
def tending(run_id, dry_run=False):
    """Run the periodic step of one run only once at a time on this machine (commands that accept requests run it too, not only
    the timer)."""
    if dry_run:
        yield
        return
    path = state_dir() / 'tend' / f'{run_id}.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def tend_run(run_id, dry_run=False, usage=True):
    """Move this machine's part of one run forward once. With usage False the usage is not read (reading can take tens of
    seconds, so the call right after a request is accepted skips it and a reload request is handled by another process)."""
    if localstop.stopped(run_id) and not dry_run:
        return {'run_id': run_id, 'state': 'stopped-here', 'workers': {}}   # `stop` was called on this machine; the ledger cannot override it
    with tending(run_id, dry_run):
        q, idle, result = _tend_once(run_id, dry_run, periodic=usage)
    if dry_run:
        return result
    if not usage:
        usage_module.start_refresh(q, [str(entry()), 'usage'])
        return result
    if done := usage_module.refresh(q):
        result['usage_refreshed'] = done
    for runner in idle if result['state'] != 'closed' else []:   # the usage of a closed run is not read
        name = runner['name']
        try:
            if usage_module.refresh_idle(q, runner):
                result.setdefault('usage_read', []).append(name)
        except (OSError, ValueError, RuntimeError) as exc:
            q.event(name, msg('msg.event.usage_unreadable'), text=str(exc)[:300])
    return result


def _tend_once(run_id, dry_run, periodic=True):
    q = open_queue(run_id)
    store = ops_module.Store(q)
    host = q.host
    mine = [r for r in q.runners() if r['host'] == host]
    closed = q.overlay()['closed']
    result = {'run': q.job['name'], 'run_id': run_id, 'host': host, 'workers': {}, 'confirmed': [], 'reconciled': []}
    if not dry_run:
        # bundle our own events and remove the source files already bundled (a closed run bundles what is left)
        result['compacted'] = q.ledger.compact(final=closed)
    if not dry_run and not closed:
        # what this machine can run, for the other machines and the page (written only when it changed)
        # The call right after a request runs in whatever session made the request, whose PATH can differ from the
        # periodic step's: there the record is only written when this machine has none yet, so it does not flip back and forth
        result['engines_published'] = engines_module.publish(q, only_first=not periodic)
        if changed := versions.enforce(q, worker_alive):
            result['versions'] = changed
            mine = [r for r in q.runners() if r['host'] == host]
    if not mine:
        data = snapshot_data(q.run_id, q)[1]
        if not dry_run:
            uiitems.compute(q, data)
        if not closed:   # the machine that manages the run may be the only one that knows a newer version
            result['events'] = notify(q, data, dry_run=dry_run)
        record_change(q, dry_run)
        return q, [], result | {'state': 'closed' if closed else 'watching'}
    if not dry_run:   # a dry run adds no confirmation of requests and no return to pending
        result['confirmed'] = store.confirm_local()
        for runner in mine:
            result['reconciled'] += q.reconcile(runner['name'])
    states = q.view()
    waiting = any(t['state'] in {'pending', 'paused', 'blocked'} for t in states)
    idle = []
    for runner in mine:
        name = runner['name']
        alive = worker_alive(q, name)
        own = any(t['state'] == 'running' and t.get('runner') == name and t.get('host') == host for t in states)
        # launch only workers that were asked to start (stopped is False) and have a task to take or one they were running
        want = runner.get('stopped') is False and not runner.get('released') and (waiting or own)
        action = 'running' if alive else 'idle'
        cannot = '' if alive or not want else engines_module.cannot_run(runner)
        if cannot:   # the engine is missing on this machine: the status shows it per machine (engines[].hosts)
            action = f'engine-unavailable: {cannot}'
        elif want and not alive and not dry_run:
            try:
                action = 'launched:' + launch_worker(q, name)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                action = f'launch-failed: {exc}'
                q.event(name, msg('msg.event.launch_failed'), text=str(exc)[:500])
        result['workers'][name] = action
        if action == 'idle':
            idle.append(runner)
    _, data = snapshot_data(q.run_id, q)
    if not dry_run and uiitems.compute(q, data):
        data['ui_items'] = uiitems.status(q)
    result['events'] = notify(q, data, dry_run=dry_run)
    record_change(q, dry_run, data)
    result['state'] = 'closed' if closed and not any(worker_alive(q, r['name']) for r in mine) else 'joined'
    return q, idle, result


def tend_now(run_ids):
    """Move this machine's part forward once right after a request is accepted. A failure does not stop anything: the next
    periodic step looks again."""
    results = []
    for run_id in dict.fromkeys(run_ids):
        try:
            result = tend_run(run_id, usage=False)
            results.append({k: result[k] for k in ('run_id', 'state', 'workers')})
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            results.append({'run_id': run_id, 'error': str(exc)[:300]})
    return results


def record_change(q, dry_run=False, data=None):
    """Only on a machine that has a session to notify, add the change to the list of notices not yet sent (changes of other
    machines arrive through the sync of the ledger)."""
    if dry_run or not live_module.notify_target():
        return
    data = data or snapshot_data(q.run_id, q)[1]
    public = status_module.public_status(data)
    live_module.record_change(q.run_id, public['job'].get('title') or q.job['name'], data, public)


def tend(run_id=None, dry_run=False):
    """Look at each run in the ledger in turn. Called by the timer (systemd, launchd) or by tend --loop. A run whose job
    definition has not arrived yet is looked at again next time. When there is a session to notify, the changes are sent at
    the end as one notice and its result is appended to the list."""
    results = []
    if localstop.stopped() and not dry_run:
        return [{'state': 'stopped-here', 'note': t('cli.dispatcher.tend.stopped_here', tool=names.TOOL)}]
    if not run_id and not dry_run:
        state_dir().mkdir(parents=True, exist_ok=True)
        _tend_beat().touch()
    for item in [run_id] if run_id else run_ids():
        try:
            results.append(tend_run(item, dry_run=dry_run))
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            results.append({'run_id': item, 'state': 'watching', 'error': str(exc)[:500]})
        except Exception as exc:   # an error nobody foresaw in one run (a plugin, for example) must not keep the others waiting
            results.append({'run_id': item, 'state': 'watching', 'error': f'{type(exc).__name__}: {exc}'[:500]})
    if live_module.notify_target():
        try:
            results.append({'notice': live_module.flush(dry_run=dry_run)})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            results.append({'notice': {'sent': False, 'reason': str(exc)[:300]}})
    return results


def _tend_beat():
    return timer_module.beat_path()


def tend_loop(every=None):
    """On a machine that cannot use a timer, repeat the periodic step of all runs instead. Only one runs per machine.
    Each round is a separate process, so runs added or removed and updates of the tool take effect from the next round."""
    state_dir().mkdir(parents=True, exist_ok=True)
    with open(state_dir() / 'tend-loop.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {'loop': t('cli.dispatcher.tend.loop_running')}
        pidfile = localstop.loop_pidfile()
        write_json(pidfile, osdeps.identity(os.getpid()))
        try:
            while (state_dir() / 'tend-loop.lock').exists():   # ends when the state folder is removed
                if localstop.stopped():
                    return {'loop': t('cli.dispatcher.tend.loop_stopped', tool=names.TOOL)}
                with open(state_dir() / 'tend-loop.log', 'w') as log:   # keep only the result of the last round
                    subprocess.run([str(entry()), 'tend'], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
                time.sleep(every or config.timer_seconds())   # without --every, the setting of this moment
            return {'loop': t('cli.dispatcher.tend.loop_no_state')}
        finally:
            with contextlib.suppress(OSError):
                pidfile.unlink()


def ensure_tend():
    """Whether the periodic step runs on this machine. Where there is no timer service, `tend --loop` is started."""
    kind = timer_module.kind()
    state = timer_module.state(kind)
    if state == 'stopped':
        return t('cli.dispatcher.tending.stopped', tool=names.TOOL)
    if state == 'off':
        return t('cli.dispatcher.tending.off', variable=names.env('TIMER'))
    if state == 'timer':
        return t('cli.dispatcher.tending.timer')
    if state in ('loop', 'running'):
        return t('cli.dispatcher.tending.running')
    if kind in ('systemd', 'launchd'):
        return t('cli.dispatcher.tending.install', tool=names.TOOL)
    timer_module.start_loop()
    return t('cli.dispatcher.tending.started_loop')


# ---- material for updating the artifact ----

def snapshot_data(run_id, q=None):
    """For one run, put the status aggregated from the ledger and the state of the requests together."""
    q = q or open_queue(run_id)
    data = status_module.build_status(q)
    current = {r['name']: r for r in q.runners()}
    for runner in data['runners']:
        runner['stopped'] = current.get(runner['name'], {}).get('stopped')
    overlay = q.overlay()
    data['ops'] = ops_module.Store(q).rows()
    data['resolved_alerts'] = overlay['resolved']
    data['closed'] = overlay['closed']
    data['fleet'] = 'closed' if overlay['closed'] else 'running' if any(r.get('stopped') is False and not r.get('released') for r in current.values()) else 'idle'
    q.save_seen()
    return q, data


def open_runs():
    """The runs in the ledger that are not closed. Runs that cannot be read (the job definition has not arrived) are left out."""
    found = []
    for run_id in run_ids():
        try:
            if not open_queue(run_id).overlay()['closed']:
                found.append(run_id)
        except (OSError, ValueError, KeyError):
            continue
    return found


def snapshot(runs, template=None, out=None, slug=''):
    """Make the files of the page. For one run: status.json. For several: status-<run id>.json per run and one page that
    switches between all of them. Only the public status (status.public_status) goes in. Publishing (MCP) is done by the agent."""
    runs = [runs] if isinstance(runs, str) else list(runs)
    if not runs:
        raise ValueError(t('cli.dispatcher.snapshot.no_open_run'))
    items, errors = [], []
    for run_id in runs:
        try:
            items.append(snapshot_data(run_id))
        except (OSError, ValueError, KeyError) as exc:
            if len(runs) == 1:
                raise
            errors.append({'run_id': run_id, 'error': str(exc)[:300]})   # a run that cannot be read is left out
    if not items:
        raise ValueError(t('cli.dispatcher.snapshot.nothing', runs=', '.join(e['run_id'] for e in errors)))
    single = len(runs) == 1
    out = Path(out) if out else items[0][0].local_dir / 'page' if single else shared_dir() / 'page'
    out.mkdir(parents=True, exist_ok=True)
    public = [status_module.public_status(data) for _, data in items]
    titles = [p['job'].get('title') or p['job']['name'] for p in public]
    entries = []
    for (q, data), shown, title in zip(items, public, titles):
        name = 'status.json' if single else f'status-{q.run_id}.json'
        (out / name).write_text(status_module.dumps(shown, indent=2) + '\n', encoding='utf-8')
        # runs with the same title are told apart by the end of the run id
        label = title if titles.count(title) == 1 else t('cli.dispatcher.snapshot.label', title=title, suffix=q.run_id.rsplit('-', 1)[-1])
        entries.append({'run_id': q.run_id, 'label': label, 'status': tilde(out / name), 'totals': data['totals'], 'fleet': data['fleet'],
                        'ops_open': sum(o['state'] == 'accepted' for o in data['ops'])})
    result = entries[0] if single else {'runs': entries, 'skipped': errors}
    if template:
        page = out / 'index.html'
        text = Path(template).read_text(encoding='utf-8')
        if single:
            text = status_module.replace_status_data(text, public[0])
        else:
            text = status_module.replace_status_sets(text, [(shown, e['label']) for shown, e in zip(public, entries)])
        if slug:
            text = status_module.replace_page_config(text, slug=slug)
        page.write_text(text, encoding='utf-8')
        result['page'] = tilde(page)
    return result


# ---- sending requests and waiting ----

def _values(pairs):
    """Turn a list of KEY=VALUE into arguments. A value is read as JSON and, when that fails, kept as a string."""
    values = {}
    for pair in pairs:
        key, _, raw = pair.partition('=')
        try:
            values[key] = json.loads(raw)
        except ValueError:
            values[key] = raw
    return values


def operate(run_id, kind, items=(), text='', by='', failed=False):
    """Send a request and apply this machine's part at once. items are the targets (worker names or task ids, several
    allowed) and KEY=VALUE arguments. A task added by task.rerun gets the next free number as its id. failed makes every
    failed task the target of task.retry."""
    q = open_queue(run_id)
    pairs = [i for i in items if re.match(r'[a-z_]+=', i)]
    targets, args = [i for i in items if i not in pairs], _values(pairs)
    if failed:
        if kind != 'task.retry' or targets:
            raise ValueError(t('cli.dispatcher.op.failed_only'))
        targets = [t['id'] for t in q.view() if t['state'] == 'failed']
        if not targets:
            return {'ops': [], 'note': t('cli.dispatcher.op.no_failed')}
    needs = kind in ops_module.WORKER_KINDS | ops_module.TASK_KINDS
    if needs and not targets:
        raise ValueError(t('cli.dispatcher.op.needs_worker' if kind in ops_module.WORKER_KINDS else 'cli.dispatcher.op.needs_task', kind=kind))
    if targets and kind in ops_module.FLEET_KINDS | ops_module.PAGE_KINDS | ops_module.USAGE_KINDS | ops_module.RUN_KINDS or len(targets) > 1 and 'id' in args:
        raise ValueError(t('cli.dispatcher.op.bad_target', kind=kind, targets=', '.join(targets)))
    tasks = {t['id']: t for t in q.raw_states()}
    used, docs = set(tasks), []
    for target in targets or ['']:
        own = dict(args)
        if kind == 'task.rerun' and 'id' not in own:
            root = (tasks.get(target) or {}).get('origin') or target
            own['id'] = next(name for n in range(2, 10000) if (name := f'{root}-{n}') not in used)
            used.add(own['id'])
        op_id = ops_module.new_id()
        docs.append({'id': op_id, 'data': {'id': op_id, 'run': q.run_id, 'kind': kind, 'target': target, 'args': own, 'text': text, 'by': by, 'at': now()}})
    outcomes = ops_module.Store(q).sync(docs)['outcomes']
    q.save_seen()
    result = {'tend': tend_now([run_id])} if any(o['state'] != 'rejected' for o in outcomes) else {}
    q.forget_overlay()   # also read the records the call just made added
    rows = {r['id']: r for r in ops_module.Store(q).rows()}
    shown = []
    for doc, outcome in zip(docs, outcomes, strict=True):
        row = rows.get(doc['id'], outcome)
        added = {'added': doc['data']['args']['id']} if kind == 'task.rerun' else {}
        shown.append({'id': doc['id'], 'kind': kind, 'target': doc['data']['target'], **added, 'state': row['state'], 'result': local_text(row['result'])})
    return {'ops': shown} | result | after_change(run_id)


def local_text(value):
    """A record text (a message object or a plain string) as printed by a command of this machine."""
    return i18n.render(value) if i18n.is_msg(value) else value


def after_change(run_id):
    """At the end of a command that changed the ledger, end the wait of the page updater and check that the periodic step runs."""
    data = status_module.build_status(open_queue(run_id))
    found = versions.outdated(data['runners'], data['old_machines'])
    return {'page': [live_module.poke(slug) for slug in live_module.pages_of(run_id)], 'tending': ensure_tend()} | ({'old_versions': found} if found else {})


def _agent_request(run_id, op_id):
    """The queue and the store of a run, for a request that the agent handles (request, comment)."""
    q = open_queue(run_id)
    store = ops_module.Store(q)
    op = next((o for o in store.accepted() if o['id'] == op_id), None)
    if op is None or op['handler'] != 'agent':
        raise ValueError(t('cli.dispatcher.reply.not_agent', op=op_id))
    return q, store


def ask(run_id, op_id, question):
    """Show on the page that a request waits for the user's answer to this question. An empty question ends the wait."""
    _, store = _agent_request(run_id, op_id)
    if any(row['id'] == op_id and row['state'] != 'accepted' for row in store.rows()):
        raise ValueError(t('cli.dispatcher.reply.closed', op=op_id))
    question = question.strip()[:1000]
    live_module.set_question(run_id, op_id, question)
    return {'asking': question} | after_change(run_id)


def reply(run_id, op_id, text, failed=False):
    """Write the result of a request that the agent handles."""
    q, store = _agent_request(run_id, op_id)
    closed = store.record(op_id, 'failed' if failed else 'applied', text)
    live_module.set_question(run_id, op_id)
    q.save_seen()
    return {'closed': closed} | after_change(run_id)


def stalled_workers(q, since=0):
    """The workers that were asked to start but whose machine does nothing: this machine while it is stopped (stop),
    or a worker without a heartbeat for longer than the lease (assignment.claim_lease_seconds, the same limit after
    which a running task counts as not responding). The time counts from the request that started the worker, or from
    since when that is later, so that a worker just asked to start is given the time to come up."""
    asked, out = {}, []
    for op in ops_module.Store(q).accepted():
        if op['kind'] in ('fleet.start', 'worker.start', 'worker.add'):
            try:
                at = ops_module._when(op.get('taken_at')).timestamp()
            except (OverflowError, ValueError, OSError):   # a time that cannot be read
                at = 0
            for name in ([op['target']] if op['kind'] != 'fleet.start' else [r['name'] for r in q.runners()]):
                asked[name] = max(asked.get(name, 0), at)
    for runner in q.runners():
        if runner.get('stopped') is not False or runner.get('released'):
            continue
        name, host = runner['name'], runner['host']
        if host == q.host and localstop.stopped(q.run_id):
            out.append({'name': name, 'host': host, 'why': 'machine_stopped'})
        elif not q.worker_alive(host, name) and time.time() - max(asked.get(name, 0), since) > q.lease():
            out.append({'name': name, 'host': host, 'why': 'no_heartbeat'})
    return out


def wait(run_id, timeout=0, ignore=()):
    """Wait until there is neither a task to take nor a running one, or a task fails or stops responding. Returns at once when
    no worker is running, and when nothing runs and every worker asked to start is stalled (stalled_workers). ignore holds
    tasks already known to have failed, which do not end the wait."""
    end = time.monotonic() + timeout if timeout else None
    began = time.time()
    q = open_queue(run_id)
    while True:
        q.forget_overlay()
        if q.refresh().version != q.definition.get('version', 1):
            q = open_queue(run_id)   # the job definition has a newer version
        _, data = snapshot_data(run_id, q)
        trouble = [{'id': task['id'], 'state': 'stale' if task.get('stale') else 'failed'} for task in data['tasks']
                   if (task.get('stale') or task['state'] == 'failed') and task['id'] not in ignore]
        left = sum(data['totals'][k] for k in OPEN)
        stalled = stalled_workers(q, began)
        asked = [r for r in q.runners() if r.get('stopped') is False and not r.get('released')]
        nobody = bool(asked) and len(stalled) == len(asked) and not data['totals']['running']
        reason = (t('cli.dispatcher.wait.failed') if trouble else t('cli.dispatcher.wait.nothing_left') if not left
                  else t('cli.dispatcher.wait.no_worker') if data['fleet'] != 'running' and not data['totals']['running']
                  else t('cli.dispatcher.wait.stalled') if nobody
                  else t('cli.dispatcher.wait.timeout') if end and time.monotonic() >= end else '')
        if reason:
            return {'run_id': run_id, 'reason': reason, 'totals': data['totals'], 'fleet': data['fleet'], 'tasks': trouble, 'stalled_workers': stalled,
                    'old_versions': versions.outdated(data['runners'], data['old_machines'])}
        time.sleep(float(os.environ.get('AGENT_FLEET_WAIT_SECONDS', '10')))


def begin(def_dir, slug='', go=False, dry_run=False, language=''):
    """Start a run, register it on the page when slug is given, and start the Fleet when go is set."""
    result = start(def_dir, dry_run=dry_run, language=language)
    if dry_run:
        return result
    run_id = result['run_id']
    if slug:
        result['registered'] = live_module.register(slug, add=[run_id])
    if go:
        runners = [r for r in open_queue(run_id).runners() if not r.get('released')]
        if any(r.get('stopped') is not False for r in runners):   # no second request when every worker has already been asked to start
            return result | operate(run_id, 'fleet.start')
    return result | {'tend': tend_now([run_id])} | after_change(run_id)


# ---- commands ----

PAGE_TEMPLATE = Path(__file__).resolve().parent / 'page.html'
STRING_KEYS = ('host', 'language', 'ledger', 'work_dir', 'events.dir', 'events.command', 'notify.session', 'notify.command')


def page_template():
    """The built page that ships with the tool."""
    if not PAGE_TEMPLATE.is_file():
        raise ValueError(t('cli.dispatcher.page_missing', file=str(PAGE_TEMPLATE)))
    return PAGE_TEMPLATE


def parser():
    p = argparse.ArgumentParser(prog=names.TOOL, description=t('cli.description'))
    p.add_argument('--version', action='version', version=f'{names.TOOL} {names.VERSION}')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('run', help=t('cli.run.help'), add_help=False).add_argument('rest', nargs=argparse.REMAINDER)
    conf = sub.add_parser('config', help=t('cli.config.help')).add_subparsers(dest='config_command', required=True)
    conf.add_parser('show', help=t('cli.config.show.help'))
    conf.add_parser('get', help=t('cli.config.get.help')).add_argument('key')
    setter = conf.add_parser('set', help=t('cli.config.set.help'))
    setter.add_argument('key')
    setter.add_argument('value')
    conf.add_parser('unset', help=t('cli.config.unset.help')).add_argument('key')
    sub.add_parser('where', help=t('cli.where.help')).add_argument('place')
    lang = sub.add_parser('lang', help=t('cli.lang.help')).add_subparsers(dest='lang_command', required=True)
    lang.add_parser('list', help=t('cli.lang.list.help')).add_argument('--json', action='store_true', help=t('cli.list.json.help'))
    init = lang.add_parser('init', help=t('cli.lang.init.help'))
    init.add_argument('code')
    init.add_argument('-o', '--output', required=True, metavar='FILE')
    init.add_argument('--missing', action='store_true', help=t('cli.lang.init.missing.help'))
    check = lang.add_parser('check', help=t('cli.lang.check.help')).add_mutually_exclusive_group(required=True)
    check.add_argument('file', nargs='?')
    check.add_argument('--plugin', metavar='FOLDER', help=t('cli.lang.check.plugin.help'))
    lang.add_parser('add', help=t('cli.lang.add.help')).add_argument('file')
    lang.add_parser('remove', help=t('cli.lang.remove.help')).add_argument('code')
    ev = sub.add_parser('events', help=t('cli.events.help')).add_subparsers(dest='events_command', required=True)
    past = ev.add_parser('list', help=t('cli.events.list.help'))
    past.add_argument('--run', help=t('cli.events.run.help'))
    past.add_argument('--since', help=t('cli.events.since.help'))
    past.add_argument('--json', action='store_true', help=t('cli.list.json.help'))
    waiting = ev.add_parser('wait', help=t('cli.events.wait.help'))
    waiting.add_argument('--run', help=t('cli.events.run.help'))
    waiting.add_argument('--timeout', type=float, default=0, help=t('cli.events.timeout.help'))
    tm = sub.add_parser('timer', help=t('cli.timer.help')).add_subparsers(dest='timer_command', required=True)
    tm.add_parser('show', help=t('cli.timer.show.help'))
    tm.add_parser('install', help=t('cli.timer.install.help'))
    tm.add_parser('remove', help=t('cli.timer.remove.help'))
    sub.add_parser('shim', help=t('cli.shim.help')).add_argument('--dir', help=t('cli.shim.dir.help'))
    sub.add_parser('doctor', help=t('cli.doctor.help'))
    plug = sub.add_parser('plugins', help=t('cli.plugins.help')).add_subparsers(dest='plugins_command', required=True)
    plug.add_parser('list', help=t('cli.plugins.list.help')).add_argument('--json', action='store_true', help=t('cli.list.json.help'))
    padd = plug.add_parser('add', help=t('cli.plugins.add.help'))
    padd.add_argument('folder')
    padd.add_argument('--name', default='', help=t('cli.plugins.add.name.help'))
    plug.add_parser('remove', help=t('cli.plugins.remove.help')).add_argument('which', metavar='NAME|FOLDER')
    fresh = sub.add_parser('new', help=t('cli.new.help'))
    fresh.add_argument('template', nargs='?', help=t('cli.new.template.help'))
    fresh.add_argument('folder', nargs='?', help=t('cli.new.folder.help'))
    fresh.add_argument('--list', action='store_true', help=t('cli.new.list.help'))
    fresh.add_argument('--json', action='store_true', help=t('cli.new.json.help'))
    ui = sub.add_parser('ui', help=t('cli.ui.help')).add_subparsers(dest='ui_command', required=True)
    ui.add_parser('list', help=t('cli.ui.list.help')).add_argument('--json', action='store_true', help=t('cli.list.json.help'))
    ui.add_parser('add', help=t('cli.ui.add.help')).add_argument('file')
    ui.add_parser('remove', help=t('cli.ui.remove.help')).add_argument('id')
    for name, text, text_all in (('stop', 'cli.stop.help', 'cli.stop.all.help'), ('resume', 'cli.resume.help', 'cli.resume.all.help')):
        item = sub.add_parser(name, help=t(text))
        item.add_argument('run_id', nargs='?')
        item.add_argument('--all', action='store_true', help=t(text_all))
    begin = sub.add_parser('start', help=t('cli.start.help'))
    begin.add_argument('def_dir')
    begin.add_argument('--slug', default='', help=t('cli.start.slug.help'))
    begin.add_argument('--go', action='store_true', help=t('cli.start.go.help'))
    begin.add_argument('--dry-run', action='store_true', help=t('cli.start.dry_run.help'))
    begin.add_argument('--language', default='', metavar='CODE', help=t('cli.start.language.help'))
    sub.add_parser('runs', help=t('cli.runs.help')).add_argument('--json', action='store_true', help=t('cli.list.json.help'))
    sub.add_parser('usage', help=t('cli.usage.help')).add_argument('run_id')
    tender = sub.add_parser('tend', help=t('cli.tend.help'))
    tender.add_argument('run_id', nargs='?')
    tender.add_argument('--dry-run', action='store_true', help=t('cli.tend.dry_run.help'))
    tender.add_argument('--loop', action='store_true', help=t('cli.tend.loop.help'))
    tender.add_argument('--every', type=float, help=t('cli.tend.every.help'))
    snap = sub.add_parser('snapshot', help=t('cli.snapshot.help'))
    snap.add_argument('run_id', nargs='*', help=t('cli.snapshot.run_id.help'))
    snap.add_argument('--slug', default='', help=t('cli.snapshot.slug.help'))
    snap.add_argument('--template', help=t('cli.snapshot.template.help'))
    snap.add_argument('--out', help=t('cli.snapshot.out.help'))
    page = sub.add_parser('page', help=t('cli.page.help'))
    pages = page.add_subparsers(dest='page_command', required=True)

    def page_command(name, text, **kw):
        item = pages.add_parser(name, help=text)
        item.add_argument('--slug', help=t('cli.page.slug.help'), **({'required': True} | kw))
        return item

    pset = page_command('set', t('cli.page.set.help'))
    pset.add_argument('--owner', help=t('cli.page.set.owner.help'))
    pset.add_argument('--add', action='append', default=[], metavar='RUN_ID', help=t('cli.page.set.add.help'))
    pset.add_argument('--remove', action='append', default=[], metavar='RUN_ID', help=t('cli.page.set.remove.help'))
    page_command('brief', t('cli.page.brief.help')).add_argument('--ok', default='', metavar='PLAN', help=t('cli.page.brief.ok.help'))
    page_command('take', t('cli.page.take.help')).add_argument('--file', required=True, help=t('cli.page.take.file.help'))
    pnext = page_command('next', t('cli.page.next.help'))
    pnext.add_argument('--start', action='store_true', help=t('cli.page.next.start.help'))
    pnext.add_argument('--ok', default='', metavar='PLAN', help=t('cli.page.next.ok.help'))
    pplan = page_command('plan', t('cli.page.plan.help'), required=False)
    pplan.add_argument('--asset', action='append', default=[], metavar='KEY=ID', help=t('cli.page.plan.asset.help'))
    psource = pplan.add_mutually_exclusive_group()
    psource.add_argument('--requests', metavar='JSON', help=t('cli.page.plan.requests.help'))
    psource.add_argument('--text', metavar='FILE', help=t('cli.page.plan.text.help'))
    pver = page_command('versions', t('cli.page.versions.help'))
    pver.add_argument('found', nargs='*', metavar='PATH=VERSION', help=t('cli.page.versions.found.help'))
    pver.add_argument('--forget', action='store_true', help=t('cli.page.versions.forget.help'))
    page_command('poke', t('cli.page.poke.help'), required=False)
    pages.add_parser('scan', help=t('cli.page.scan.help')).add_argument('run_id')
    page_command('show', t('cli.page.show.help'))
    note = sub.add_parser('notify', help=t('cli.notify.help'))
    note.add_argument('--set', dest='value', help=t('cli.notify.set.help'))
    note.add_argument('--off', action='store_true', help=t('cli.notify.off.help'))
    op = sub.add_parser('op', help=t('cli.op.help'))
    op.add_argument('run_id')
    op.add_argument('kind', choices=sorted(ops_module.KINDS), metavar=t('cli.op.kind.metavar'))
    op.add_argument('items', nargs='*', metavar=t('cli.op.items.metavar'), help=t('cli.op.items.help'))
    op.add_argument('--text', default='', help=t('cli.op.text.help'))
    op.add_argument('--by', default='', help=t('cli.op.by.help'))
    op.add_argument('--failed', action='store_true', help=t('cli.op.failed.help'))
    answer = sub.add_parser('reply', help=t('cli.reply.help'))
    answer.add_argument('run_id')
    answer.add_argument('id')
    outcome = answer.add_mutually_exclusive_group(required=True)
    outcome.add_argument('--result', help=t('cli.reply.result.help'))
    outcome.add_argument('--ask', metavar=t('cli.reply.ask.metavar'), help=t('cli.reply.ask.help'))
    answer.add_argument('--failed', action='store_true', help=t('cli.reply.failed.help'))
    listing = sub.add_parser('ops', help=t('cli.ops.help'))
    listing.add_argument('run_id')
    listing.add_argument('--open', action='store_true', help=t('cli.ops.open.help'))
    waiter = sub.add_parser('wait', help=t('cli.wait.help'))
    waiter.add_argument('run_id')
    waiter.add_argument('--timeout', type=float, default=0, help=t('cli.wait.timeout.help'))
    waiter.add_argument('--ignore', action='append', default=[], metavar=t('cli.wait.ignore.metavar'), help=t('cli.wait.ignore.help'))
    return p


def _config_command(args):
    name = args.config_command
    if name == 'show':
        return config.shown()
    if name == 'get':
        return {args.key: config.get(args.key)}
    if name == 'unset':
        return {'unset': args.key, 'changed': config.unset(args.key)}
    raw = args.value
    if args.key in STRING_KEYS or args.key.startswith('roots.'):
        value = raw.strip()
    else:
        import yaml
        try:
            value = yaml.safe_load(raw)
        except yaml.YAMLError:
            value = raw
    config.set_value(args.key, value)
    result = {args.key: value}
    if args.key == 'ledger':
        # Joining a ledger is a matter of trust; say so where the choice is made
        result['note'] = t('cli.config.ledger_trust')
        if places.below_home(value):
            result['warning'] = t('cli.doctor.ledger_home', place=value)
    return result


def _lang_command(args):
    """Returns (value, exit code)."""
    name = args.lang_command
    if name == 'list':
        return i18n.listing(), 0
    if name == 'init':
        target = Path(os.path.expanduser(args.output))
        if target.exists():
            raise ValueError(t('cli.lang.init.exists', file=str(target)))
        data = i18n.missing(args.code) if args.missing else i18n.template(args.code)
        if args.missing and not data['messages']:
            return {'keys': 0, 'note': t('cli.lang.init.nothing_missing', code=args.code)}, 0
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        hint = t('cli.lang.init.next_missing', tool=names.TOOL, file=str(target)) if args.missing else t('cli.lang.init.next', tool=names.TOOL, file=str(target))
        return {'file': str(target), 'keys': len(data['messages']), 'next': hint}, 0
    if name == 'check':
        if args.plugin:
            result = i18n.check_plugin(args.plugin)
            return result, 1 if any(pack['errors'] for pack in result['packs']) else 0
        shipped = i18n.SHIPPED / args.file
        result = i18n.check_shipped(args.file) if config.LANGUAGE.fullmatch(args.file) and shipped.is_dir() else i18n.check(i18n.read_pack(args.file))
        return result, 1 if result['errors'] else 0
    if name == 'add':
        result = i18n.add(args.file)
        return result, 0 if result['installed'] else 1
    return i18n.remove(args.code), 0


def _timer_command(args):
    name = args.timer_command
    if name == 'show':
        return timer_module.show()
    if name == 'install':
        return timer_module.install()
    return timer_module.remove()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['run']:
        from . import cli   # the per-run commands: agent-fleet run <run-id> <subcommand>
        return cli.main(argv[1:])
    code, readable = 0, None   # readable: how a list command prints its value without --json
    try:
        args = parser().parse_args(argv)
        cmd = args.command
        if cmd == 'config':
            value = _config_command(args)
        elif cmd == 'where':
            print(places.resolve(args.place))
            return 0
        elif cmd == 'lang':
            value, code = _lang_command(args)
            readable = listing.languages if args.lang_command == 'list' else None
        elif cmd == 'events':
            if args.events_command == 'list':
                value, readable = events_module.read(run_id=args.run, since=args.since), listing.milestones
            else:
                value = events_module.wait(run_id=args.run, timeout=args.timeout)
        elif cmd == 'timer':
            if args.timer_command == 'show':   # the files are shown as they would be written, not as JSON strings
                print(timer_module.show_text())
                return 0
            value = _timer_command(args)
        elif cmd == 'shim':
            value = shim.install(args.dir)
        elif cmd == 'doctor':
            from . import doctor
            value = doctor.run()
            code = 0 if value['ok'] else 1
        elif cmd == 'plugins':
            from .plugins import manifest
            readable = listing.plugins if args.plugins_command == 'list' else None
            value = (manifest.add(args.folder, name=args.name) if args.plugins_command == 'add'
                     else manifest.remove(args.which) if args.plugins_command == 'remove' else plugins_listing())
        elif cmd == 'new':
            from . import scaffold
            if args.list:
                value, readable = scaffold.listing(), listing.templates
            elif args.template and args.folder:
                value = scaffold.new(args.template, args.folder)
            else:
                raise ValueError(t('cli.new.usage', tool=names.TOOL))
        elif cmd == 'ui':
            readable = listing.items if args.ui_command == 'list' else None
            value = uiitems.listing() if args.ui_command == 'list' else uiitems.add(args.file) if args.ui_command == 'add' else uiitems.remove(args.id)
        elif cmd == 'stop':
            value = localstop.stop(args.run_id, everything=args.all)
        elif cmd == 'resume':
            value = localstop.resume(args.run_id, everything=args.all)
            value['tending'] = ensure_tend()
        elif cmd == 'start':
            value = begin(args.def_dir, slug=args.slug, go=args.go, dry_run=args.dry_run, language=args.language)
        elif cmd == 'runs':
            value, readable = run_ids(), listing.runs
        elif cmd == 'usage':
            value = {'done': usage_module.refresh(open_queue(args.run_id))}
        elif cmd == 'tend':
            value = tend_loop(args.every) if args.loop else tend(args.run_id, dry_run=args.dry_run)
        elif cmd == 'snapshot':
            runs = args.run_id or (live_module.load_memory(args.slug)['runs'] if args.slug else open_runs())
            value = snapshot(runs[0] if len(runs) == 1 and args.run_id else runs, template=args.template or page_template(), out=args.out, slug=args.slug)
        elif cmd == 'page':
            from . import page as page_module   # page imports dispatcher, so it is imported here
            value = page_module.command(args)
            if args.page_command in {'next', 'plan', 'take', 'versions'}:   # output the updater reads is one short line
                print(json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str))
                return 0
            if args.page_command == 'brief':
                print(value)
                return 0
        elif cmd == 'notify':
            if args.off:
                config.unset('notify')
            elif args.value:
                config.set_value('notify', {'session': args.value.strip()})
            target, command = live_module.notify_target(), config.notify_command()
            value = {'notify': config.notify_session(), 'session': '' if command else target}
            if command:
                value['command'] = command
        elif cmd == 'op':
            value = operate(args.run_id, args.kind, args.items, text=args.text, by=args.by, failed=args.failed)
        elif cmd == 'reply':
            value = reply(args.run_id, args.id, args.result, failed=args.failed) if args.ask is None else ask(args.run_id, args.id, args.ask)
        elif cmd == 'wait':
            value = wait(args.run_id, timeout=args.timeout, ignore=args.ignore)
        else:
            rows = ops_module.Store(open_queue(args.run_id)).rows()
            rows = [r | {'result': local_text(r['result'])} for r in rows]
            value = [r for r in rows if r['state'] == 'accepted'] if args.open else rows
        print(readable(value) if readable and not args.json else json.dumps(value, ensure_ascii=False, indent=2, default=str))
        return code
    except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f'{names.TOOL}: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
