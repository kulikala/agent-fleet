"""agent-fleet: starting runs, the periodic step of each machine, notices and the material of the page. No agent is started
(the shell engine)."""
import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from helpers import TEMPLATE as TEMPLATE_FILE, setup_env, use_pc, write_config, write_def
from agent_fleet import config, dispatcher, events, i18n, ledger, live, localstop, ops, page, places
from agent_fleet.queue import Queue
from agent_fleet.supervisor import supervise

TEMPLATE = TEMPLATE_FILE.read_text(encoding='utf-8')   # a minimal page with the status-data and page-config elements
JOB = {'name': 'dispatcher-test', 'title': 'Test run',
       'tasks': {'list': [{'id': 'task-1'}, {'id': 'task-2'}, {'id': 'task-3'}]},
       'parallel': {'max_total': 4}, 'assignment': {'claim_settle_seconds': 0},
       'output': {'dir': 'shared:projects/dispatcher-out'},
       'runners': [{'name': 'w-a', 'host': 'pc-a', 'engine': 'shell', 'concurrency': 2},
                   {'name': 'w-b', 'host': 'pc-b', 'engine': 'shell', 'concurrency': 1}],
       'engine_command': 'printf done > "{out_dir}/result.txt"', 'done': {'files': ['result.txt']}}


@pytest.fixture
def run(tmp_path, monkeypatch):
    """The folder of a job definition (projects/run in the shared root). Milestones go to the event ledger."""
    shared = setup_env(tmp_path, monkeypatch, 'pc-a')
    root = write_def(shared, 'projects/run', **JOB)
    monkeypatch.delenv('AGENT_FLEET_EVENTS')
    monkeypatch.setenv('AGENT_FLEET_SPAWN', 'direct')
    use(monkeypatch, tmp_path, 'pc-a')
    return root


def use(monkeypatch, tmp_path, host):
    """Become another machine. Each has its own name, settings, state and work folder; the ledger and the output are shared."""
    use_pc(tmp_path, monkeypatch, host)


def log(tmp_path):
    """The milestones in the event ledger, one JSON text each."""
    return [json.dumps(event, ensure_ascii=False) for event in events.read()]


def begin(root):
    return dispatcher.start(root)['run_id']


def add(run_id, kind, target='', **fields):
    q = Queue(run_id, host=dispatcher.host_name())
    doc = {'id': ops.new_id(), 'kind': kind, 'target': target, **fields}
    return ops.Store(q).sync([{'id': doc['id'], 'data': doc}])['outcomes'][0]


def wait_for(check, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(.2)
    return False


def test_host_name_is_a_label_kept_on_this_pc(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv('AGENT_FLEET_HOST', raising=False)
    with pytest.raises(ValueError, match='config set host'):
        dispatcher.host_name()
    assert dispatcher.main(['config', 'set', 'host', 'accounts-pc']) == 0
    assert dispatcher.host_name() == 'accounts-pc'
    assert dispatcher.main(['config', 'set', 'host', 'a/b']) == 1 and dispatcher.main(['config', 'set', 'host', '\u7d4c\u7406']) == 1
    assert dispatcher.host_name() == 'accounts-pc'


def test_ledger_place_comes_from_the_settings_of_this_pc(tmp_path, monkeypatch, capsys):
    shared = setup_env(tmp_path, monkeypatch)
    write_config(config.config_path(), roots={'shared': str(shared)})
    with pytest.raises(ValueError, match='config set ledger'):
        places.ledger_root()
    assert dispatcher.main(['config', 'set', 'ledger', '/mnt/c/x']) == 1       # a path that differs per machine
    assert dispatcher.main(['config', 'set', 'ledger', 'shared:projects/ledger']) == 0
    assert 'trust' in capsys.readouterr().out                                    # joining a ledger states its premise
    assert places.ledger_root() == shared / 'projects/ledger'
    monkeypatch.setenv('AGENT_FLEET_LEDGER', str(tmp_path / 'elsewhere'))        # the environment wins
    assert places.ledger_root() == tmp_path / 'elsewhere'


def test_tend_starts_workers_only_after_fleet_start_and_finishes(run, tmp_path):
    run_id = begin(run)
    assert dispatcher.tend()[0]['workers'] == {'w-a': 'idle'}       # nothing is taken before the Fleet is started
    add(run_id, 'fleet.start')
    first = dispatcher.tend()[0]
    assert first['workers'] == {'w-a': 'launched:direct'} and len(first['confirmed']) == 1
    q = Queue(run_id, host='pc-a')
    assert wait_for(lambda: all(t['state'] == 'done' for t in q.states()))
    assert wait_for(lambda: not dispatcher.worker_alive(q, 'w-a'))
    result = dispatcher.tend()[0]
    assert result['workers'] == {'w-a': 'idle'}                     # no restart when there is no task to take
    lines = log(tmp_path)
    assert any('"kind": "work_completed"' in line and f'"run_id": "{run_id}"' in line for line in lines)
    dispatcher.tend()
    assert len(log(tmp_path)) == len(lines)                         # a milestone is announced only once
    assert (tmp_path / 'shared/projects/dispatcher-out/task-1/result.txt').read_text() == 'done'


def test_stopped_worker_takes_nothing_and_drains(run, tmp_path, monkeypatch):
    run_id = begin(run)
    add(run_id, 'fleet.start')
    add(run_id, 'worker.stop', 'w-a')
    assert dispatcher.tend()[0]['workers'] == {'w-a': 'idle'}
    q = Queue(run_id, host='pc-a')
    assert supervise(q, 'w-a', poll_seconds=.005, max_cycles=50) == {'started': 0, 'hold': {'t': 'msg.hold.stopped', 'a': {}}}
    assert {t['state'] for t in q.states()} == {'pending'}
    # the worker of another machine is not stopped, so it takes tasks from the pool
    use(monkeypatch, tmp_path, 'pc-b')
    assert dispatcher.tend()[0]['workers'] == {'w-b': 'launched:direct'}   # no joining step: it works from the ledger
    assert wait_for(lambda: all(t['state'] == 'done' and t['runner'] == 'w-b' for t in Queue(run_id, host='pc-b').states()))


def test_failed_task_is_announced_by_its_own_pc_only(run, tmp_path, monkeypatch):
    run_id = begin(run)
    q = Queue(run_id, host='pc-a')
    q.next('w-a')
    q.set('task-1', 'w-a', 'failed', memo='\u69d8\u5f0f\u304c\u9055\u3063\u305f')
    use(monkeypatch, tmp_path, 'pc-b')
    dispatcher.tend()
    assert not any('work_stopped' in line for line in log(tmp_path))
    use(monkeypatch, tmp_path, 'pc-a')
    dispatcher.tend()
    stopped = [line for line in log(tmp_path) if 'work_stopped' in line]
    assert len(stopped) == 1 and 'task-1' in stopped[0] and '\u69d8\u5f0f\u304c\u9055\u3063\u305f' in stopped[0]


def test_tasks_failed_together_are_announced_once(run, tmp_path, monkeypatch):
    use(monkeypatch, tmp_path, 'pc-a')
    q = Queue(begin(run), host='pc-a')
    failed = [{'id': f'x{i}', 'state': 'failed', 'host': q.host, 'memo': {'t': 'msg.memo.exit_code', 'a': {'code': 2}}} for i in range(600)]
    data = {'runners': [], 'conflicts': [], 'totals': {'all': 601, 'done': 0, 'pending': 1, 'failed': 600, 'skipped': 0}, 'tasks': failed}
    [event] = dispatcher.notify(q, data)
    assert event['emitted'] and dispatcher.notify(q, data) == []
    last = [line for line in log(tmp_path) if 'work_stopped' in line][-1]
    assert 'x0 and 599 more' in last and i18n.t('msg.memo.exit_code', code=2) in last


def test_dry_run_tend_neither_launches_nor_emits(run, tmp_path):
    run_id = begin(run)
    add(run_id, 'fleet.start')
    before = tree(tmp_path / 'shared', tmp_path / 'local')
    result = dispatcher.tend(dry_run=True)[0]
    assert result['workers'] == {'w-a': 'idle'}
    assert log(tmp_path) == []
    assert not dispatcher._notes_path(Queue(run_id, host='pc-a')).exists()
    assert tree(tmp_path / 'shared', tmp_path / 'local') == before


def tree(*roots):
    return {str(p): (p.read_bytes() if p.is_file() else None) for root in roots if root.exists() for p in sorted(root.rglob('*'))}






def test_snapshot_merges_hosts_and_marks_settled_ops(run, tmp_path, monkeypatch):
    run_id = begin(run)
    add(run_id, 'fleet.start')
    stop = add(run_id, 'worker.stop', 'w-b')
    add(run_id, 'comment', 'task-2', text='I want to check this job first')
    add(run_id, 'alert.resolve', args={'key': 'stopped'})
    template = tmp_path / 'page.html'
    template.write_text(TEMPLATE)
    result = dispatcher.snapshot(run_id, template=template, out=tmp_path / 'page')
    data = json.loads((tmp_path / 'page/status.json').read_text())
    assert result['fleet'] == 'running' and result['ops_open'] == 3
    by_name = {r['name']: r for r in data['runners']}
    assert by_name['w-a']['stopped'] is False and by_name['w-b']['stopped'] is True
    assert 'ops' not in data and stop['id'] not in data['applied'] and len(data['applied']) == 1   # only alert.resolve is done
    assert data['resolved_alerts'] == ['stopped'] and all(t['stale'] is False for t in data['tasks'])
    page = (tmp_path / 'page/index.html').read_text()
    assert page.startswith('<!doctype html>') and 'id="status-data">' in page and '</script>' in page
    # once pc-b confirms, it is applied in the next material
    use(monkeypatch, tmp_path, 'pc-b')
    dispatcher.tend()
    use(monkeypatch, tmp_path, 'pc-a')
    dispatcher.snapshot(run_id, out=tmp_path / 'page')
    data = json.loads((tmp_path / 'page/status.json').read_text())
    assert stop['id'] in data['applied']
    assert sorted(data['hosts']) == ['pc-a', 'pc-b']


def test_closed_run_is_compacted_and_left_out_of_the_page(run, tmp_path):
    run_id = begin(run)
    add(run_id, 'task.priority', 'task-1', args={'priority': 3})
    add(run_id, 'fleet.close')
    result = dispatcher.tend()[0]
    assert result['state'] == 'closed' and result['compacted']['bundled'] == 2
    assert dispatcher.open_runs() == []
    q = Queue(run_id, host='pc-a')
    assert q.overlay()['closed'] and q.task('task-1')['priority'] == 3   # same state after bundling


def cli(capsys, *args, code=0):
    capsys.readouterr()
    assert dispatcher.main([str(a) for a in args]) == code
    return json.loads(capsys.readouterr().out) if not code else None


def test_op_takes_several_targets_and_applies_here_at_once(run, capsys):
    run_id = begin(run)
    page.register_page('page-1', owner='u_owner', add=[run_id])
    out = cli(capsys, 'op', run_id, 'task.priority', 'task-1', 'task-3', 'priority=2', '--by', 'user')
    assert [(o['target'], o['state']) for o in out['ops']] == [('task-1', 'applied'), ('task-3', 'applied')]
    assert out['page'] == [{'slug': 'page-1', 'updater': 'needs to be started', 'updater_running': False}] and live.poked('page-1')
    out = cli(capsys, 'op', run_id, 'worker.add', 'w-c', 'host=pc-a', 'engine=shell', 'usage_cap={"five_hour": 80}')
    assert out['ops'][0]['state'] == 'applied' and out['tend'][0]['workers'] == {'w-a': 'idle', 'w-c': 'idle'}
    out = cli(capsys, 'op', run_id, 'worker.stop', 'w-b', 'missing')
    assert [o['state'] for o in out['ops']] == ['accepted', 'rejected'] and 'No such worker' in out['ops'][1]['result']
    assert [o['target'] for o in cli(capsys, 'ops', run_id, '--open')] == ['w-b']
    for args in (['task.skip'], ['fleet.start', 'w-a'], ['task.skip', '--failed']):
        cli(capsys, 'op', run_id, *args, code=1)


def test_op_retries_failed_tasks_and_numbers_reruns(run, capsys):
    run_id = begin(run)
    q = Queue(run_id, host='pc-a')
    assert cli(capsys, 'op', run_id, 'task.retry', '--failed')['ops'] == []
    for task in ('task-1', 'task-2'):
        q.next('w-a')
        q.set(task, 'w-a', 'failed', memo='x')
    out = cli(capsys, 'op', run_id, 'task.retry', '--failed')
    assert [(o['target'], o['state']) for o in out['ops']] == [('task-1', 'applied'), ('task-2', 'applied')]
    q.forget_overlay()
    task = q.next('w-a')['id']
    (q.out_dir(q.task(task))).mkdir(parents=True, exist_ok=True)
    (q.out_dir(q.task(task)) / 'result.txt').write_text('done')
    q.done(task, 'w-a')
    assert cli(capsys, 'op', run_id, 'task.rerun', task)['ops'][0]['added'] == f'{task}-2'
    assert [o.get('added') for o in cli(capsys, 'op', run_id, 'task.rerun', task, task)['ops']] == [f'{task}-3', f'{task}-4']


def test_reply_closes_only_what_the_agent_handles(run, capsys):
    run_id = begin(run)
    request = cli(capsys, 'op', run_id, 'request', '--text', 'please split task-3 in two')['ops'][0]
    other = cli(capsys, 'op', run_id, 'task.priority', 'task-1', 'priority=1')['ops'][0]
    assert cli(capsys, 'reply', run_id, request['id'], '--result', 'added to the job definition')['closed'] is True
    cli(capsys, 'reply', run_id, other['id'], '--result', 'x', code=1)
    assert cli(capsys, 'ops', run_id, '--open') == []


def test_start_registers_the_page_and_starts_the_fleet(run, capsys):
    out = cli(capsys, 'start', run, '--slug', 'page-1', '--go')
    assert out['registered']['runs'] == [out['run_id']] and out['ops'][0]['kind'] == 'fleet.start' and out['tend'][0]['workers'] == {'w-a': 'launched:direct'}
    assert out['tending'].startswith('not running')
    assert 'ops' not in cli(capsys, 'start', run, '--slug', 'page-1', '--go')          # no second request once started
    done = cli(capsys, 'wait', out['run_id'], '--timeout', 30)
    assert done['reason'] == 'no task is left to take and none is running' and done['totals']['done'] == 3


def test_wait_returns_on_failures_and_when_nothing_runs(run, capsys, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_WAIT_SECONDS', '0.05')
    run_id = begin(run)
    assert cli(capsys, 'wait', run_id)['reason'] == 'no worker is running'
    q = Queue(run_id, host='pc-a')
    q.ledger.heartbeat('w-a', {'alive': True, 'usage': {}, 'hold': '', 'running': {}})
    q.next('w-a')
    assert cli(capsys, 'wait', run_id, '--timeout', 0.2)['reason'] == 'timed out'
    q.set('task-1', 'w-a', 'failed', memo='x')
    out = cli(capsys, 'wait', run_id)
    assert out['reason'] == 'some tasks failed or are not responding' and out['tasks'] == [{'id': 'task-1', 'state': 'failed'}]
    assert cli(capsys, 'wait', run_id, '--ignore', 'task-1')['reason'] == 'no worker is running'


def test_tend_loop_picks_up_new_runs_and_runs_only_once(run, tmp_path):
    command = [str(dispatcher.entry()), 'tend', '--loop', '--every', '0.2']
    log = config.state_dir() / 'tend-loop.log'
    loop = subprocess.Popen(command, start_new_session=True)
    try:
        assert wait_for(lambda: log.exists() and log.read_text().strip() == '[]')
        second = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert 'already running' in second.stdout
        assert dispatcher.ensure_tend() == 'running'
        run_id = begin(run)                                         # a run started while the loop is going
        add(run_id, 'fleet.start')
        assert wait_for(lambda: all(t['state'] == 'done' for t in Queue(run_id, host='pc-a').states()))
    finally:
        os.killpg(loop.pid, signal.SIGTERM)                         # stop only the process group we started
        loop.wait(10)


def test_failed_notice_is_sent_again_next_time(run, monkeypatch):
    works = []
    def fake_emit(kind, text, q, dry_run=False, **fields):
        return {'emitted': bool(works)}
    monkeypatch.setattr(dispatcher, 'emit', fake_emit)
    q = Queue(begin(run), host='pc-a')
    task = q.states()[0]
    data = {'runners': [{'name': r['name'], 'host': r['host']} for r in q.runners()], 'conflicts': [], 'totals': {'all': 1, 'done': 0, 'failed': 1, 'skipped': 0},
            'tasks': [{'id': task['id'], 'state': 'failed', 'host': q.host, 'memo': {'t': 'msg.memo.exit_code', 'a': {'code': 2}}}]}
    first = dispatcher.notify(q, data)
    works.append(True)
    second = dispatcher.notify(q, data)
    third = dispatcher.notify(q, data)
    assert [e['key'] for e in first] == [e['key'] for e in second] and first and second[0]['emitted'] and third == []


def test_notice_scope_is_the_run_id(run, tmp_path):
    run_id = begin(run)
    q = Queue(run_id, host='pc-a')
    q.next('w-a')
    q.set('task-1', 'w-a', 'failed', memo='\u69d8\u5f0f\u304c\u9055\u3063\u305f')
    dispatcher.tend()
    stopped = [line for line in log(tmp_path) if 'work_stopped' in line]
    assert stopped and f'"run_id": "{run_id}"' in stopped[0] and '"output": "shared:projects/dispatcher-out"' in stopped[0]


def test_two_runs_on_one_page_and_requests_are_routed(run, tmp_path):
    first = begin(run)
    other = write_def(tmp_path / 'shared', 'projects/run2', **dict(JOB, title='Second'))
    second = begin(other)
    page.register_page('page-1', owner='u_owner', add=[first, second])
    result = page.take_in('page-1', requests={'u_owner': {
        f'op-route-0000000{i}': {'run': run_id, 'kind': 'task.priority', 'target': 'task-2', 'args': {'priority': i}} for i, run_id in ((1, first), (2, second))}})
    assert {r['run'] for r in result['accepted']} == {first, second}
    assert Queue(first, host='pc-a').task('task-2')['priority'] == 1 and Queue(second, host='pc-a').task('task-2')['priority'] == 2
    template = tmp_path / 'page.html'
    template.write_text(TEMPLATE)
    made = dispatcher.snapshot(dispatcher.open_runs(), template=template, out=tmp_path / 'page')
    assert {r['run_id'] for r in made['runs']} == {first, second}
    assert (tmp_path / 'page/index.html').read_text().count('class="status-data"') == 2


def test_two_runs_run_at_once_within_the_account_limit(run, tmp_path):
    first = begin(run)
    second = begin(write_def(tmp_path / 'shared', 'projects/run2', **JOB))
    for run_id in (first, second):
        add(run_id, 'fleet.start')
    workers = [r['workers'] for r in dispatcher.tend()]
    assert workers == [{'w-a': 'launched:direct'}, {'w-a': 'launched:direct'}]
    assert wait_for(lambda: all(t['state'] == 'done' for run_id in (first, second) for t in Queue(run_id, host='pc-a').states()))
    assert wait_for(lambda: not any(dispatcher.worker_alive(Queue(r, host='pc-a'), 'w-a') for r in (first, second)))


def test_run_not_yet_synced_is_watched(run, tmp_path):
    run_id = begin(run)
    (ledger.Ledger(run_id, 'pc-a').dir / 'def').rename(tmp_path / 'def-moved')   # mimics a machine that the job definition has not reached yet
    result = dispatcher.tend()[0]
    assert result['state'] == 'watching' and 'not in the ledger' in result['error']


def test_snapshot_without_the_shipped_page_says_how_to_get_it(run, tmp_path, monkeypatch, capsys):
    run_id = begin(run)
    monkeypatch.setattr(dispatcher, 'PAGE_TEMPLATE', tmp_path / 'not-built' / 'page.html')
    assert dispatcher.main(['snapshot', run_id]) == 1
    err = capsys.readouterr().err
    assert 'page that ships with agent-fleet is missing' in err and '--template' in err
    assert dispatcher.main(['snapshot', run_id, '--template', str(TEMPLATE_FILE)]) == 0       # another page can be given
    assert 'fdz1:' in Path(json.loads(capsys.readouterr().out)['page']).read_text()


def test_start_warns_when_machines_would_each_get_their_own_folder(run, tmp_path):
    """A place below the home folder is a different folder on every machine: fine for one machine, said aloud for several."""
    shared = tmp_path / 'shared'
    assert 'warnings' not in dispatcher.start(run)
    both = dispatcher.start(write_def(shared, 'projects/home', **dict(JOB, name='home', output={'dir': '~/out'}, input={'dir': '~/in'})))
    assert len(both['warnings']) == 2 and all('pc-a, pc-b' in w and '<root>:<relative>' in w for w in both['warnings'])
    assert 'input.dir is ~/in' in both['warnings'][0] and 'output.dir is ~/out' in both['warnings'][1]
    alone = dict(JOB, name='alone', output={'dir': '~/out'}, runners=[JOB['runners'][0]])
    assert 'warnings' not in dispatcher.start(write_def(shared, 'projects/alone', **alone))


def test_wait_ends_when_every_started_worker_is_on_a_machine_that_does_nothing(run, capsys, monkeypatch):
    """Nothing runs, so no task ever counts as not responding: the stalled workers end the wait and are named."""
    monkeypatch.setenv('AGENT_FLEET_WAIT_SECONDS', '0.05')
    monkeypatch.setattr(dispatcher, 'tend_now', lambda runs: {})                    # no worker is launched in this test
    run_id = begin(run)
    dispatcher.operate(run_id, 'fleet.start')
    out = cli(capsys, 'wait', run_id, '--timeout', 0.2)                             # just asked to start: they get the time to come up
    assert out['reason'] == 'timed out' and out['stalled_workers'] == []
    localstop.stop(run_id)                                                          # this machine is stopped: its worker does nothing
    out = cli(capsys, 'wait', run_id, '--timeout', 0.2)
    assert out['reason'] == 'timed out' and out['stalled_workers'] == [{'name': 'w-a', 'host': 'pc-a', 'why': 'machine_stopped'}]
    q = Queue(run_id, host='pc-a')
    monkeypatch.setattr(Queue, 'lease', lambda self: -1)                            # the other machine has been silent for longer than the lease
    out = cli(capsys, 'wait', run_id)
    assert out['reason'].startswith('tasks are left, but every worker') and out['totals']['pending'] == 3
    assert out['stalled_workers'] == [{'name': 'w-a', 'host': 'pc-a', 'why': 'machine_stopped'}, {'name': 'w-b', 'host': 'pc-b', 'why': 'no_heartbeat'}]
    localstop.resume(run_id)
    q.ledger.heartbeat('w-a', {'alive': True, 'usage': {}, 'hold': '', 'running': {}})
    monkeypatch.setattr(Queue, 'worker_alive', lambda self, host, runner: host == 'pc-a')
    out = cli(capsys, 'wait', run_id, '--timeout', 0.2)                             # one worker lives: the wait goes on, the other is named
    assert out['reason'] == 'timed out' and out['stalled_workers'] == [{'name': 'w-b', 'host': 'pc-b', 'why': 'no_heartbeat'}]
