"""Workers that run an older version of the tool: which ones are stopped, which ones are only reported, and what happens after the update."""
import json

import pytest

from helpers import dispatcher, ops, other_host, make
from agent_fleet import engines, i18n, names, shellvalues, status, versions

RISKY = {'tasks': {'list': [{'id': 'a', 'vars': {'path': 'my file; x.txt'}}]}, 'engine_command': 'cat "{path}"'}


def join(q, host, version, runner='', alive=True):
    """Make a machine join as this version would: its record, and a worker's heartbeat. '' leaves the version out, as 0.3.0 did."""
    remote = other_host(q, host)
    remote.ledger.write_host({'engines': engines.local()} | ({'version': version} if version else {}))
    if runner:
        n = remote.ledger.heartbeat(runner, {'alive': alive, 'usage': {}, 'hold': '', 'running': {}})
        path = remote.ledger.dir / 'hb' / f'{host}_{n:08d}.json'
        beat = json.loads(path.read_text())
        beat.pop('version')
        path.write_text(json.dumps(beat | ({'version': version} if version else {})))
    q.forget_overlay()


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(dispatcher, 'launch_worker', lambda q, runner: 'test')


def start(q):
    assert ops.Store(q).sync([{'id': 'op-start-0001', 'data': {'kind': 'fleet.start'}}])['outcomes'][0]['state'] == 'accepted'


def tend(q):
    dispatcher.tend_run(q.run_id)
    q.forget_overlay()
    return {r['name']: r for r in q.runners()}


def test_a_worker_records_its_version(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch)
    tend(q)
    assert q.ledger.hosts()['host1']['version'] == names.VERSION
    q.ledger.heartbeat('r1', {'alive': True})
    assert q.ledger.heartbeats()[('host1', 'r1')]['version'] == names.VERSION
    found = versions.survey(q)
    assert found['r1']['state'] == 'current' and found['r2'] == {'version': '', 'state': 'unknown', 'needed': '', 'restart': False}


@pytest.mark.parametrize('version', ['', '0.2.1'])
def test_an_older_worker_that_the_run_goes_wrong_on_is_stopped(tmp_path, monkeypatch, quiet, version):
    q = make(tmp_path, monkeypatch, **RISKY)
    start(q)
    join(q, 'host2', version, 'r2')
    rows = tend(q)
    assert (rows['r2']['stopped'], rows['r2']['stopped_by'], rows['r2']['stopped_needs']) == (True, 'version', '0.4.0')
    assert rows['r1']['stopped'] is False
    count = len(ops.Store(q).accepted())
    tend(q)
    assert len(ops.Store(q).accepted()) == count      # asked once
    # what an older version reads in the ledger is an ordinary stop of that worker
    op = ops.Store(q).accepted()[-1]
    assert ops.normalize(op)['kind'] == 'worker.stop' and op['target'] == 'r2'
    # starting the Fleet or the worker does not bring it back
    ops.Store(q).sync([{'id': 'op-start-0002', 'data': {'kind': 'fleet.start'}}])
    assert q.runner('r2', check_host=False)['stopped'] is True
    refused = ops.Store(q).sync([{'id': 'op-start-0003', 'data': {'kind': 'worker.start', 'target': 'r2'}}])['outcomes'][0]
    assert refused['state'] == 'rejected' and i18n.key_of(refused['result']) == 'msg.op.worker_version'
    row = next(r for r in status.build_status(q)['runners'] if r['name'] == 'r2')
    assert row['tool_version'] == {'version': version, 'state': 'unsupported', 'needed': '0.4.0', 'restart': False}


def test_an_older_worker_is_only_reported_when_the_run_works_on_it(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'path': 'plain.txt'}}]}, engine_command='cat "{path}"')
    start(q)
    join(q, 'host2', '', 'r2')
    rows = tend(q)
    assert rows['r2']['stopped'] is False
    found = versions.outdated(status.build_status(q)['runners'])
    assert [(r['worker'], r['state'], r['version']) for r in found] == [('r2', 'old', '0.3.0 or earlier')]
    assert dispatcher.after_change(q.run_id)['old_versions'] == found


def test_a_recorded_version_that_is_new_enough_is_not_stopped(tmp_path, monkeypatch, quiet):
    monkeypatch.setattr(names, 'VERSION', '0.5.0')
    q = make(tmp_path, monkeypatch, **RISKY)
    start(q)
    join(q, 'host2', '0.4.0', 'r2')
    assert tend(q)['r2']['stopped'] is False
    assert versions.survey(q)['r2']['state'] == 'old'


def stopped_for_version(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, **RISKY)
    start(q)
    join(q, 'host2', '', 'r2')
    tend(q)
    join(q, 'host2', '', 'r2', alive=False)       # its supervisor ended
    return q


def test_the_worker_starts_again_after_its_machine_is_updated(tmp_path, monkeypatch, quiet):
    q = stopped_for_version(tmp_path, monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_HOST', 'host2')
    rows = tend(other_host(q, 'host2'))
    assert rows['r2']['stopped'] is False and not rows['r2']['stopped_by']


@pytest.mark.parametrize('kind,target', [('fleet.stop', ''), ('worker.stop', 'r2')])
def test_a_stop_by_the_user_outlives_the_update(tmp_path, monkeypatch, quiet, kind, target):
    q = stopped_for_version(tmp_path, monkeypatch)
    ops.Store(q).sync([{'id': 'op-stop-0001', 'data': {'kind': kind, 'target': target}}])
    monkeypatch.setenv('AGENT_FLEET_HOST', 'host2')
    assert tend(other_host(q, 'host2'))['r2']['stopped'] is True


def test_a_need_known_only_to_a_newer_machine_holds_here(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch)
    start(q)
    ops.Store(q).own('ver-00000001', 'worker.stop', 'r1', reason='version', needs='99.0.0')
    assert tend(q)['r1']['stopped'] is True and versions.survey(q)['r1']['state'] == 'unsupported'


def test_an_updated_machine_gets_time_to_restart_its_supervisor(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch, **RISKY)
    start(q)
    join(q, 'host2', '', 'r2')
    other_host(q, 'host2').ledger.write_host({'engines': [], 'version': names.VERSION})
    assert tend(q)['r2']['stopped'] is False and versions.survey(q)['r2']['state'] == 'updating'
    monkeypatch.setattr(versions, 'RELOAD_SECONDS', -1)
    assert tend(q)['r2']['stopped'] is True


def test_two_machines_that_stop_a_worker_at_once_count_as_one(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch, runners=[{'name': n, 'host': h, 'engine': 'shell'} for n, h in (('r1', 'host1'), ('r2', 'host2'), ('r3', 'host3'))], **RISKY)
    start(q)
    join(q, 'host2', '', 'r2')
    one, two = other_host(q, 'host1'), other_host(q, 'host3')
    one.runners(), two.runners()
    monkeypatch.setattr(two, 'refresh', lambda force=False: two)      # has not seen the other's request yet
    versions.enforce(two, lambda q, name: True)
    ids = [op['id'] for op in ops.Store(two).accepted()]
    monkeypatch.setattr(one, 'refresh', lambda force=False: one)
    versions.enforce(one, lambda q, name: True)
    assert [op['id'] for op in ops.Store(one).accepted()] == ids


def test_versions_that_cannot_be_read_count_as_unrecorded():
    assert versions.number('0.10.2') > versions.number('0.9.9') and versions.number('0.4.0-dev') == (0, 4, 0)
    assert versions.number('x') == versions.number(None) == versions.number(4) == versions.number('1' * 5000 + '.0.0') == ()


def test_what_makes_a_run_need_the_newer_quoting():
    shell, claude = {'engine': 'shell'}, {'engine': 'claude'}
    tasks = [{'id': 'a', 'vars': {'path': 'a b', 'files': ['x', 'y;z'], 'plain': 'ok.txt'}}]
    need = lambda job, runner=shell: shellvalues.needs_quoting(job, tasks, runner)
    assert need({'engine_command': 'cat {path}'}) and need({'engine_command': 'cat {files}'})
    assert not need({'engine_command': 'cat {plain} {in_dir}'}) and not need({'engine_command': 'cat {path}'}, claude)
    assert need({'done': {'command': 'test -s "{path}"'}}, claude)
    assert need({'permissions': {'allow': ['Read({path})']}}, claude) and not need({'permissions': {'allow': ['Read({path})']}})


def test_a_worker_updated_alone_shows_that_the_other_side_is_behind(tmp_path, monkeypatch, quiet):
    """The machine that manages the run has no worker: both that machine and the worker's machine tell that it is behind."""
    q = make(tmp_path, monkeypatch, runners=[{'name': 'r2', 'host': 'host2', 'engine': 'shell'}])
    start(q)
    join(q, 'host2', '9.0.0', 'r2')
    tend(q)
    data = status.build_status(q)
    assert data['old_machines'] == [{'host': 'host1', 'version': names.VERSION}]
    assert data['runners'][0]['tool_version']['state'] == 'current'
    found = dispatcher.after_change(q.run_id)['old_versions']
    assert [(r['worker'], r['host'], r['version']) for r in found] == [('', 'host1', names.VERSION)]
    # the other way round: the managing machine recorded no version, and the worker's machine finds it
    q.ledger.write_host({'engines': []})
    monkeypatch.setenv('AGENT_FLEET_HOST', 'host2')
    there = other_host(q, 'host2')
    assert status.build_status(there)['old_machines'] == [{'host': 'host1', 'version': ''}]
    sent = []
    monkeypatch.setattr(dispatcher, 'emit', lambda kind, text, *a, **k: sent.append(kind) or {'emitted': True})
    monkeypatch.setattr(names, 'VERSION', '9.0.0')
    dispatcher.notify(there, status.build_status(there))
    assert sent == ['change_detected']


def test_the_managing_machine_without_workers_tells_of_an_older_worker(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch, runners=[{'name': 'r2', 'host': 'host2', 'engine': 'shell'}])
    join(q, 'host2', '0.2.1', 'r2')
    sent = []
    monkeypatch.setattr(dispatcher, 'emit', lambda kind, text, *a, **k: sent.append(k['reason']) or {'emitted': True})
    tend(q)
    tend(q)
    assert len(sent) == 1 and 'r2 (host2, 0.2.1)' in sent[0]


def test_a_machine_whose_workers_were_released_is_not_reported(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch)
    join(q, 'host2', '0.2.1')
    ops.Store(q).sync([{'id': 'op-rel-0001', 'data': {'kind': 'worker.release', 'target': 'r2'}}])
    q.forget_overlay()
    assert q.runner('r2', check_host=False)['released'] and status.build_status(q)['old_machines'] == []


def test_a_worker_still_on_the_old_version_after_the_update_is_to_be_restarted(tmp_path, monkeypatch, quiet):
    q = make(tmp_path, monkeypatch)
    join(q, 'host2', '0.2.1', 'r2')
    other_host(q, 'host2').ledger.write_host({'engines': [], 'version': names.VERSION})
    assert versions.survey(q)['r2']['state'] == 'updating' and not versions.outdated(status.build_status(q)['runners'])
    monkeypatch.setattr(versions, 'RELOAD_SECONDS', -1)
    row = status.build_status(q)['runners'][1]
    assert (row['tool_version']['state'], row['tool_version']['restart']) == ('old', True)
    assert 'start it' in versions.outdated([row])[0]['note']
