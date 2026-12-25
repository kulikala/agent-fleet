import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import types

import pytest
import yaml

from helpers import SCRIPTS, make, status
from agent_fleet import engines, i18n, supervisor
from agent_fleet.queue import Queue
from agent_fleet.plugins.engines import codex, sidecar
from agent_fleet.supervisor import supervise, identity, stop_process, _snapshot, _limited, _finished, selfcheck


def make_queue(tmp_path, monkeypatch, command='printf done > "{out_dir}/result.txt"', **updates):
    job = {'name': 'supervisor-test', 'tasks': {'list': [{'id': 'task-1'}, {'id': 'task-2'}]},
           'parallel': {'max_total': 2}, 'assignment': {'claim_settle_seconds': 0},
           'runners': [{'name': 'worker', 'host': 'host1', 'engine': 'shell', 'concurrency': 2, 'usage_cap': 'none'}],
           'engine_command': command, 'done': {'files': ['result.txt']}, **updates}
    return make(tmp_path, monkeypatch, **job)


def notes(q):
    """The ledger events as rows of the page's history."""
    return status.event_rows(q.events())


def test_shell_supervisor_finishes_two_tasks(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch)
    result = supervise(q, 'worker', poll_seconds=.005, max_cycles=100)
    assert result['started'] == 2
    assert [t['state'] for t in q.states()] == ['done', 'done']
    assert all((q.output_dir / t['id'] / 'result.txt').read_text() == 'done' for t in q.states())
    beat = q.ledger.heartbeats()[('host1', 'worker')]
    assert beat['data']['alive'] is False
    assert beat['data']['usage']['five_hour']['cap'] == 100
    assert len(list((q.ledger.dir / 'hb').glob('*.json'))) <= 3


def test_dry_run_never_executes_hooks_or_tasks(tmp_path, monkeypatch):
    marker = tmp_path / 'must-not-exist'
    q = make_queue(tmp_path, monkeypatch, command=f'touch {marker}',
                   setup={'command': f'touch {marker}'}, done={'command': f'touch {marker}'}, finish={'command': f'touch {marker}'})
    before = sorted(str(p) for p in q.ledger.dir.rglob('*'))
    commands = supervise(q, 'worker', dry_run=True)
    assert [c['task'] for c in commands] == ['task-1', 'task-2']
    assert not marker.exists()
    assert before == sorted(str(p) for p in q.ledger.dir.rglob('*'))


def test_timeout_retries_once_then_fails(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='sleep 2',
                   limits={'timeout_minutes': .0002, 'retries': 1})
    supervise(q, 'worker', poll_seconds=.01, max_cycles=100)
    assert all(t['state'] == 'failed' for t in q.states())
    assert all(t['attempt'] == 2 for t in q.states())


def test_usage_cap_pauses_and_resumes_shell(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='sleep .03; printf done > "{out_dir}/result.txt"')
    q.job['runners'][0]['usage_cap'] = {'five_hour': 80, 'seven_day': 90}
    def reader(runner):
        return {'at': '2026-01-01T00:00:00Z', 'five_hour': {'pct': 80, 'resets': time.time()+100}, 'seven_day': {'pct': 0, 'resets': time.time()+1000}}
    supervise(q, 'worker', usage_reader=reader, poll_seconds=.001, max_cycles=2)
    assert all(t['state'] == 'pending' for t in q.states())
    assert q.ledger.heartbeats()[('host1', 'worker')]['data']['usage']['five_hour']['pct'] == 80


def test_pid_identity_does_not_kill_another_process():
    child = subprocess.Popen(['sleep', '3'], start_new_session=True)
    try:
        real = identity(child.pid)
        assert real
        wrong = dict(real, start='0')
        assert not stop_process(wrong, grace=.01)
        assert child.poll() is None
        assert stop_process(real, grace=.05)
        child.wait(timeout=1)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait()


def test_codex_quick_failure_holds_same_task(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch)
    task = q.next('worker')
    runner = dict(q.runner('worker'), engine='codex')
    child = types.SimpleNamespace(id=task['id'], began=100., stop_reason='', output_text=lambda: '{"thread_id":"session-123"}', failure=lambda engine: '')
    assert _finished(q, runner, child, 1, tmp_path, 110.) == 1910.
    state = next(t for t in q.states() if t['id'] == task['id'])
    assert state['state'] == 'paused'
    assert state['quick_failures'] == 1


def test_render_preserves_shell_and_json_braces():
    assert engines.fill('echo {"json":1}; echo ${HOME}; {task_id}', {'task_id': 'one'}) == 'echo {"json":1}; echo ${HOME}; one'


def test_usage_readers_parse_only_target_account(tmp_path):
    runs = tmp_path / 'runs'
    run = runs / 'run-1'
    run.mkdir(parents=True)
    (run / 'summary.json').write_text(json.dumps({'token': 'account-a'}))
    record = {'type': 'rate_limit_event', 'written_at': '2026-12-17T00:00:00Z', 'rate_limit_info': {'unifiedWindows': {
        'five_hour': {'utilization': .42, 'resetsAt': 9999999999}, 'seven_day': {'utilization': .71, 'resetsAt': 9999999999}}}}
    (run / 'attempt-1.jsonl').write_text('incomplete\n' + json.dumps(record) + '\n')
    assert sidecar.usage('other', runs=[runs]) is None
    assert sidecar.usage('account-a', runs=[runs])['five_hour']['pct'] == 42
    sessions = tmp_path / 'sessions/2026/12/17'
    sessions.mkdir(parents=True)
    record = {'timestamp': '2026-12-17T00:00:00Z', 'payload': {'rate_limits': {
        'primary': {'used_percent': 12, 'resets_at': 9999999999}, 'secondary': {'used_percent': 34, 'resets_at': 9999999999}}}}
    (sessions / 'rollout-test.jsonl').write_text(json.dumps(record) + '\n')
    assert codex.usage(tmp_path / 'sessions')['seven_day']['pct'] == 34


def test_usage_policies_and_margin():
    assert engines.caps('90') == (90, 95)
    assert engines.caps('95') == (95, 95)
    assert engines.caps({'five_hour': 85, 'seven_day': 91}) == (85, 91)
    snap = _snapshot({'usage_cap': '90'}, {'five_hour': {'pct': 88}, 'seven_day': {'pct': 40}}, '')
    assert not _limited(snap)
    assert _limited(snap, 3)
    import datetime as dt
    reset = dt.datetime(2026, 12, 21, 12).timestamp()
    assert engines.caps('weekly-spread', reset - 7*86400, reset)[1] == 20
    assert engines.caps('weekly-spread', reset - 86400, reset)[1] == 80


def test_command_builds_resume_without_starting_agent(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch)
    task = dict(q.states()[0], session='session-123', attempt=2)
    cmd = engines.command(q, {'engine': 'codex', 'model': 'configured-model'}, task, tmp_path)
    assert cmd[:4] == ['codex', 'exec', 'resume', 'session-123']
    cmd = engines.command(q, {'engine': 'claude', 'account': 'login'}, task, tmp_path)
    assert '--resume' in cmd
    monkeypatch.setenv('SIDECAR_AGENT_HOME', str(tmp_path))
    (tmp_path / 'usage.jsonl').write_text('{"session_id": "session-123"}\n')
    cmd = engines.command(q, {'engine': 'sidecar', 'account': 'token-a'}, task, tmp_path, tmp_path/'prompt.md')
    assert ['run', '--json', '--account'] == cmd[cmd.index('run'):cmd.index('run') + 3]
    assert cmd[cmd.index('--model') + 1] == 'sonnet'
    assert '--resume' in cmd


def test_usage_interrupts_then_resumes_without_hitting_next_task(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='sleep .04; printf done > "{out_dir}/result.txt"')
    q.job['runners'][0]['usage_cap'] = {'five_hour': 80, 'seven_day': 90}
    q.job['runners'][0]['concurrency'] = 1
    reads = []
    def reader(runner):
        reads.append(1)
        pct = 80 if len(reads) in (2, 3, 4) else 0
        return {'five_hour': {'pct': pct, 'resets': time.time()+100}, 'seven_day': {'pct': 0, 'resets': time.time()+1000}}
    supervise(q, 'worker', usage_reader=reader, usage_every=0, poll_seconds=.005, max_cycles=100)
    rows = q.states()
    assert all(t['state'] == 'done' for t in rows)
    assert rows[0]['attempt'] == 2
    assert rows[1]['attempt'] == 1
    starts = [e['task'] for e in q.events() if e['kind'] == 'claim.start']
    assert starts[:2] == ['task-1', 'task-1']


def test_finish_is_invoked_once(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, finish={'command': 'printf x >> "{local_dir}/finished.log"'})
    supervise(q, 'worker', poll_seconds=.005, max_cycles=100)
    assert (q.local_dir / 'finished.log').read_text() == 'xx'


def test_max_new_one_allows_retry_and_blocks_second_task(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='if test -f "{out_dir}/flag"; then printf done > "{out_dir}/result.txt"; else touch "{out_dir}/flag"; exit 1; fi')
    result = supervise(q, 'worker', max_new=1, poll_seconds=.005, max_cycles=100)
    rows = q.states()
    assert rows[0]['state'] == 'done'
    assert rows[0]['attempt'] == 2
    assert rows[1]['state'] == 'pending'
    assert result['started'] == 2


def test_zero_exit_missing_result_retries_once(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='true')
    supervise(q, 'worker', max_new=1, poll_seconds=.005, max_cycles=100)
    assert q.states()[0]['state'] == 'failed'
    assert q.states()[0]['attempt'] == 2


def test_reload_really_executes_and_adopts_running_child(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='printf x >> "{local_dir}/starts.log"; sleep 1.5; printf done > "{out_dir}/result.txt"')
    entry = SCRIPTS / 'agent-fleet'
    program = f'''
import sys
sys.path.insert(0, {str(SCRIPTS)!r})
from agent_fleet.queue import Queue
from agent_fleet import supervisor
q = Queue({q.run_id!r}, host='host1')
calls = []
def changed(q):
    calls.append(1)
    return ('old',) if len(calls) <= 2 else ('new',)
supervisor._stamp = changed
sys.argv = [{str(entry)!r}, 'run', {q.run_id!r}, '--host', 'host1', 'supervise', '--runner', 'worker', '--max-new', '1']
supervisor.supervise(q, 'worker', max_new=1, poll_seconds=.01, reload_seconds=0)
'''
    completed = subprocess.run([sys.executable, '-B', '-c', program], capture_output=True, text=True, timeout=15)
    assert completed.returncode == 0, completed.stderr
    assert q.states()[0]['state'] == 'done'
    assert q.states()[0]['attempt'] == 1
    assert q.states()[1]['state'] == 'pending'
    assert (q.local_dir / 'starts.log').read_text() == 'x'
    events = [r['what'] for r in notes(q)]
    assert 'worker.reloaded' in events
    assert 'worker.adopted' in events


def test_codex_without_session_pending_and_quick_limit_failed(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch)
    task = q.next('worker')
    runner = dict(q.runner('worker'), engine='codex')
    child = types.SimpleNamespace(id=task['id'], began=100., stop_reason='', output_text=lambda: '', failure=lambda engine: '')
    assert _finished(q, runner, child, 1, tmp_path, 110.) == 1910.
    task = q.states()[0]
    assert task['state'] == 'pending'
    assert task['runner'] == ''
    for _ in range(3):
        q.start(task['id'], 'worker')
        _finished(q, runner, child, 1, tmp_path, 110.)
    task = q.states()[0]
    assert task['state'] == 'failed'
    assert task['quick_failures'] == 4
    assert task.get('retries_used', 0) == 0


def test_spend_cap_code_two_waits(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch)
    task = q.next('worker')
    runner = dict(q.runner('worker'), engine='codex')
    child = types.SimpleNamespace(id=task['id'], began=100., stop_reason='', output_text=lambda: 'spend cap', failure=lambda engine: '')
    assert _finished(q, runner, child, 2, tmp_path, 110.) == 1910.
    assert q.states()[0]['state'] == 'paused'


def test_signal_stops_monitor_but_child_is_adopted(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, command='printf x >> "{local_dir}/starts.log"; sleep .4; printf done > "{out_dir}/result.txt"')
    program = f'''
import sys
sys.path.insert(0, {str(SCRIPTS)!r})
from agent_fleet.queue import Queue
from agent_fleet.supervisor import supervise
supervise(Queue({q.run_id!r}, host='host1'), 'worker', max_new=1, poll_seconds=.005)
'''
    monitor = subprocess.Popen([sys.executable, '-B', '-c', program], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    record = None
    try:
        until = time.monotonic() + 3
        while time.monotonic() < until:
            saved = q.local_dir / 'task-1' / '1' / 'process.json'
            try:
                record = json.loads(saved.read_text())['identity']
            except (OSError, ValueError, KeyError):
                record = None
            if record:
                break
            time.sleep(.005)
        assert record
        monitor.send_signal(signal.SIGTERM)
        stdout, stderr = monitor.communicate(timeout=3)
        assert monitor.returncode == 0, stderr
        assert identity(record['pid']) == record
        assert q.states()[0]['state'] == 'running'
        supervise(q, 'worker', max_new=1, poll_seconds=.005, max_cycles=200)
        assert q.states()[0]['state'] == 'done'
        assert q.states()[0]['attempt'] == 1
        assert q.states()[1]['state'] == 'pending'
        assert (q.local_dir / 'starts.log').read_text() == 'x'
    finally:
        if monitor.poll() is None:
            monitor.terminate()
            monitor.wait(timeout=3)
        if record and identity(record['pid']) == record:
            stop_process(record, grace=.05)


@pytest.mark.parametrize('exit_code,state,hold', [(3, 'paused', 1910.), (4, 'paused', float('inf')), (5, 'paused', 0), (2, 'failed', 0)])
def test_sidecar_exit_status_without_log_regex(tmp_path, monkeypatch, exit_code, state, hold):
    q = make_queue(tmp_path, monkeypatch)
    task = q.next('worker')
    runner = dict(q.runner('worker'), engine='sidecar', account='token-a')
    child = types.SimpleNamespace(id=task['id'], began=100., stop_reason='', output_text=lambda: '', failure=lambda engine: '')
    assert _finished(q, runner, child, exit_code, tmp_path, 110.) == hold
    assert q.states()[0]['state'] == state


SIDECAR = """#!{python}
# Stands in for sidecar-agent: a run is recorded only when it ends, and only a recorded session can be continued
import json, os, pathlib, signal, sys, time
home, args = pathlib.Path(os.environ['SIDECAR_AGENT_HOME']), sys.argv[1:]
log, pid = home / 'usage.jsonl', home / 'child.pid'
known = log.read_text() if log.exists() else ''
if args[0] == 'stop':
    if {deaf}:
        sys.exit(0)
    os.kill(int(pid.read_text()), signal.SIGTERM)
    sys.exit(0)
old = args[args.index('--resume') + 1] if '--resume' in args else ''
if old and old not in known:
    sys.exit(print('No run with session ID is in the usage records.', file=sys.stderr) or 2)
with open(home / 'calls', 'a') as calls:
    calls.write('resume ' if old else 'new ')
first = len((home / 'calls').read_text().split()) == 1
sid = old or f's-{{os.getpid()}}'
child = os.fork()
if not child:
    time.sleep(30 if first else 0)
    os._exit(0)
pid.write_text(str(child))
print(f'Session ID: {{sid}}.', file=sys.stderr, flush=True)
_, status = os.waitpid(child, 0)
with open(log, 'a') as records:
    records.write(json.dumps({{'session_id': sid}}) + chr(10))
sys.exit(5 if status else 0)
"""


@pytest.mark.parametrize('deaf,calls', [(False, ['new', 'resume']), (True, ['new', 'new'])])
def test_a_sidecar_run_stopped_at_the_cap_goes_on_afterwards(tmp_path, monkeypatch, deaf, calls):
    """The run is ended through sidecar-agent, which keeps the session. When its processes had to be stopped, the session
    is lost and the task starts over; it does not fail."""
    home = tmp_path / 'sidecar'
    home.mkdir()
    tool = tmp_path / '.fleet-bin' / 'sidecar-agent'
    tool.write_text(SIDECAR.format(python=sys.executable, deaf=deaf))
    monkeypatch.setenv('SIDECAR_AGENT_HOME', str(home))
    monkeypatch.setattr(supervisor, 'STOP_SECONDS', .3 if deaf else 15)
    q = make_queue(tmp_path, monkeypatch, tasks={'list': [{'id': 'task-1'}]}, done={}, limits={'retries': 0},
                   runners=[{'name': 'worker', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-a', 'usage_cap': {'five_hour': 80}}])
    capped = []

    def reader(runner):
        if not capped and (home / 'child.pid').exists() and any('Session ID' in p.read_text() for p in q.local_dir.glob('*/*/stderr.log')):
            capped.append(1)
            return {'five_hour': {'pct': 90, 'resets': time.time() + 100}, 'seven_day': {'pct': 0, 'resets': time.time() + 100}}
        return {'five_hour': {'pct': 1, 'resets': time.time() + 100}, 'seven_day': {'pct': 0, 'resets': time.time() + 100}}
    supervise(q, 'worker', usage_reader=reader, usage_every=0, poll_seconds=.05, max_cycles=600)
    assert (home / 'calls').read_text().split() == calls
    assert [(t['state'], t['attempt']) for t in q.states()] == [('done', 2)]


def test_the_ledger_says_why_a_task_failed_without_secrets_or_local_folders(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, tasks={'list': [{'id': 'task-1'}]}, limits={'retries': 0},
                   command='echo first >&2; echo "cannot read /srv/private/data.txt with token=abc123" >&2; exit 1')
    supervise(q, 'worker', poll_seconds=.005, max_cycles=200)
    memo = q.states()[0]['memo']
    assert i18n.render(memo) == 'Exit code 1: cannot read .../data.txt with token=***'
    assert any(i18n.render(row['text']) == i18n.render(memo) for row in notes(q))


def test_claude_login_usage_reads_own_stdout_only(tmp_path, monkeypatch):
    own = tmp_path / 'own.jsonl'
    other = tmp_path / 'other.jsonl'
    def record(pct):
        return {'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {
            'five_hour': {'utilization': pct, 'resetsAt': 9999999999}, 'seven_day': {'utilization': .1, 'resetsAt': 9999999999}}}}
    own.write_text(json.dumps(record(.42))+'\n')
    other.write_text(json.dumps(record(.99))+'\n')
    result = engines.read_usage({'engine': 'claude', 'account': 'login'}, local_paths=[own])
    assert result['five_hour']['pct'] == 42


def test_session_ignores_json_lines_that_are_not_objects():
    # when a child calls the queue, lines of its pretty-printed JSON ("id": ..., "summarize-order", and so on) get mixed into the output
    output = '{\n  "id": "task-1",\n  "after": [\n    "task-0"\n  ]\n}\n"task-0"\n42\n{"session_id": "s-1", "total_cost_usd": 1.5}\n'
    assert engines.of({'engine': 'claude'}).collect(output) == {'session': 's-1', 'cost_usd': 1.5}


def test_changed_sidecar_token_is_used_for_next_task(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, runners=[{'name': 'worker', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-a', 'concurrency': 1, 'usage_cap': 'none'}])
    q.set_runner('worker', account='token-b')
    commands = supervise(q, 'worker', dry_run=True, max_new=1)
    cmd = commands[0]['command']
    assert cmd[cmd.index('--account') + 1] == 'token-b'


def test_usage_keeps_every_window_and_last_fable_reading(tmp_path):
    runs = tmp_path / 'runs'
    run = runs / 'run-1'
    run.mkdir(parents=True)
    (run / 'summary.json').write_text(json.dumps({'token': 'account-a'}))
    fable = {'type': 'rate_limit_event', 'written_at': '2026-12-17T00:00:00Z', 'rate_limit_info': {'isUsingOverage': False, 'unifiedWindows': {
        'five_hour': {'utilization': .2, 'resetsAt': 9999999999, 'status': 'allowed'},
        'seven_day': {'utilization': .3, 'resetsAt': 9999999999, 'status': 'allowed'},
        'seven_day_overage_included': {'utilization': .55, 'resetsAt': 9999999999, 'status': 'allowed'}}}}
    other = {'type': 'rate_limit_event', 'written_at': '2026-12-17T01:00:00Z', 'rate_limit_info': {'isUsingOverage': True, 'unifiedWindows': {
        'five_hour': {'utilization': .4, 'resetsAt': 9999999999, 'status': 'allowed_warning'},
        'seven_day': {'utilization': .35, 'resetsAt': 9999999999, 'status': 'allowed'}}}}
    (run / 'attempt-1.jsonl').write_text(json.dumps(fable) + '\n' + json.dumps(other) + '\n')
    result = sidecar.usage('account-a', runs=[runs])
    windows = result['windows']
    assert set(windows) == {'five_hour', 'seven_day', 'seven_day_overage_included'}
    assert (windows['five_hour']['used_percent'], windows['five_hour']['status']) == (40, 'allowed_warning')
    assert windows['seven_day_overage_included']['used_percent'] == 55
    assert windows['seven_day_overage_included']['observed_at'].startswith('2026-12-17T00:00')
    assert windows['five_hour']['observed_at'].startswith('2026-12-17T01:00')
    assert result['using_extra_usage'] is True
    assert result['five_hour']['pct'] == 40 and result['seven_day']['pct'] == 35


def test_usage_ledger_of_sidecar_supplies_old_fable_window(tmp_path):
    ledger = tmp_path / 'usage.jsonl'
    rows = [{'token': 'account-a', 'time': '2026-12-10T00:00:00+00:00', 'limits': {'observed_at': '2026-12-10T00:00:05+00:00', 'using_extra_usage': False,
             'windows': {'seven_day_overage_included': {'used_percent': 61.0, 'resets_at': '2099-01-01T00:00:00+00:00', 'status': 'allowed'}}}},
            {'token': 'account-b', 'time': '2026-12-11T00:00:00+00:00', 'limits': {'observed_at': '2026-12-11T00:00:00+00:00',
             'windows': {'seven_day_overage_included': {'used_percent': 99.0, 'resets_at': '2099-01-01T00:00:00+00:00', 'status': 'allowed'}}}}]
    ledger.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    result = sidecar.usage('account-a', runs=[tmp_path / 'none'], ledger=ledger)
    assert result['windows']['seven_day_overage_included']['used_percent'] == 61


def test_snapshot_keeps_previous_windows_and_caps_only_two():
    previous = {'windows': {'seven_day_overage_included': {'used_percent': 70, 'resets_at': '2099-01-01T00:00:00+00:00', 'status': 'allowed', 'observed_at': '2026-12-16T00:00:00+00:00'}}}
    usage = {'at': '2026-12-17T00:00:00+00:00', 'using_extra_usage': False, 'five_hour': {'pct': 10, 'resets': 0}, 'seven_day': {'pct': 20, 'resets': 0},
             'windows': {'five_hour': {'used_percent': 10, 'resets_at': None, 'status': 'allowed', 'observed_at': '2026-12-17T00:00:00+00:00'}}}
    snap = _snapshot({'usage_cap': '90'}, usage, '', previous=previous)
    assert snap['windows']['seven_day_overage_included']['used_percent'] == 70
    assert 'cap' not in snap['windows']['seven_day_overage_included']
    assert snap['windows']['five_hour']['cap'] == 90
    assert snap['five_hour']['pct'] == 10 and snap['using_extra_usage'] is False
    expired = {'windows': {'x': {'used_percent': 50, 'resets_at': '2000-01-01T00:00:00+00:00', 'observed_at': '2000-01-01T00:00:00+00:00'}}}
    assert _snapshot({'usage_cap': 'none'}, None, '', previous=expired)['windows']['x']['used_percent'] == 0


def test_usage_record_line_is_not_taken_for_a_limit_error(tmp_path, monkeypatch):
    # Claude Code prints a rate_limit_event line in every run; the name of that line alone must not mean "stopped at the usage limit"
    line = '{"type":"rate_limit_event","rate_limit_info":{"rateLimitType":"five_hour","utilization":0.1}}'
    q = make_queue(tmp_path, monkeypatch, command="echo '" + line + "'; exit 7", limits={'retries': 0})
    supervise(q, 'worker', poll_seconds=.005, max_cycles=100)
    assert {t['state'] for t in q.states()} == {'failed'}
    assert not any(i18n.key_of(t.get('memo')) == 'msg.memo.usage_limit' for t in q.states())


def test_agents_may_write_only_to_the_task_output_and_local_place(tmp_path, monkeypatch):
    """No real agent is started; only the launch arguments are checked."""
    q = make_queue(tmp_path, monkeypatch, permissions={'allow': ['Bash(python3 *)'], 'write': ['shared:projects/extra/{task_id}']}, input={'dir': 'shared:projects/in'})
    task = dict(q.states()[0], attempt=1)
    local = q.local_dir
    out = str(q.out_dir(task))
    work = str(q.work_dir(task))                                            # the engine runs in a folder of this machine only
    assert Path(work).is_relative_to(tmp_path / 'local') and not Path(work).is_relative_to(tmp_path / 'shared')
    extra = str(tmp_path / 'shared/projects/extra/task-1')
    in_dir = str(tmp_path / 'shared/projects/in')
    # claude (login): refuse without asking. Edits only in the output, work and added folders; shell only the record command and added rules
    cmd = engines.command(q, {'engine': 'claude', 'account': 'login'}, task, local)
    assert cmd[cmd.index('--permission-mode') + 1] == 'dontAsk'
    dirs = cmd[cmd.index('--add-dir') + 1:cmd.index('--allowedTools')]
    assert dirs == [out, str(local), extra]
    rules = cmd[cmd.index('--allowedTools') + 1:]
    assert f'Edit(/{out}/**)' in rules and f'Write(/{str(local)}/**)' in rules and f'Edit(/{extra}/**)' in rules
    assert 'Bash(python3 *)' in rules and 'Bash' not in rules and 'Edit' not in rules
    assert not any(r.startswith(('Edit(', 'Write(')) and in_dir in r for r in rules)
    assert any(r.startswith('Bash(') and 'agent-fleet run ' in r for r in rules)
    # the same rules on resume (--resume comes before the rules)
    resumed = engines.command(q, {'engine': 'claude', 'account': 'login'}, dict(task, session='s-1', attempt=2), local)
    assert resumed.index('--resume') < resumed.index('--allowedTools')
    # codex: workspace-write with the working folder where the task writes; the input folder is not writable
    cmd = engines.command(q, {'engine': 'codex'}, task, local)
    assert cmd[cmd.index('-C') + 1] == work and cmd[cmd.index('--sandbox') + 1] == 'workspace-write'
    assert [cmd[i + 1] for i, x in enumerate(cmd) if x == '--add-dir'] == [out, str(local), extra]
    assert engines.workdir(q, {'engine': 'codex'}, task, local) == work
    resumed = engines.command(q, {'engine': 'codex'}, dict(task, session='s-2', attempt=2), local)
    assert resumed[:4] == ['codex', 'exec', 'resume', 's-2'] and 'sandbox_mode="workspace-write"' in resumed
    roots = next(x for x in resumed if x.startswith('sandbox_workspace_write.writable_roots='))
    assert json.loads(roots.split('=', 1)[1]) == [out, str(local), extra]
    # sidecar-agent: the working folder is the output folder, and only edits are accepted automatically
    cmd = engines.command(q, {'engine': 'sidecar', 'account': 'token-a'}, task, local, local / 'prompt.md')
    assert cmd[cmd.index('--cwd') + 1] == work and cmd[cmd.index('--permission-mode') + 1] == 'acceptEdits'
    assert [cmd[i + 1] for i, x in enumerate(cmd) if x == '--add-dir'] == [out, str(local), extra, in_dir]
    # a job that reads the output of earlier tasks (after or stages) also gets the output folder
    cmd = engines.command(q, {'engine': 'sidecar', 'account': 'token-a'}, dict(task, after=['task-0']), local, local / 'prompt.md')
    assert [cmd[i + 1] for i, x in enumerate(cmd) if x == '--add-dir'] == [out, str(local), extra, in_dir, str(q.output_dir)]
    assert engines.workdir(q, {'engine': 'sidecar', 'account': 'token-a'}, task, local) == work
    assert engines.workdir(q, {'engine': 'claude', 'account': 'login'}, task, local) == work
    assert engines.workdir(q, {'engine': 'shell'}, task, local) == out          # a shell command keeps its relative paths


def test_permissions_in_job_are_checked(tmp_path, monkeypatch):
    from agent_fleet import job as job_module
    with pytest.raises(job_module.ValidationError):
        make_queue(tmp_path, monkeypatch, permissions={'write': ['/etc']})


def test_second_attempt_prompt_gives_the_reason_and_the_done_file(tmp_path, monkeypatch):
    # when the first run ends without the output file, the second prompt has the reason it stopped and the place of the file that counts as done
    q = make_queue(tmp_path, monkeypatch, command='true', tasks={'list': [{'id': 'task-1'}]}, limits={'retries': 1})
    q.template = 'translate {task_id}'
    seen = []
    real = engines.command

    def record(q_, runner, task, local_dir, *a, **k):
        if task.get('attempt', 1) > 1:
            seen.append(engines.resume_note(q_, task, engines.values_for(q_, task, local_dir)))
        return real(q_, runner, task, local_dir, *a, **k)
    monkeypatch.setattr(engines, 'command', record)
    supervise(q, 'worker', poll_seconds=.005, max_cycles=200)
    assert q.states()[0]['state'] == 'failed'
    assert seen, 'the second run did not happen'
    note = seen[0]
    assert 'The completion conditions are not met' in note
    assert str(q.out_dir(q.states()[0]) / 'result.txt') in note


def test_dry_run_shows_the_prompt_file_of_the_attempt(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, runners=[{'name': 'worker', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-a'}])
    dry, = supervise(q, 'worker', dry_run=True, max_new=1)
    supervise(q, 'worker', poll_seconds=.005, max_cycles=1, max_new=1)
    written = sorted(q.local_dir.glob(f"{dry['task']}/*/prompt.md"))
    assert dry['command'][-1] == str(written[0])


def test_resume_note_with_command_mentions_the_check(tmp_path, monkeypatch):
    q = make_queue(tmp_path, monkeypatch, done={'files': ['result.md'], 'command': 'grep -q x result.md'})
    task = dict(q.states()[0], attempt=2, memo='why it was paused')
    note = engines.resume_note(q, task, engines.values_for(q, task, tmp_path))
    assert 'why it was paused' in note and 'result.md' in note and 'passes the check' in note
    # it also says not to repeat finished steps, and how to end when something cannot be fixed
    assert 'Do not redo' in note and 'say so in the output report and finish' in note
    cmd = engines.command(q, {'engine': 'claude', 'account': 'login'}, task, tmp_path)
    assert cmd[cmd.index('-p') + 1].startswith(note)


def test_rerun_branch_task_runs_into_its_own_folder_and_reaches_the_public_status(tmp_path, monkeypatch):
    from agent_fleet import dispatcher, ops
    q = make_queue(tmp_path, monkeypatch, command='echo run-$$ > "{out_dir}/result.txt"', tasks={'list': [{'id': 'task-1'}]})
    supervise(q, 'worker', poll_seconds=.005, max_cycles=100)
    first = (q.output_dir / 'task-1' / 'result.txt').read_text()
    rerun = {'id': 'op-rerun-0001', 'data': {'id': 'op-rerun-0001', 'run': '', 'kind': 'task.rerun', 'target': 'task-1', 'state': 'requested',
                                                           'by': 'user', 'at': '2026-12-18T00:00:00Z', 'args': {'id': 'task-1-2', 'pin_runner': 'worker'}}}
    assert ops.Store(q).sync([rerun])['outcomes'][0]['state'] == 'applied'
    supervise(q, 'worker', poll_seconds=.005, max_cycles=100)
    assert {t['id']: t['state'] for t in q.states()} == {'task-1': 'done', 'task-1-2': 'done'}
    assert (q.output_dir / 'task-1' / 'result.txt').read_text() == first            # the original output is unchanged
    assert (q.output_dir / 'task-1-2' / 'result.txt').read_text() != first         # a new result in the folder of the new ID
    _, data = dispatcher.snapshot_data(q.run_id, q)
    tasks = status.public_status(data)['tasks']
    assert [t['id'] for t in tasks] == ['task-1', 'task-1-2'] and tasks[1]['origin'] == 'task-1'
    assert tasks[1]['files'] == [{'path': 'result.txt', 'size': (q.output_dir / 'task-1-2' / 'result.txt').stat().st_size}]
    assert data['totals']['all'] == 2
