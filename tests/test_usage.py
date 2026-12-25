"""Collecting usage: reading workers that are not running, sharing by account, reload requests from the page. No model is called."""
import datetime as dt
import json
import threading
import time

import pytest

from helpers import Artifact, make, setup_env, use_pc, write_def
from agent_fleet import usagelib
from agent_fleet import dispatcher, i18n, ops, page, probe, status, supervisor, usage
from agent_fleet.i18n import msg
from agent_fleet.queue import Queue

DAY = 86400


def iso(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat()


@pytest.fixture
def calls(monkeypatch):
    """Replace probe.probe with one that records the worker and returns 50%. Workers put in reasons cannot be read."""
    class Calls(list):
        reasons = {}
        pct = 50
        seconds = 0

    found = Calls()

    def fake(runner, run=None, now=None):
        found.append(runner['name'])
        time.sleep(found.seconds)
        if runner['name'] in found.reasons:
            return None, found.reasons[runner['name']]
        now = time.time()
        windows = {'five_hour': usagelib._window(found.pct, now + 600, None, now)}
        return usagelib._combine([(now, windows, None)], now), ''
    monkeypatch.setattr(probe, 'probe', fake)
    monkeypatch.setattr(probe.engines, 'read_usage', lambda runner, local_paths=(): None)
    return found


def claude(name, host='pc-a', account='login', **more):
    """A worker of the login, or of a token account (the sidecar engine)."""
    return {'name': name, 'host': host, 'engine': 'claude' if account == 'login' else 'sidecar', 'account': account} | more


def use(monkeypatch, tmp_path, host):
    use_pc(tmp_path, monkeypatch, host)


@pytest.fixture
def begin(tmp_path, monkeypatch, calls):
    shared = setup_env(tmp_path, monkeypatch, 'pc-a')
    use(monkeypatch, tmp_path, 'pc-a')
    monkeypatch.setenv('AGENT_FLEET_USAGE_PROBE', 'on')

    def start(*runners, name='usage-test'):
        root = write_def(shared, 'projects/' + name, name=name, tasks={'list': [{'id': 't1'}]}, assignment={'claim_settle_seconds': 0},
                         output={'dir': 'shared:projects/out-' + name}, runners=list(runners), engine_command='true', done={})
        return dispatcher.start(root)['run_id']
    return start


def beat(run_id, name, ago=3600, **more):
    """Make a worker that is not running, with usage read `ago` seconds ago."""
    at = iso(time.time() - ago)
    dispatcher.open_queue(run_id).ledger.heartbeat(name, {'alive': False, 'hold': '', 'running': {}, 'usage': {'read_at': at, 'at': at, 'five_hour': {'pct': 10, 'resets': time.time() + 60}} | more})


def shown(run_id):
    return {r['name']: r['usage'] for r in status.build_status(dispatcher.open_queue(run_id))['runners']}


def ask(run_id, op_id='op-usage-00001', by=''):
    data = {'id': op_id, 'run': run_id, 'kind': 'usage.refresh', 'at': iso(time.time()), 'by': by}
    return ops.Store(dispatcher.open_queue(run_id)).sync([{'id': op_id, 'data': data}])['outcomes'][0]


def row(run_id, op_id='op-usage-00001'):
    return next(r for r in ops.Store(dispatcher.open_queue(run_id)).rows() if r['id'] == op_id)


# ---- reading in the periodic step ----

def test_idle_worker_is_read_on_joining_and_every_half_hour(begin, calls):
    run_id = begin(claude('w'))
    q = dispatcher.open_queue(run_id)
    assert usage.refresh_idle(q, q.runner('w')) is True
    assert shown(run_id)['w']['five_hour']['pct'] == 50 and shown(run_id)['w']['error'] == ''
    assert usage.refresh_idle(q, q.runner('w')) is False and calls == ['w']
    beat(run_id, 'w', ago=1700)
    assert usage.refresh_idle(q, q.runner('w')) is False
    assert usage.refresh_idle(q, q.runner('w'), now=time.time() + 1801) is True and calls == ['w', 'w']


def test_a_started_worker_without_tasks_is_not_read_more_often(begin, calls):
    run_id = begin(claude('w'))
    q = dispatcher.open_queue(run_id)
    dispatcher.operate(run_id, 'task.skip', ['t1'])
    dispatcher.operate(run_id, 'fleet.start')
    beat(run_id, 'w', ago=900)
    dispatcher.tend(run_id)
    assert dispatcher.snapshot_data(run_id)[1]['fleet'] == 'running' and calls == []


def test_workers_of_one_account_share_a_reading_across_jobs(begin, calls):
    first, second = begin(claude('a'), claude('b'), claude('c', account='token-c')), begin(claude('d'), name='usage-other')
    dispatcher.tend()
    assert sorted(calls) in (['a', 'c'], ['c', 'd'])                           # login once, token-c once
    assert {u['five_hour']['pct'] for u in [*shown(first).values(), *shown(second).values()]} == {50}


def test_a_closed_job_is_not_read(begin, calls):
    run_id = begin(claude('w'))
    dispatcher.operate(run_id, 'fleet.close')
    dispatcher.tend(run_id)
    assert calls == []


def test_a_launched_worker_reads_before_it_takes_a_task(tmp_path, monkeypatch, calls):
    """Even with an old shared usage, a launched supervisor reads again before it takes a task."""
    q = make(tmp_path, monkeypatch, name='fresh-test', tasks={'list': [{'id': 't1'}]}, assignment={'claim_settle_seconds': 0},
             runners=[{'name': 'w', 'host': 'host1', 'engine': 'shell', 'usage_cap': {'five_hour': 80}}], engine_command='true', done={})
    order = []
    probe.write_shared(probe.shared_path(q.runner('w'), q.run_id), q.run_id, {'five_hour': {'pct': 1}, 'at': iso(time.time() - 60)})
    real = Queue.next
    monkeypatch.setattr(Queue, 'next', lambda self, *a, **k: order.append('claim') or real(self, *a, **k))

    def reader(runner):
        order.append('read')
        return {'five_hour': {'pct': 79, 'resets': time.time() + 600}, 'at': iso(time.time())}
    supervisor.supervise(q, 'w', usage_reader=reader, poll_seconds=.001, max_cycles=3)
    assert order == ['read']                                                   # the new value is just below the cap, so nothing is taken
    assert q.view()[0]['state'] == 'pending'


# ---- reload requests ----

@pytest.mark.parametrize('value, old', [
    ({}, False), ({'read_at': 1000}, False), ({'read_at': -900}, True), ({'read_at': 1000, 'error': 'x'}, True),
    ({'read_at': 1000, 'five_hour': {'resets': 1500}}, True), ({'read_at': 1000, 'windows': {'five_hour': {'resets_at': iso(1500)}}}, True),
    ({'read_at': 1000, 'windows': {'five_hour': {'resets_at': iso(9000)}, 'seven_day_overage_included': {'resets_at': iso(500)}}}, False),   # a window that does not come back on a new read
    ({'read_at': 1000, 'seven_day': {'resets': 9000}}, False),
])
def test_outdated_follows_what_the_page_shows(value, old):
    value = value | ({'read_at': iso(value['read_at'])} if 'read_at' in value else {})
    assert usage.outdated(value, 2000) is old


def test_one_request_reads_every_outdated_worker_of_every_pc(begin, calls, tmp_path, monkeypatch):
    run_id = begin(claude('a1'), claude('a2', account='token-2'), claude('a3', account='token-3'), claude('b1', host='pc-b'), {'name': 's', 'host': 'pc-c', 'engine': 'shell'})
    for name, ago in (('a1', 3600), ('a2', 7200), ('a3', 60)):
        beat(run_id, name, ago)
    use(monkeypatch, tmp_path, 'pc-b')
    beat(run_id, 'b1')
    use(monkeypatch, tmp_path, 'pc-a')
    assert ask(run_id)['state'] == 'accepted' and row(run_id)['waiting'] == ['pc-a', 'pc-b']   # a machine with only shell workers is not waited for
    dispatcher.tend_now([run_id])
    assert sorted(calls) == ['a1', 'a2']                                       # only the two with old values
    assert (row(run_id)['state'], row(run_id)['waiting'], row(run_id)['result']) == ('accepted', ['pc-b'], msg('msg.op.reading_usage', hosts='pc-b'))
    use(monkeypatch, tmp_path, 'pc-b')
    dispatcher.tend(run_id)
    done = row(run_id)
    assert done['state'] == 'applied' and done['result'] == msg('msg.op.results', first=msg('msg.usage.read', count=2, host='pc-a'), rest=msg('msg.usage.read', count=1, host='pc-b')) and done['closed_at']
    assert i18n.render(done['result']) == 'Read the usage of 2 workers on pc-a. Read the usage of 1 worker on pc-b'    # every machine's answer
    assert {name: u['five_hour']['pct'] for name, u in shown(run_id).items() if name != 's'} == {'a1': 50, 'a2': 50, 'a3': 10, 'b1': 50}
    dispatcher.tend(run_id)
    assert sorted(calls) == ['a1', 'a2', 'b1']                                 # a finished request is not read again


def test_a_reading_that_fails_closes_the_request_with_the_reason(begin, calls):
    run_id = begin(claude('a1'), claude('a2', account='token-2'))
    beat(run_id, 'a1')
    beat(run_id, 'a2')
    calls.reasons = {'a2': 'login required'}
    ask(run_id)
    dispatcher.tend_now([run_id])
    assert row(run_id)['state'] == 'failed' and row(run_id)['result'] == msg('msg.usage.failed', workers=msg('msg.usage.failed_worker', name='a2', reason='login required'))
    assert i18n.render(row(run_id)['result']) == 'Could not read the usage of: a2 (login required)'
    assert shown(run_id)['a1']['five_hour']['pct'] == 50 and shown(run_id)['a2']['error'] == 'login required'
    assert shown(run_id)['a2']['five_hour']['pct'] == 10                       # the previous value stays
    calls.reasons = {}
    ask(run_id, 'op-usage-00002')                                              # a worker that could not be read can be read again
    dispatcher.tend_now([run_id])
    assert row(run_id, 'op-usage-00002')['state'] == 'applied' and shown(run_id)['a2']['error'] == '' and sorted(calls) == ['a1', 'a2', 'a2']


def test_request_ends_when_there_is_nothing_to_read(begin, calls):
    run_id = begin(claude('w'))
    beat(run_id, 'w', ago=10)
    ask(run_id)
    dispatcher.tend_now([run_id])
    assert row(run_id)['result'] == msg('msg.usage.none_outdated', host='pc-a') and calls == []
    beat(run_id, 'w')
    ask(run_id, 'op-usage-00002')
    dispatcher.operate(run_id, 'worker.release', ['w'])                        # released before it was read
    assert row(run_id, 'op-usage-00002')['state'] == 'applied' and calls == []
    assert ask(run_id, 'op-usage-00003')['state'] == 'rejected'
    closed = begin(claude('w'), name='usage-closed')
    dispatcher.operate(closed, 'fleet.close')
    assert ask(closed)['state'] == 'rejected'


def test_fleet_refresh_reads_every_worker_and_waits_for_every_machine(begin, calls, monkeypatch, tmp_path):
    shell = {'name': 's', 'host': 'pc-b', 'engine': 'shell'}
    run_id = begin(claude('a1'), claude('a2', account='token-2'), shell)
    beat(run_id, 'a1', ago=10)                                                 # not old: usage.refresh would leave them
    beat(run_id, 'a2', ago=10)
    calls.reasons = {'a2': 'login required'}
    done = dispatcher.operate(run_id, 'fleet.refresh')['ops'][0]
    assert sorted(calls) == ['a1', 'a2'] and shown(run_id)['a1']['five_hour']['pct'] == 50
    assert done['state'] == 'accepted' and row(run_id, done['id'])['result'] == msg('msg.op.waiting_hosts', hosts='pc-b')
    assert dispatcher.snapshot_data(run_id)[1]['fleet'] == 'idle'              # it starts and stops nothing
    use(monkeypatch, tmp_path, 'pc-b')
    dispatcher.tend(run_id)                                                    # a machine whose workers have no usage answers too
    last = row(run_id, done['id'])
    assert last['state'] == 'applied' and 'a2 (login required)' in i18n.render(last['result']) and 'pc-b' in i18n.render(last['result'])
    with pytest.raises(ValueError):
        dispatcher.operate(run_id, 'fleet.refresh', ['a1'])
    dispatcher.operate(run_id, 'fleet.close')
    assert dispatcher.operate(run_id, 'fleet.refresh')['ops'][0]['state'] == 'rejected'


def test_fleet_refresh_updates_the_page_even_when_nothing_changed(begin, calls):
    run_id = begin({'name': 's', 'host': 'pc-a', 'engine': 'shell'})
    page.register_page('page-1', owner='u_owner', add=[run_id])
    db = Artifact()
    db.apply('page-1')
    before = db.status(run_id)['generated']
    item = {'run': run_id, 'kind': 'fleet.refresh', 'target': '', 'args': {}, 'text': '', 'at': iso(time.time())}
    db.apply('page-1', {'u_owner': {'op-owner-0001': item}})
    db.apply('page-1')
    after = db.status(run_id)
    assert db.data('status/u_owner')['op-owner-0001']['state'] == 'applied'
    assert after['generated'] > before and 'op-owner-0001' in after['applied']


def test_accepting_does_not_wait_for_the_reading(begin, calls, monkeypatch):
    run_id = begin(claude('w'))
    beat(run_id, 'w')
    ask(run_id)
    started = []
    monkeypatch.setenv('AGENT_FLEET_USAGE_REFRESH', 'spawn')
    monkeypatch.setattr(usage.subprocess, 'Popen', lambda args, **more: started.append((args, more['start_new_session'])))
    dispatcher.tend_now([run_id])
    assert calls == [] and row(run_id)['state'] == 'accepted'
    [(args, detached)] = started
    assert args[-2:] == ['usage', run_id] and detached
    assert dispatcher.main(['usage', run_id]) == 0 and row(run_id)['state'] == 'applied'


def test_two_processes_do_not_read_the_same_request_twice(begin, calls):
    run_id = begin(claude('w'))
    beat(run_id, 'w')
    ask(run_id)
    calls.seconds = .5
    first = threading.Thread(target=lambda: usage.refresh(dispatcher.open_queue(run_id)))
    first.start()
    time.sleep(.2)
    assert usage.refresh(dispatcher.open_queue(run_id)) == []
    first.join(10)
    assert calls == ['w'] and row(run_id)['state'] == 'applied'


def test_running_worker_takes_the_new_reading_from_the_shared_file(begin, calls, monkeypatch):
    """Only the supervisor writes the heartbeat of a running worker. The reload writes the shared file and waits for it to be taken in."""
    run_id = begin(claude('w'))
    beat(run_id, 'w')
    monkeypatch.setattr(supervisor, 'running_here', lambda q, name: True)
    ask(run_id)

    def adopt():                                                               # stands in for the supervisor
        q = dispatcher.open_queue(run_id)
        path = probe.shared_path(q.runner('w'), run_id)
        while not probe.read_shared(path):
            time.sleep(.05)
        shared = probe.read_shared(path)
        snapshot = supervisor._snapshot(q.runner('w'), shared['usage'], '', read=(shared['read_at'], shared['error']))
        q.ledger.heartbeat('w', {'alive': True, 'usage': snapshot, 'hold': '', 'running': {}})
    helper = threading.Thread(target=adopt)
    helper.start()
    dispatcher.tend_now([run_id])
    helper.join(10)
    assert row(run_id)['state'] == 'applied' and shown(run_id)['w']['five_hour']['pct'] == 50
    assert len([1 for b in dispatcher.open_queue(run_id).ledger.heartbeats().values() if b['data']['alive']]) == 1


def test_supervisor_adopts_a_newer_shared_reading_and_beats_at_once(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, name='adopt-test', tasks={'list': [{'id': 't1'}]}, assignment={'claim_settle_seconds': 0},
             runners=[{'name': 'w', 'host': 'host1', 'engine': 'shell', 'usage_cap': {'five_hour': 50}}], engine_command='true', done={})
    path, reads, seen = probe.shared_path(q.runner('w'), q.run_id), [], []
    old = {'five_hour': {'pct': 60, 'resets': time.time() + 600}, 'at': iso(time.time())}

    def reader(runner):
        reads.append(1)
        return old
    real = q.ledger.heartbeat

    def heartbeat(name, data):
        seen.append(data['usage']['five_hour']['pct'])
        if len(seen) == 1:
            probe.write_shared(path, 'other', old | {'five_hour': {'pct': 61, 'resets': time.time() + 600}}, '', time.time() + 1)
        return real(name, data)
    monkeypatch.setattr(q.ledger, 'heartbeat', heartbeat)
    supervisor.supervise(q, 'w', usage_reader=reader, usage_every=3600, near_usage_every=3600, poll_seconds=.001, max_cycles=6)
    assert reads == [1] and seen[:2] == [60, 61] and seen.count(61) <= 2        # one that took it in, and one at the end


def test_page_request_reaches_the_workers_and_the_reply_comes_back(begin, calls):
    run_id = begin(claude('w'))
    beat(run_id, 'w')
    page.register_page('page-1', owner='u_owner', add=[run_id])
    db = Artifact()
    db.apply('page-1')
    item = {'run': run_id, 'kind': 'usage.refresh', 'target': '', 'args': {}, 'text': '', 'at': iso(time.time())}
    db.apply('page-1', {'u_guest': {'op-guest-0001': item}})
    assert calls == [] and db.data('status/u_guest')['op-guest-0001']['state'] == 'rejected'       # the same permission as other requests
    db.apply('page-1', {'u_owner': {'op-owner-0001': item}})
    db.apply('page-1')
    assert db.data('status/u_owner')['op-owner-0001']['state'] == 'applied' and db.status(run_id)['runners'][0]['usage']['five_hour']['pct'] == 50
    text = json.dumps(item | {'id': 'op-paste-0001', 'slug': 'page-1', 'viewer': 'u_owner'}, ensure_ascii=False)
    beat(run_id, 'w')
    page.paste('page-1', text)                                                 # the same for pasted text
    assert row(run_id, 'op-paste-0001')['state'] == 'applied' and len(calls) == 2


# ---- the ceiling of the machine's owner ----

def test_the_machine_puts_a_ceiling_on_its_workers_that_the_ledger_cannot_raise(tmp_path, monkeypatch, capsys):
    """The stricter of what the run asks and what this machine allows, per window; scopes: account, then engine, then default."""
    from agent_fleet import config, dispatcher, engines, ops, status, supervisor, usagelib
    from helpers import make
    q = make(tmp_path, monkeypatch, runners=[{'name': 'r1', 'host': 'host1', 'engine': 'shell', 'usage_cap': {'five_hour': 90, 'seven_day': 70}},
                                             {'name': 'r2', 'host': 'host2', 'engine': 'shell'}])
    r1 = lambda: dispatcher.open_queue(q.run_id).runner('r1')
    assert engines.effective_caps(r1()) == (90., 70.) and engines.machine_cap(r1()) == 'none'
    assert dispatcher.main(['config', 'set', 'usage_cap', '{five_hour: 80, seven_day: 95}']) == 0
    assert engines.effective_caps(r1()) == (80., 70.)                                   # each window: the lower one
    snapshot = supervisor._snapshot(r1(), {'five_hour': {'pct': 85}, 'seven_day': {'pct': 10}}, '')
    assert snapshot['five_hour']['cap'] == 80. and snapshot['cap_local'] == {'five_hour': 80, 'seven_day': 95} and supervisor._limited(snapshot)
    done = dispatcher.operate(q.run_id, 'worker.set', ['r1', 'usage_cap=none'])['ops'][0]   # a request in the ledger lifts only the run's own cap
    assert done['state'] == 'applied' and r1()['usage_cap'] == 'none'
    assert engines.effective_caps(r1()) == (80., 95.) and engines.cap_active(r1())
    rows = {r['name']: r for r in status.build_status(dispatcher.open_queue(q.run_id))['runners']}
    assert rows['r1']['usage_cap'] == 'none' and rows['r1']['usage_cap_local'] == {'five_hour': 80, 'seven_day': 95}
    assert rows['r2']['usage_cap_local'] == 'none'                                      # another machine: what it last reported
    capsys.readouterr()
    assert dispatcher.main(['doctor']) in (0, 1)
    found = {c['check']: c for c in json.loads(capsys.readouterr().out)['checks']}
    assert found['usage_cap']['ok'] and '"five_hour": 80' in found['usage_cap']['detail']
    assert dispatcher.main(['config', 'show']) == 0 and json.loads(capsys.readouterr().out)['settings']['usage_cap'] == {'five_hour': 80, 'seven_day': 95}
    # by scope
    scoped = {'default': {'five_hour': 80}, 'engines': {'shell': {'five_hour': 60}}, 'accounts': {'work': 'none'}}
    assert dispatcher.main(['config', 'set', 'usage_cap', json.dumps(scoped)]) == 0
    assert engines.effective_caps(r1()) == (60., 100.) and engines.effective_caps(r1() | {'account': 'work'}) == (100., 100.)
    assert usagelib.local_cap(scoped, {'engine': 'other'}) == {'five_hour': 80} and not engines.cap_active(r1() | {'account': 'work'})
    assert dispatcher.main(['config', 'set', 'usage_cap.engines.shell', '{five_hour: 50}']) == 0 and engines.effective_caps(r1())[0] == 50.
    assert dispatcher.main(['config', 'set', 'usage_cap.default', 'weekly-spread']) == 0
    for key, value in (('usage_cap', '{five_hour: 120}'), ('usage_cap', 'lots'), ('usage_cap', '{default: 80, other: 1}'),
                       ('usage_cap.five_hour', '80'), ('usage_cap.engines', '{shell: 300}'), ('usage_cap.accounts.work', '[1]')):
        assert dispatcher.main(['config', 'set', key, value]) == 1, (key, value)
    assert 'usage_cap is the ceiling' in capsys.readouterr().err
    assert dispatcher.main(['config', 'unset', 'usage_cap']) == 0 and engines.effective_caps(r1()) == (100., 100.) and not engines.cap_active(r1())
    config.set_value('engines', {})                                                     # a setting written by hand that is no cap stops the worker
    with config._editing() as data:
        data['usage_cap'] = {'five_hour': 'plenty'}
    with pytest.raises(ValueError, match='usage_cap'):
        supervisor.selfcheck(dispatcher.open_queue(q.run_id), 'r1')
