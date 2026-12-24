"""`stop` and `resume`: a person stops this machine's part, and no request from the ledger starts it again."""
import json
import time

import pytest

from helpers import write_def
from agent_fleet import dispatcher, localstop, osdeps, supervisor
from agent_fleet.queue import Queue
from test_dispatcher import JOB, add, begin, run, use, wait_for  # noqa: F401 (run prepares the test)

SLOW = dict(JOB, engine_command='echo $$ > "{local_dir}/engine-{task_id}.pid"; sleep 300; printf done > "{out_dir}/result.txt"')


def engines(q):
    """The engine processes that this machine started for the run, as identities."""
    return [osdeps.identity(int(p.read_text())) for p in q.local_dir.glob('engine-*.pid')]


def cli(capsys, *args, code=0):
    capsys.readouterr()
    assert dispatcher.main(list(args)) == code
    out = capsys.readouterr()
    return json.loads(out.out) if code == 0 else out.err


@pytest.fixture
def working(run, tmp_path):
    """A started run whose worker on this machine is in the middle of two tasks."""
    run_id = begin(write_def(tmp_path / 'shared', 'projects/slow', **SLOW))
    add(run_id, 'fleet.start')
    assert dispatcher.tend()[0]['workers'] == {'w-a': 'launched:direct'}
    q = Queue(run_id, host='pc-a')
    assert wait_for(lambda: len(list(q.local_dir.glob('engine-*.pid'))) == 2 and all(engines(q)))
    yield run_id, q
    localstop.stop(everything=True)                # whatever a test left running


def test_stop_leaves_no_process_and_hands_the_tasks_back(working, capsys):
    run_id, q = working
    supervisor_record = json.loads(next(q.local_dir.glob('supervisor_*.pid')).read_text())
    running = engines(q)
    assert osdeps.same(supervisor_record) and all(osdeps.same(r) for r in running)
    out = cli(capsys, 'stop', run_id)
    [result] = out['runs']
    assert out['stopped'] == run_id and result['supervisors'] >= 1 and result['engines'] == 2 and len(result['released']) == 2
    assert not osdeps.same(supervisor_record) and not any(osdeps.same(r) for r in running)
    assert not dispatcher.worker_alive(q, 'w-a')
    q.refresh(force=True)
    assert {t['state'] for t in q.states()} == {'pending'} and all(not t.get('runner') for t in q.states())
    kinds = [e['kind'] for e in q.events()]
    assert kinds.count('task.released') == 2                                    # other machines can take them now


def test_requests_in_the_ledger_do_not_restart_a_stopped_machine(working, capsys, tmp_path, monkeypatch):
    run_id, q = working
    cli(capsys, 'stop', run_id)
    add(run_id, 'worker.start', 'w-a')                                          # anyone who can write to the ledger can ask
    add(run_id, 'fleet.start')
    assert dispatcher.tend_run(run_id) == {'run_id': run_id, 'state': 'stopped-here', 'workers': {}}
    assert [r for r in dispatcher.tend() if r.get('run_id') == run_id][0]['state'] == 'stopped-here'
    with pytest.raises(ValueError, match=f'agent-fleet resume {run_id}'):
        dispatcher.launch_worker(q, 'w-a')
    with pytest.raises(ValueError, match='resume'):
        supervisor.supervise(q, 'w-a', max_new=1, poll_seconds=.01, max_cycles=3)
    assert 'resume' in cli(capsys, 'run', run_id, 'supervise', '--runner', 'w-a', '--max-new', '1', code=1)
    cli(capsys, 'op', run_id, 'worker.start', 'w-a')                            # accepted into the ledger, but nothing starts here
    time.sleep(.5)
    assert not dispatcher.worker_alive(q, 'w-a') and {t['state'] for t in Queue(run_id, host='pc-a').states()} == {'pending'}
    # another machine is not stopped by this machine's flag
    use(monkeypatch, tmp_path, 'pc-b')
    assert not localstop.stopped(run_id)


def test_resume_lets_the_next_periodic_step_start_the_worker_again(working, capsys):
    run_id, q = working
    cli(capsys, 'stop', run_id)
    out = cli(capsys, 'resume', run_id)
    assert out['removed'] == [f'run-{run_id}'] and out['still_stopped'] == {'all': False, 'runs': []}
    assert [r for r in dispatcher.tend() if r.get('run_id') == run_id][0]['workers'] == {'w-a': 'launched:direct'}
    assert wait_for(lambda: dispatcher.worker_alive(q, 'w-a'))


def test_stop_all_covers_every_run_and_the_loop(working, capsys, tmp_path):
    run_id, q = working
    other = begin(write_def(tmp_path / 'shared', 'projects/other', **dict(SLOW, name='other')))
    out = cli(capsys, 'stop', '--all')
    assert out['stopped'] == 'all' and {r['run_id'] for r in out['runs']} >= {run_id, other} and out['loop'] is False
    assert not any(osdeps.same(r) for r in engines(q))
    assert dispatcher.tend() == [{'state': 'stopped-here'}] or all(r.get('state') == 'stopped-here' for r in dispatcher.tend())
    assert dispatcher.ensure_tend().startswith('stopped on this machine')
    assert cli(capsys, 'resume', '--all')['still_stopped'] == {'all': False, 'runs': []}
    assert 'run id' in cli(capsys, 'stop', code=1) and 'run id' in cli(capsys, 'stop', run_id, '--all', code=1)


def test_the_loop_ends_when_this_machine_is_stopped(run, capsys):
    import subprocess
    loop = subprocess.Popen([str(dispatcher.entry()), 'tend', '--loop', '--every', '0.2'], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: osdeps.same(localstop._record(localstop.loop_pidfile())))
        assert cli(capsys, 'stop', '--all')['loop'] is True
        assert loop.wait(20) is not None and not localstop.loop_pidfile().exists() or not osdeps.same(localstop._record(localstop.loop_pidfile()))
        again = subprocess.run([str(dispatcher.entry()), 'tend', '--loop', '--every', '0.2'], capture_output=True, text=True, timeout=60)
        assert 'stopped' in again.stdout                                         # it does not come back while the flag is there
    finally:
        if loop.poll() is None:
            loop.kill()


def test_another_machine_takes_and_completes_what_a_stopped_machine_held(run, tmp_path, monkeypatch, capsys):
    """Machine A is stopped in the middle of its tasks; they go back to the pool, and machine B's worker finishes them."""
    command = ('if [ "{runner}" = w-a ]; then echo $$ > "{local_dir}/engine-{task_id}.pid"; sleep 300; fi; '
               'printf "by {runner}" > "{out_dir}/result.txt"')
    run_id = begin(write_def(tmp_path / 'shared', 'projects/handover', **dict(JOB, name='handover', engine_command=command)))
    add(run_id, 'worker.start', 'w-a')                                          # only machine A works at first
    assert dispatcher.tend_run(run_id)['workers'] == {'w-a': 'launched:direct'}
    a = Queue(run_id, host='pc-a')
    assert wait_for(lambda: len(list(a.local_dir.glob('engine-*.pid'))) == 2 and all(engines(a)))
    held = sorted(t['id'] for t in a.states() if t['state'] == 'running' and t['runner'] == 'w-a')
    assert len(held) == 2
    out = cli(capsys, 'stop', run_id)
    assert sorted(out['runs'][0]['released']) == held and not any(osdeps.same(r) for r in engines(a))
    released = [e for e in Queue(run_id, host='pc-a').events() if e['kind'] == 'task.released']
    assert sorted(e['task'] for e in released) == held
    assert all(e['data']['memo'] == localstop.STOP_MEMO for e in released)
    assert not [e for e in Queue(run_id, host='pc-a').events() if e['kind'] in ('task.failed', 'task.paused', 'claim.yield')]
    try:
        use(monkeypatch, tmp_path, 'pc-b')
        add(run_id, 'worker.start', 'w-b')
        assert dispatcher.tend_run(run_id)['workers'] == {'w-b': 'launched:direct'}
        b = Queue(run_id, host='pc-b')
        assert wait_for(lambda: all(t['state'] == 'done' for t in b.states()), seconds=60)
        assert {t['runner'] for t in b.states()} == {'w-b'}
        for task in held:
            assert (tmp_path / 'shared/projects/dispatcher-out' / task / 'result.txt').read_text() == 'by w-b'
        use(monkeypatch, tmp_path, 'pc-a')
        assert dispatcher.tend_run(run_id)['state'] == 'stopped-here' and not dispatcher.worker_alive(a, 'w-a')   # A stays stopped
    finally:
        for host in ('pc-b', 'pc-a'):
            use(monkeypatch, tmp_path, host)
            localstop.stop(everything=True)


def test_stop_ends_the_processes_when_the_ledger_cannot_be_read(working, capsys):
    """Another machine moved the ledger to a format this tool does not know: `stop` still ends everything here."""
    from agent_fleet import places
    run_id, q = working
    supervisor_record = json.loads(next(q.local_dir.glob('supervisor_*.pid')).read_text())
    running = engines(q)
    mark = places.ledger_root() / 'format.json'
    before = mark.read_text()
    mark.write_text('{"format": 999}')
    try:
        out = cli(capsys, 'stop', '--all')
        [result] = out['runs']
        assert 'ledger_error' in out and result['run_id'] == run_id                 # found without the ledger
        assert result['supervisors'] >= 1 and result['engines'] == 2
        assert result['released'] == [] and result['error'] and 'stop' in result['not_released']
        assert not osdeps.same(supervisor_record) and not any(osdeps.same(r) for r in running)
        again = cli(capsys, 'stop', run_id)['runs'][0]                              # one run, the same way
        assert again['error'] and again['supervisors'] == 0
    finally:
        mark.write_text(before)
    out = cli(capsys, 'stop', run_id)                                               # the ledger is back: the tasks are returned
    assert len(out['runs'][0]['released']) == 2


def test_stop_ends_a_setup_command_before_the_task_goes_back(run, tmp_path, capsys):
    """A setup command can run for hours. `stop` ends it, so that no other machine works on the task at the same time."""
    marker = tmp_path / 'hook.pid'
    job = dict(SLOW, name='hooked', setup={'command': f'echo $$ > "{marker}"; sleep 300'})
    run_id = begin(write_def(tmp_path / 'shared', 'projects/hooked', **job))
    add(run_id, 'fleet.start')
    dispatcher.tend()
    q = Queue(run_id, host='pc-a')
    try:
        assert wait_for(lambda: marker.exists() and marker.read_text().strip())
        hook = osdeps.identity(int(marker.read_text()))
        supervisor_record = json.loads(next(q.local_dir.glob('supervisor_*.pid')).read_text())
        assert osdeps.same(hook) and list(localstop.hooks_dir(q.local_dir).glob('*.json'))
        began = time.monotonic()
        result = cli(capsys, 'stop', run_id)['runs'][0]
        assert not osdeps.same(hook) and not osdeps.same(supervisor_record)
        assert time.monotonic() - began < 8                                         # the supervisor did not wait to be killed
        assert len(result['released']) == 1 and not list(localstop.hooks_dir(q.local_dir).glob('*.json'))
        q.refresh(force=True)
        assert {t['state'] for t in q.states()} == {'pending'}                      # not failed: another machine can take it
    finally:
        localstop.stop(everything=True)


def test_a_finish_command_stopped_here_pauses_the_task_instead_of_failing_it(run, tmp_path, monkeypatch):
    from agent_fleet import osdeps as os_module
    job = dict(JOB, name='finishing', finish={'command': 'sleep 300'})
    run_id = begin(write_def(tmp_path / 'shared', 'projects/finishing', **job))
    q = Queue(run_id, host='pc-a')
    add(run_id, 'worker.start', 'w-a')
    monkeypatch.delenv('AGENT_FLEET_NO_FINISH', raising=False)
    flagged = []

    def flag_then_stopped(run=None):                                                # the stop arrives while finish runs
        flagged.append(run)
        return len(flagged) > 3
    monkeypatch.setattr(localstop, 'check', lambda run: None)
    monkeypatch.setattr(localstop, 'stopped', flag_then_stopped)
    supervisor.supervise(q, 'w-a', poll_seconds=.01, max_cycles=300, usage_reader=lambda item: None)
    states = {t['state'] for t in q.states() if t.get('runner') == 'w-a'}
    assert states and states <= {'paused', 'running'} and not any(t['state'] == 'failed' for t in q.states())
    assert not list(localstop.hooks_dir(q.local_dir).glob('*.json'))


def test_a_supervisor_that_starts_while_this_machine_stops_takes_nothing(run, tmp_path, monkeypatch):
    """`stop` cannot find a supervisor that has not written its record yet: the supervisor looks at the flag itself."""
    run_id = begin(write_def(tmp_path / 'shared', 'projects/late', **dict(JOB, name='late')))
    q = Queue(run_id, host='pc-a')
    add(run_id, 'worker.start', 'w-a')
    monkeypatch.setattr(localstop, 'check', lambda run: None)                       # it passed the check just before the stop
    localstop._set(run_id)
    supervisor.supervise(q, 'w-a', poll_seconds=.01, max_cycles=50, usage_reader=lambda item: None)
    q.refresh(force=True)
    assert {t['state'] for t in q.states()} == {'pending'} and not [e for e in q.events() if e['kind'] == 'claim.start']
    assert localstop.local_runs() == [run_id]
