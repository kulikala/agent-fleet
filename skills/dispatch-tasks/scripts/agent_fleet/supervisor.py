"""The supervisor of each worker: it takes tasks, starts runs, watches them to the end, waits on usage, and stops them
after checking the PID. It only appends events and heartbeats to the ledger. The output is copied to the output folder
on completion (queue.done)."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time

from . import config as config_module
from . import engines, i18n, localstop, names, osdeps, places, shim
from .plugins import engines as kinds
from . import probe as probe_module
from . import slots
from .i18n import msg, t


def _stamp(q):
    """What tells a restart is needed: the sources of the tool and the version of the frozen job definition."""
    files = sorted(Path(__file__).parent.glob('*.py'))
    q.refresh()
    return tuple((str(p), hashlib.sha256(p.read_bytes()).hexdigest()) for p in files) + (('version', q.version),)


def run_lock_path(q, runner):
    """One lock per run and worker on this machine: two supervisors of the same worker of the same run never run at once."""
    return config_module.state_dir() / 'supervisors' / f'{q.run_id}-{places.short_hash(runner)}.lock'


def _hold_lock(path, env, message):
    """Take a lock. A restarted supervisor reuses the fd inherited from the previous one (environment variable `env`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    inherited = os.environ.pop(env, None)
    if inherited is not None:
        fd = int(inherited)
        try:
            same = os.fstat(fd).st_ino == path.stat().st_ino
        except OSError:
            same = False
        if same:
            handle = os.fdopen(fd, 'a+')
            os.set_inheritable(handle.fileno(), True)
            return handle
        if env == 'AGENT_FLEET_LOCK_FD':
            raise ValueError(t('cli.supervisor.lock_mismatch'))
    handle = path.open('a+')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise ValueError(message) from None
    os.set_inheritable(handle.fileno(), True)
    return handle


# A process is told apart by its pid and its start time (osdeps.py), so that a reused pid is never stopped
identity = osdeps.identity
stop_process = osdeps.stop_group
STOP_SECONDS = 15   # how long a run that was asked to end in the engine's own way may take


def stop_child(engine, child):
    """End a run. An engine that can end it itself is asked first, so that the session can be continued; whatever is
    still there afterwards is stopped with its process group. True when it was stopped or had already ended."""
    if osdeps.same(child.identity):
        session = engine.collect(child.output_text()).get('session')
        if session and engine.stop(session):
            end = time.monotonic() + STOP_SECONDS
            while osdeps.same(child.identity) and time.monotonic() < end:
                time.sleep(.05)
            if not osdeps.same(child.identity):
                return True
    return stop_process(child.identity)


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def selfcheck(q, runner):
    item = q.runner(runner)
    if item.get('released'):
        raise ValueError(t('cli.supervisor.released', runner=runner))
    engines.effective_caps(item)
    # compile only; nothing is written to a shared folder or __pycache__.
    for file in Path(__file__).parent.glob('*.py'):
        compile(file.read_bytes(), str(file), 'exec')
    return True


def _deadline(until):
    if until is None:
        return float('inf')
    if isinstance(until, (int, float)):
        return float(until)
    if re.fullmatch(r'\d\d:\d\d', until):
        now = dt.datetime.now()
        parsed = now.replace(hour=int(until[:2]), minute=int(until[3:]), second=0, microsecond=0)
        return parsed.timestamp()
    return dt.datetime.fromisoformat(until).timestamp()


def running_here(q, runner):
    """Is the supervisor of a worker running on this machine? Only when both the pid and the start time match."""
    for path in (run_lock_path(q, runner).with_suffix('.pid'), q.local_dir / f'supervisor_{runner}.pid'):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if osdeps.same(record):
            return True
    return False


def _snapshot(runner, usage, hold, alive=True, now=None, previous=None, read=None):
    """The usage and hold to put in a heartbeat. five_hour and seven_day carry the configured cap (cap).
    windows keeps every window returned; a window missing from this reading (such as Fable) keeps its previous value.
    read is (time of the attempt, reason it failed). The reason is empty when the read worked. Without read, the previous
    values are kept."""
    now = time.time() if now is None else now
    reset = ((usage or {}).get('seven_day') or {}).get('resets') or 0
    c5, c7 = engines.effective_caps(runner, now, reset)
    out = {'at': (usage or {}).get('at'), 'alive': alive, 'cap_local': engines.machine_cap(runner),
           'last_seen': dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(), 'hold': hold}
    for name, cap in [('five_hour', c5), ('seven_day', c7)]:
        values = dict((usage or {}).get(name) or {})
        reset_at = values.get('resets')
        if isinstance(reset_at, str):
            reset_at = dt.datetime.fromisoformat(reset_at.replace('Z', '+00:00')).timestamp()
        if reset_at and reset_at <= now:
            values['pct'] = 0
        out[name] = {'pct': values.get('pct'), 'resets': reset_at, 'cap': cap}
    windows = engines.merge_windows((previous or {}).get('windows'), (usage or {}).get('windows'))
    for kind, window in windows.items():
        if window.get('resets_at') and engines._epoch(window['resets_at']) <= now:
            window['used_percent'] = 0
        if kind in ('five_hour', 'seven_day'):
            window['cap'] = out[kind]['cap']
    out['windows'] = windows
    if read is not None:
        out['read_at'] = dt.datetime.fromtimestamp(read[0], dt.timezone.utc).isoformat()
        out['error'] = read[1] or ''
    else:
        out['read_at'] = (previous or {}).get('read_at')
        out['error'] = (previous or {}).get('error') or ''
    extra = (usage or {}).get('using_extra_usage')
    out['using_extra_usage'] = extra if usage else (previous or {}).get('using_extra_usage')
    return out


def _age(usage, now):
    """Seconds since the observation time of a reading. Infinite when there is no value or the time cannot be read."""
    at = (usage or {}).get('at')
    try:
        return now - dt.datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, AttributeError):
        return float('inf')


def _limited(snapshot, margin=0):
    for name, room in [('five_hour', margin), ('seven_day', min(1, margin))]:
        window = snapshot[name]
        if window['pct'] is not None and window['pct'] >= window['cap'] - room:
            return True
    return False


def attempt_dir(task):
    """Name of this machine's work folder of a run. After a retry (gen), records of earlier generations are not overwritten."""
    return str(task.get('attempt', 1)) if not task.get('gen') else f'g{task["gen"]}-{task.get("attempt", 1)}'


ADOPTED_RETRIES = 20   # how often in a row an adopted process may fail to be identified before it counts as gone


def _exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class AdoptedProcess:
    def __init__(self, record):
        self.record, self.pid, self.returncode = record, record['pid'], None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.returncode = os.waitstatus_to_exitcode(status)
                return self.returncode
        except ChildProcessError:
            pass
        found = identity(self.pid)
        if found == self.record:
            self.unseen = 0
            return None
        if found is None and _exists(self.pid):
            # the process is there but could not be told apart this time (`ps` failed or timed out): ask again
            self.unseen = getattr(self, 'unseen', 0) + 1
            if self.unseen < ADOPTED_RETRIES:
                return None
        # the exit code of a run whose parent was another supervisor cannot be read; the completion condition decides.
        self.returncode = 0
        return 0

    def wait(self):
        while self.poll() is None:
            time.sleep(.05)
        return self.returncode


class Child:
    def __init__(self, q, runner, task, local):
        self.task = task
        self.id = task['id']
        self.began = time.time()
        self.stop_reason = ''
        self.local = local / self.id / attempt_dir(task)
        self.local.mkdir(parents=True, exist_ok=True)
        self.values = engines.values_for(q, task, local)
        self.prompt_path = self.local / 'prompt.md'
        self.prompt_path.write_text(engines.prompt_text(q, task, self.values), encoding='utf-8')
        self.output = self.local / 'stdout.jsonl'
        self.error = self.local / 'stderr.log'
        self.handles = [self.output.open('w'), self.error.open('w')]
        self.process = subprocess.Popen(engines.command(q, runner, task, local, self.prompt_path, resolve=True),
                                        cwd=engines.workdir(q, runner, task, local), stdout=self.handles[0], stderr=self.handles[1],
                                        stdin=subprocess.DEVNULL, start_new_session=True,
                                        env={**os.environ, **engines.environment(q, runner, task, local, self.prompt_path),
                                             names.env('RUNNER'): runner['name'], names.env('HOST'): q.host})
        self.identity = identity(self.process.pid)
        _write(self.local / 'process.json', {'identity': self.identity, 'task': self.id, 'began': self.began})

    @classmethod
    def adopt(cls, task, local, record):
        child = cls.__new__(cls)
        child.task, child.id = task, task['id']
        child.local = local / task['id'] / attempt_dir(task)
        try:
            saved = json.loads((child.local / 'process.json').read_text())
        except (ValueError, OSError):
            saved = {}
        child.began = saved.get('began', time.time())
        child.identity = record
        child.process = AdoptedProcess(record)
        child.stop_reason = ''
        child.output = child.local / 'stdout.jsonl'
        child.error = child.local / 'stderr.log'
        child.handles = []
        return child

    def outputs(self):
        """The last part of the output and of the error output."""
        parts = []
        for path in [self.output, self.error]:
            try:
                parts.append(path.read_text(errors='replace')[-100000:])
            except OSError:
                parts.append('')
        return parts

    def output_text(self):
        return '\n'.join(self.outputs())

    def failure(self, engine):
        """Why the run failed, as one short line for the ledger, or ''."""
        try:
            return kinds.shareable(str(engine.failure(*self.outputs()) or ''))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return ''   # an unexpected shape of the output must not keep the end of the run from being recorded

    def close(self):
        for handle in self.handles:
            handle.close()


def _hook(q, task, local, section):
    config = q.job.get(section) or {}
    command = config.get('command')
    if not command or (section == 'finish' and config.get('dry_run_env') in os.environ):
        return
    local.mkdir(parents=True, exist_ok=True)
    q.run_hook(task, command, local, q.job.get('limits', {}).get('timeout_minutes', 720) * 60, check=True)


def _minutes(seconds):
    """A wait in minutes, as a whole number when it is one."""
    value = round(seconds / 60, 1)
    return int(value) if value == int(value) else value


def _finished(q, runner, child, rc, local, now):
    task = q.task(child.id)
    engine = engines.of(runner)
    output = child.output_text()
    fields = engine.collect(output)
    fields['pid'] = None
    fields['process_identity'] = None
    fields['exit_code'] = rc
    # The logs stay on this machine, so the ledger gets the reason too. It is part of `code`, which every version can show
    why = child.failure(engine) if rc and not child.stop_reason else ''
    fields['memo'] = child.stop_reason or msg('msg.memo.exit_code', code=f'{rc}: {why}' if why else rc)
    limits = q.job.get('limits', {})
    retries = limits.get('retries', 1)
    how = engine.classify(rc, output, now - child.began, limits.get('quick_fail_seconds', 180)) if rc else kinds.DONE
    if child.stop_reason:
        if i18n.key_of(child.stop_reason) == 'msg.memo.stop.timeout':
            count = task.get('retries_used', 0) + 1
            fields['retries_used'] = count
            state = 'paused' if count <= retries else 'failed'
        else:
            state = 'paused'
    elif rc == 0:
        try:
            q.done(child.id, runner['name'], **fields)
            return 0
        except osdeps.HookStopped:
            fields['memo'] = msg('msg.memo.stop.supervisor')   # `stop` on this machine interrupted the completion check
            state = 'paused'
        except (OSError, ValueError, subprocess.SubprocessError) as exc:      # OSError: the output folder cannot be written, for one
            fields['memo'] = getattr(exc, 'message', None) or kinds.shareable(str(exc))
            state = 'failed'
    elif how == kinds.INTERRUPTED:
        q.set(child.id, runner['name'], 'paused', **fields)
        return 0
    elif how == kinds.AUTH:
        state = 'paused'
        fields['memo'] = msg('msg.memo.auth')
        q.set(child.id, runner['name'], state, **fields)
        return float('inf')
    elif how == kinds.LIMIT:
        state = 'paused'
        fields['memo'] = msg('msg.memo.usage_limit', minutes=_minutes(1800))
        q.set(child.id, runner['name'], state, **fields)
        return now + 1800
    elif how == kinds.FATAL:
        q.set(child.id, runner['name'], 'failed', **fields)
        return 0
    elif how == kinds.QUICK:
        count = task.get('quick_failures', 0) + 1
        fields['quick_failures'] = count
        if count > limits.get('quick_fail_limit', 3):
            q.set(child.id, runner['name'], 'failed', **fields)
            return 0
        state = 'paused' if fields.get('session') or task.get('session') else 'pending'
        fields['memo'] = i18n.join([msg('msg.memo.quick_failure', minutes=_minutes(limits.get('quick_fail_wait_seconds', 1800))), fields['memo'] if why else ''])
        q.set(child.id, runner['name'], state, **fields)
        return now + limits.get('quick_fail_wait_seconds', 1800)
    else:
        state = 'failed'
    if state == 'failed' and task.get('retries_used', 0) < retries:
        fields['retries_used'] = task.get('retries_used', 0) + 1
        state = 'paused'
    q.set(child.id, runner['name'], state, **fields)
    return 0


def supervise(q, runner, dry_run=False, only=None, max_new=None, until=None,
              usage_reader=None, poll_seconds=1, reload_seconds=120, max_cycles=None, usage_every=600, near_usage_every=60,
              prober=None, probe_every=600, fresh_seconds=480):
    """Keep the supervisor running. Tests can replace usage_reader, prober and the wait times (with usage_reader, no short probe call is made)."""
    selfcheck(q, runner)
    if not dry_run:
        localstop.check(q.run_id)   # `stop` on this machine keeps workers from starting, whatever the ledger asks
    config = q.runner(runner)
    if config.get('host') != q.host:
        raise ValueError(t('cli.supervisor.other_host'))
    local = q.local_dir
    run_id = q.run_id
    if dry_run:
        # build the commands in the order this worker would take tasks, without writing to the ledger (no claim decision or completion check).
        rows = [t for t in q.view() if t['state'] in ('pending', 'paused') and (not only or re.search(only, t['id']))
                and q.allowed(t, runner) and (t['state'] != 'paused' or t.get('runner') == runner)]
        commands = []
        for task in q._sort(rows)[:max_new or None]:
            task = dict(task, runner=runner, attempt=task.get('attempt', 0) + 1)
            cmd = engines.command(q, config, task, local, local / task['id'] / attempt_dir(task) / 'prompt.md')
            given = engines.environment(q, config, task, local, local / task['id'] / attempt_dir(task) / 'prompt.md')
            shown = [f'{k}={shlex.quote(v)}' for k, v in given.items() if k.startswith(names.env('VALUE_'))]   # the task's values
            commands.append({'task': task['id'], 'command': cmd, 'display': ' '.join([*shown, shlex.join(cmd)])})
        return commands
    local.mkdir(parents=True, exist_ok=True)
    # two locks: one in the work folder and a per-run one in the state folder of this machine
    lock = _hold_lock(local / f'supervisor_{runner}.lock', 'AGENT_FLEET_LOCK_FD', t('cli.supervisor.running', runner=runner))
    try:
        run_lock_file = run_lock_path(q, runner)
        run_lock = _hold_lock(run_lock_file, 'AGENT_FLEET_RUN_LOCK_FD', t('cli.supervisor.running_run', runner=runner))
    except BaseException:
        lock.close()
        raise
    pidfile = local / f'supervisor_{runner}.pid'
    run_pidfile = run_lock_file.with_suffix('.pid')
    own_identity = identity(os.getpid())
    _write(pidfile, own_identity)
    _write(run_pidfile, own_identity)
    localstop.note_supervisor(run_id, runner, local, run_lock_file)
    # record of usage and hold (this machine only); other machines get it through heartbeats (hb/ in the ledger)
    usage_path = local / f'usage_{runner}.json'
    try:
        kept = json.loads(usage_path.read_text(encoding='utf-8'))
        kept = kept if isinstance(kept, dict) else {}
    except (OSError, ValueError):
        kept = {}
    children = []
    stopped = False
    preserve_children = False
    previous = {}
    hold_until = 0
    retry_task = None
    control = local / f'supervisor_{runner}.json'
    try:
        saved_control = json.loads(control.read_text())
        hold_until = saved_control.get('hold_until') or 0
        retry_task = saved_control.get('retry_task')
    except (ValueError, OSError):
        pass
    def on_signal(signum, frame):
        nonlocal stopped, preserve_children
        stopped = True
        preserve_children = True
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        previous[sig] = signal.signal(sig, on_signal)
    initial_stamp = observed_stamp = _stamp(q)
    changed_at = time.monotonic()
    bad_stamp = None
    reload_ready = False
    usage_at = shared_at = 0
    probe_at = 0
    read = None
    force_read = True   # at the start and when a task ends, read again without waiting for the shared value
    heartbeat_at = 0
    lost_at = 0
    sent_beat = None
    usage_data = None
    hold = ''
    near_cap_seen = False
    launched = cycles = 0
    selected = {retry_task} if retry_task else set()
    deadline = _deadline(until)
    account = slots.account_key(config)
    shared_usage = probe_module.shared_path(config, run_id)
    slot_wait = ''
    if usage_reader is None:
        prober = prober or probe_module.probe
        def usage_reader(item):
            # usage is read from runs of the last 5 hours, so records of tasks that ended before are not opened
            recent = dt.datetime.fromtimestamp(time.time() - 6 * 3600, dt.timezone.utc).isoformat()
            paths = [path for task in q.view() if task.get('runner') == runner and (not task['finished'] or task['finished'] > recent)
                     for path in (local / task['id']).glob('*/stdout.jsonl')]
            return engines.read_usage(item, local_paths=paths)
    q.abandon_claims(runner)   # undecided offers left by the previous supervisor
    q.event(runner, 'worker.started')

    def beat(snapshot, alive=True):
        running = {c.id: getattr(c, 'metrics', {}) for c in children}
        data = {'alive': alive, 'usage': snapshot, 'hold': snapshot.get('hold', ''), 'running': running}
        q.ledger.heartbeat(runner, data)
        return data

    try:
        # check the saved PID and start time and adopt the children that are running.
        for task in q.states():
            if task.get('runner') == runner and task['state'] == 'running':
                if task.get('host') != q.host:
                    continue
                record = None
                saved = local / task['id'] / attempt_dir(task) / 'process.json'
                try:
                    record = json.loads(saved.read_text())['identity']
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                if record and identity(record['pid']) == record:
                    children.append(Child.adopt(task, local, record))
                    slots.adopt(account, record, run_id, runner, task['id'])
                    selected.add(task['id'])
                    q.event(runner, 'worker.adopted', task=task['id'])
                else:
                    q.set(task['id'], runner, 'paused', memo=msg('msg.memo.previous_ended'))
        while True:
            now = time.time()
            # requests on worker settings (label, token name, concurrency, usage cap) apply from the next task taken.
            config = q.runner(runner)
            # move the progress notes left by runs into the ledger
            q.import_notes(runner, [c.id for c in children])
            if children and now - lost_at >= q.overlay_ttl:
                lost_at = now
                q.check_lost(runner, [c.id for c in children])
                # stop runs whose claim failed or moved to another generation. The task state belongs to the current owner, so nothing is appended for it.
                for child in [c for c in children if c.id in q.lost]:
                    if child.identity:
                        stop_child(engines.of(config), child)
                    child.process.wait()
                    child.close()
                    children.remove(child)
                    slots.release(account, child_identity=child.identity)
                    q.event(runner, msg('msg.event.moved_run_stopped'), task=child.id)
            cycles += 1
            if max_cycles is not None and cycles > max_cycles:
                stopped = True
            if localstop.stopped(run_id):
                # `stop` on this machine, seen here by a supervisor that `stop` could not find yet (it was just starting)
                # or before the signal arrived. `stop` itself ends the runs and gives the tasks back.
                stopped = preserve_children = True
            try:
                current = _stamp(q)
                if current != observed_stamp:
                    observed_stamp, changed_at = current, time.monotonic()
                if current != initial_stamp and current != bad_stamp and time.monotonic() - changed_at >= reload_seconds:
                    # The changed source is checked with this process's own interpreter before it is trusted with a restart
                    result = subprocess.run([sys.executable, str(shim.script_entry()), 'run', q.run_id, '--host', q.host, 'supervise', '--runner', runner, '--selfcheck'],
                                            capture_output=True, text=True, timeout=120)
                    if result.returncode:
                        bad_stamp = current
                        q.event(runner, msg('msg.event.selfcheck_stopped'), text=(result.stderr or result.stdout)[-1000:])
                    else:
                        reload_ready = True
            except (OSError, subprocess.SubprocessError) as exc:
                q.event(runner, msg('msg.event.selfcheck_waiting'), text=str(exc))
            # usage of the same account also comes from readings by supervisors of other runs on this machine (the newer one)
            if not force_read:
                shared = probe_module.read_shared(shared_usage)
                if shared and shared['read_at'] > max(usage_at, shared_at):
                    shared_at = shared['read_at']
                    if isinstance(shared.get('usage'), dict):
                        usage_data, usage_at = shared['usage'], shared_at
                    read = (shared_at, shared.get('error') or '')
                    heartbeat_at = 0   # it may be a reading from a reload request on the page, so report it without waiting for the next heartbeat
            # read more often near the cap (so that nothing starts over it when runs share an account)
            every = min(usage_every, near_usage_every) if near_cap_seen else usage_every
            if force_read or now - usage_at >= every:
                error = ''
                try:
                    usage_data = usage_reader(config)
                    usage_at = now
                except (OSError, ValueError) as exc:
                    usage_data, usage_at = None, now
                    error = str(exc)[:200]
                    q.event(runner, msg('msg.event.usage_unreadable'), text=str(exc))
                # when the value from records is not new, read with a short call (at the start or when old; spaced so calls do not follow each other)
                if prober and (force_read and probe_at == 0 or now - probe_at >= probe_every) and _age(usage_data, now) > fresh_seconds:
                    probe_at = now
                    fetched, reason = prober(config)
                    if fetched:
                        usage_data = engines.merge_readings(usage_data, fetched)
                    error = reason or error
                if isinstance(usage_data, dict):
                    probe_module.write_shared(shared_usage, run_id, usage_data, error, now)
                read = (now, error)
                force_read = False
            snapshot = _snapshot(config, usage_data, hold, now=now, previous=kept, read=read)
            kept = snapshot
            cap_active = engines.cap_active(config)
            at_cap = cap_active and _limited(snapshot)
            near_cap = cap_active and _limited(snapshot, config.get('usage_margin', 3))
            near_cap_seen = near_cap
            for child in list(children):
                elapsed = now - child.began
                reason = msg('msg.memo.stop.supervisor') if stopped and not preserve_children else (msg('msg.memo.stop.usage_cap') if at_cap else (msg('msg.memo.stop.timeout') if elapsed >= q.job.get('limits', {}).get('timeout_minutes', 720) * 60 else ''))
                if reason and child.process.poll() is None:
                    if child.identity and stop_child(engines.of(config), child):
                        child.stop_reason = reason
                rc = child.process.poll()
                # cost and tokens so far go into the heartbeat (not into events)
                child.metrics = {k: v for k, v in engines.of(config).collect(child.output_text()).items() if k in ('cost_usd', 'tokens')}
                if rc is not None:
                    child.close()
                    q.import_notes(runner, [child.id])
                    try:
                        hold_until = max(hold_until, _finished(q, config, child, rc, local, now))
                    except ValueError as exc:
                        # the task is claimed by another worker: append no state for it
                        q.event(runner, msg('msg.event.result_not_recorded'), text=getattr(exc, 'message', None) or str(exc)[:300])
                    after = next(t for t in q.view() if t['id'] == child.id)
                    retry_task = child.id if after['state'] in ('pending', 'paused') and after.get('runner') == runner else None
                    _write(control, {'hold_until': hold_until if hold_until != float('inf') else None, 'retry_task': retry_task})
                    children.remove(child)
                    slots.release(account, child_identity=child.identity)
                    force_read = True
            idle = bool(config.get('stopped') or config.get('released'))
            hold = msg('msg.hold.stopped') if idle else msg('msg.hold.near_cap') if near_cap else (msg('msg.hold.until_retry') if now < hold_until else '')
            snapshot['hold'] = hold or slot_wait
            _write(usage_path, snapshot)
            summary = (snapshot['hold'], sorted(c.id for c in children))
            if now - heartbeat_at >= q.heartbeat_seconds() or summary != sent_beat:
                beat(snapshot)
                heartbeat_at, sent_beat = now, summary
            if reload_ready:
                # the restarted supervisor adopts the children whose PID, start time and logs were saved.
                q.event(runner, 'worker.reloaded')
                os.environ['AGENT_FLEET_LOCK_FD'] = str(lock.fileno())
                os.environ['AGENT_FLEET_RUN_LOCK_FD'] = str(run_lock.fileno())
                sys.stdout.flush()
                sys.stderr.flush()
                os.execv(sys.executable, [sys.executable, *sys.argv])
            if stopped or (now >= deadline and not children) or (max_new and len(selected) >= max_new and not children and not any((t['state'] == 'paused' and t.get('runner') == runner or t['state'] == 'pending' and t['id'] == retry_task) and t['id'] in selected for t in q.view())):
                break
            states = q.view()
            if not children and not any(t['state'] in ('pending', 'paused', 'blocked', 'running') for t in states):
                break
            if idle and not children:
                # a stop or release was requested: watch the running runs to the end, then exit.
                break
            concurrency = config.get('concurrency') or q.job.get('parallel', {}).get('default', {}).get(config['engine'], engines.of(config).default_concurrency)
            # while usage is unknown, limit to one.
            stale_usage = usage_data is None
            if usage_data and usage_data.get('at'):
                try:
                    stale_usage = now - dt.datetime.fromisoformat(usage_data['at'].replace('Z', '+00:00')).timestamp() > 600
                except (ValueError, TypeError):
                    stale_usage = True
            if cap_active and stale_usage:
                concurrency = min(concurrency, 1)
            slot_wait = ''
            if not hold and not reload_ready and now < deadline and not stopped:
                while len(children) < concurrency:
                    # first reserve a slot of the account (counted across the runs of this machine)
                    ticket = slots.reserve(account, slots.limit_for(config), own_identity, run_id, runner)
                    if ticket is None:
                        slot_wait = msg('msg.hold.slots')
                        break
                    resumed = [t for t in q.view() if (t['state'] == 'paused' and t.get('runner') == runner or t['state'] == 'pending' and t['id'] == retry_task) and (not only or re.search(only, t['id']))
                               and (not hasattr(q, 'allowed') or q.allowed(t, runner))]
                    if resumed:
                        try:
                            task = q.start(resumed[0]['id'], runner)
                        except ValueError:
                            task = None
                    elif max_new and len(selected) >= max_new:
                        slots.release(account, ticket=ticket)
                        break
                    else:
                        try:
                            task = q.next(runner, only=only)
                        except BaseException:
                            slots.release(account, ticket=ticket)
                            raise
                    if not task:
                        slots.release(account, ticket=ticket)
                        break
                    selected.add(task['id'])
                    try:
                        if localstop.stopped(run_id):   # a stop arrived while this slot was being filled
                            raise osdeps.HookStopped('stopped')
                        q.check_hooks(task)
                        if task.get('attempt', 1) <= 1:
                            _hook(q, task, local, 'setup')
                        q.out_dir(task).mkdir(parents=True, exist_ok=True)
                        child = Child(q, config, task, local)
                        children.append(child)
                        slots.bind(account, ticket, child.identity, task['id'])
                        launched += 1
                        q.set(task['id'], runner, memo=msg('msg.memo.started'))
                    except osdeps.HookStopped:
                        # `stop` on this machine: the task stays claimed, and `stop` gives it back to the pool
                        slots.release(account, ticket=ticket)
                        stopped = True
                        break
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        slots.release(account, ticket=ticket)
                        q.set(task['id'], runner, 'failed', memo=msg('msg.memo.launch_failed', reason=getattr(exc, 'message', None) or str(exc)))
                        launched += 1
            if not children and only and not any(re.search(only, t['id']) and t['state'] in ('pending', 'paused', 'running', 'blocked') for t in q.view()):
                break
            time.sleep(poll_seconds)
    finally:
        for child in children:
            if preserve_children:
                child.close()
                continue
            if child.identity:
                stop_child(engines.of(config), child)
            child.process.wait()
            child.close()
            slots.release(account, child_identity=child.identity)
            with contextlib.suppress(ValueError):
                q.set(child.id, runner, 'paused', memo=msg('msg.memo.supervisor_ending'))
        q.abandon_claims(runner)
        final = _snapshot(config, usage_data, msg('msg.hold.supervisor_stopped'), alive=False, previous=kept)
        _write(usage_path, final)
        if not preserve_children or not children:
            beat(final, alive=False)
        q.event(runner, 'worker.stopped')
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        for path in (pidfile, run_pidfile):
            with contextlib.suppress(OSError, ValueError):
                if json.loads(path.read_text()) == own_identity:
                    path.unlink()
        run_lock.close()
        lock.close()
    return {'started': launched, 'hold': hold}
