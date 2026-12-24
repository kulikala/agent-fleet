"""Requests (ops) from the page, people and agents, and the queue with their effects laid on it."""
import json
import time

import pytest

from helpers import engines_module as engines, make as _make, ops, queue
from agent_fleet import i18n
from agent_fleet.i18n import msg


def make(tmp_path, monkeypatch, items=None, **updates):
    if items is not None:
        updates['tasks'] = {'list': items}
    return _make(tmp_path, monkeypatch, **updates)


def other(q, host='host2'):
    return queue.Queue(q.run_id, host=host)


def doc(kind, target='', op_id=None, **fields):
    op_id = op_id or f'op-{kind.replace(".", "-")}-{target or "x"}-{len(fields)}0000'
    return {'id': op_id, 'data': {'id': op_id, 'run': '', 'kind': kind, 'target': target, 'by': '\u5229\u7528\u8005', 'at': '2026-12-18T00:00:00Z', **fields}}


@pytest.mark.parametrize('data,reason', [
    ({'id': 'short', 'kind': 'fleet.start'}, 'msg.op.bad_id'),
    ({'id': 'op-00000001', 'kind': 'task.delete', 'target': 'a'}, 'msg.op.unknown_kind'),
    ({'id': 'op-00000001', 'kind': 'task.pin', 'target': 'a', 'args': {'runner': 'r1', 'host': 'host1'}}, 'msg.op.both_pins'),
    ({'id': 'op-00000001', 'kind': 'worker.set', 'target': 'r1', 'args': {'usage_cap': {'five_hour': 40}}}, 'msg.op.cap.range'),
    ({'id': 'op-00000001', 'kind': 'worker.set', 'target': 'r1', 'args': {'usage_cap': {'five_hour': 'spread'}}}, 'msg.op.cap.range'),
    ({'id': 'op-00000001', 'kind': 'worker.set', 'target': 'r1', 'args': {'concurrency': 0}}, 'msg.op.concurrency'),
    ({'id': 'op-00000001', 'kind': 'worker.set', 'target': 'r1', 'args': {'engine': 'codex'}}, 'msg.op.add.field'),
    ({'id': 'op-00000001', 'kind': 'worker.add', 'target': 'r9', 'args': {'engine': 'claude'}}, 'msg.op.add.needs'),
    ({'id': 'op-00000001', 'kind': 'task.priority', 'target': 'a', 'args': {'priority': 'high'}}, 'msg.op.priority'),
    ({'id': 'op-00000001', 'kind': 'request', 'text': ' '}, 'msg.op.no_text'),
    ({'id': 'op-00000001', 'kind': 'worker.stop'}, 'msg.op.no_target'),
])
def test_normalize_rejects_bad_shapes(data, reason):
    with pytest.raises(ops.Rejected) as caught:
        ops.normalize(data)
    assert i18n.key_of(caught.value.message) == reason
    assert str(caught.value) == i18n.render(caught.value.message) != reason
    if reason == 'msg.op.add.field':
        assert str(caught.value).endswith('field: engine')


def test_usage_cap_forms_reach_the_engine():
    assert ops.usage_cap({'five_hour': 'none', 'seven_day': 'none'}) == 'none'
    cap = ops.usage_cap({'five_hour': 85, 'seven_day': 'spread'})
    week = 7 * 86400
    reset = 1_800_000_000
    early, late = engines.caps(cap, reset - week + 3600, reset), engines.caps(cap, reset - 90000, reset)
    assert early[0] == late[0] == 85 and early[1] < late[1] <= 80
    assert engines.caps({'five_hour': 'none', 'seven_day': 60}) == (100, 60)
    assert engines.caps(cap, 1, 0) == (85, 100)   # no daily share while the reset time is unknown


def test_task_ops_change_order_pin_and_skip_without_writing_task_files(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    store = ops.Store(q)
    before = {p.name: p.read_text() for p in (tmp_path / 'tasks').glob('*.json')}
    result = store.sync([doc('task.priority', 'c', args={'priority': 5}), doc('task.pin', 'a', args={'host': 'host2'}),
                         doc('task.skip', 'b', text='\u4eca\u56de\u306f\u4e0d\u8981')])
    assert [o['state'] for o in result['outcomes']] == ['applied'] * 3
    assert {p.name: p.read_text() for p in (tmp_path / 'tasks').glob('*.json')} == before
    states = {t['id']: t for t in q.states()}
    assert states['b']['state'] == 'skipped' and states['b']['skip'] == '\u4eca\u56de\u306f\u4e0d\u8981'
    assert states['a']['pin_host'] == 'host2'
    assert q.next('r1')['id'] == 'c'
    assert q.next('r1') is None                      # a is pinned to host2, b is skipped
    assert other(q).next('r2')['id'] == 'a'
    store.sync([doc('task.unskip', 'b')])
    assert q.next('r1')['id'] == 'b'


def test_skip_result_stays_applied_after_unskip_and_completion(tmp_path, monkeypatch):
    # a task skipped, put back and completed later leaves the skip request applied (it does not turn into failed)
    q = make(tmp_path, monkeypatch, engine_command='true')
    store = ops.Store(q)
    store.sync([doc('task.skip', 'a', op_id='op-skip-a-0001')])
    store.sync([doc('task.unskip', 'a', op_id='op-unskip-a-01')])
    assert q.next('r1')['id'] == 'a'
    q.done('a', 'r1')
    rows = {r['id']: r for r in store.rows()}
    assert rows['op-skip-a-0001']['state'] == 'applied' and rows['op-unskip-a-01']['state'] == 'applied'


def test_each_op_is_taken_once_and_reports_its_state(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    store = ops.Store(q)
    docs = [doc('worker.stop', 'r1'), doc('task.pin', 'zz', args={'runner': 'r1'}), doc('comment', 'a', text='the form of this work is outdated')]
    first = store.sync(docs)
    assert [o['state'] for o in first['outcomes']] == ['accepted', 'rejected', 'accepted']
    assert i18n.key_of(first['outcomes'][1]['result']) == 'msg.op.no_task' and [a['id'] for a in first['agent']] == [docs[2]['id']]
    # passing the same request again adds nothing; a request waiting for the agent is returned until its result is written
    again = store.sync([docs[0], docs[2]])
    assert all(o['known'] for o in again['outcomes']) and len(store.accepted()) == 2 and [a['id'] for a in again['agent']] == [docs[2]['id']]
    assert store.confirm_local() == [docs[0]['id']]
    assert store.record(docs[2]['id'], 'applied', 'added a note about the form to the prompt')
    final = store.sync([docs[0], docs[2]])
    assert [(o['state'], o['result']) for o in final['outcomes']][1] == ('applied', 'added a note about the form to the prompt') and final['agent'] == []


def test_an_id_used_by_someone_else_is_rejected(tmp_path, monkeypatch):
    store = ops.Store(make(tmp_path, monkeypatch))
    mine = doc('comment', 'a', op_id='op-same-id-0001', text='first')
    store.sync([mine])
    other_doc = doc('comment', 'a', op_id='op-same-id-0001', text='second', by='someone else')
    assert i18n.key_of(store.sync([other_doc])['outcomes'][0]['result']) == 'msg.op.id_taken' and len(store.accepted()) == 1


def test_worker_ops_wait_for_the_worker_host(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    store = ops.Store(q)
    stop = doc('fleet.stop')
    store.sync([stop, doc('worker.set', 'r2', args={'concurrency': 1, 'label': '\u7d4c\u7406\u306e B'})])
    assert q.runner('r1')['stopped'] is True and q.next('r1') is None
    row = store.rows()[0]
    assert row['state'] == 'accepted' and row['waiting'] == ['host1', 'host2']
    store.confirm_local()
    assert store.rows()[0]['waiting'] == ['host2']
    remote = other(q)
    assert len(ops.Store(remote).confirm_local()) == 2 and ops.Store(remote).confirm_local() == []
    assert [r['state'] for r in store.rows()] == ['applied', 'applied']
    assert remote.runner('r2')['concurrency'] == 1 and remote.runner('r2')['label'] == '\u7d4c\u7406\u306e B'
    store.sync([doc('worker.start', 'r1')])
    assert q.runner('r1')['stopped'] is False and q.next('r1')['id'] == 'a'


def test_added_worker_joins_the_pool_and_duplicates_are_rejected(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    store = ops.Store(q)
    add = doc('worker.add', 'r3', args={'host': 'host3', 'engine': 'shell', 'concurrency': 1, 'usage_cap': {'five_hour': 90, 'seven_day': 95}})
    assert store.sync([add])['outcomes'][0]['state'] == 'accepted'
    assert store.sync([doc('worker.add', 'r3', op_id='op-second-add-0001', args={'host': 'host3', 'engine': 'shell'})])['outcomes'][0]['state'] == 'rejected'
    third = other(q, 'host3')
    assert third.runner('r3')['usage_cap'] == {'five_hour': 90, 'seven_day': 95}
    assert third.next('r3')['id'] == 'a' and third.next('r3') is None      # concurrency 1
    assert q.conflicts() == []
    assert ops.Store(third).confirm_local() == [add['id']]


def test_later_op_wins_even_when_its_clock_is_behind(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    ops.Store(q).sync([doc('worker.stop', 'r1')])
    remote = other(q)
    monkeypatch.setattr(ops, 'now', lambda: '2000-01-01T00:00:00+00:00')   # a machine whose clock is behind accepts a start after seeing the stop
    ops.Store(remote).sync([doc('worker.start', 'r1')])
    assert [o['kind'] for o in ops.Store(q).accepted()] == ['worker.stop', 'worker.start']   # ordered by logical time
    assert q.runner('r1')['stopped'] is False


def test_same_op_taken_by_two_hosts_counts_once(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    pin = doc('task.priority', 'b', args={'priority': 9})
    remote = other(q)
    remote.ledger.max_lc = 0
    # before syncing, two machines accepted the same request
    ops.Store(q).sync([pin])
    remote._append('op.accepted', data=dict(ops.Store(q).accepted()[0], host='host2'))
    accepted = ops.Store(q).accepted()
    assert len(accepted) == 1 and q.task('b')['priority'] == 9


def test_unknown_op_kind_is_left_out_of_the_effect(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    q._append('op.accepted', data={'schema': 'agent-fleet.op/2', 'id': 'op-from-newer-tool', 'kind': 'task.split', 'target': 'a'})
    assert ops.Store(q).accepted() == []
    assert q.next('r1')['id'] == 'a'


def test_retry_resets_once_and_starts_a_new_generation(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}])
    q.next('r1')
    q.set('a', 'r1', 'failed', memo='wrong form', session='s1')
    store = ops.Store(q)
    retry = doc('task.retry', 'a')
    assert store.sync([retry])['outcomes'][0] == {'id': retry['id'], 'state': 'applied', 'result': msg('msg.op.reset_pending')}
    remote = other(q)
    task = remote.next('r2')
    assert (task['gen'], task['attempt'], task['session'], task['runner']) == (1, 1, '', 'r2')
    assert store.rows()[0]['result'] == msg('msg.op.retry_started')
    remote.done('a', 'r2')
    assert {t['state'] for t in q.states()} == {'done'}      # the same request does not take effect again once done


def test_retry_is_void_when_the_task_moved_on(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}])
    q.next('r1')
    q.set('a', 'r1', 'paused')
    paused_claim = q.task('a')['claim']
    remote = other(q)
    ops.Store(remote).sync([doc('task.retry', 'a')])
    # a new event of the owner (a resume) that had not reached the accepting machine
    seen = ops.Store(q).accepted()[0]['seen']
    q._append('claim.start', task='a', gen=0, runner='r1', claim='resumed', data={'prev': paused_claim})
    assert seen['host1'] < q.events()[-1]['seq']
    assert q.task('a')['state'] == 'running' and q.task('a')['gen'] == 0
    assert ops.Store(q).rows()[0]['state'] == 'failed'


def test_retry_of_working_task_needs_a_silent_owner(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}], assignment={'claim_settle_seconds': 0, 'claim_lease_seconds': 900})
    remote = other(q)
    remote.next('r2')
    remote.ledger.heartbeat('r2', {'alive': True})
    store = ops.Store(q)
    assert i18n.key_of(store.sync([doc('task.retry', 'a')])['outcomes'][0]['result']) == 'msg.op.retry_running'
    # host2 stopped and its heartbeat no longer changes; host1 measures by how long it has kept seeing the same one
    q._seen()['hb/host2/r2'][1] = time.time() - 10000
    assert q.stale(q.task('a'))
    assert store.sync([doc('task.retry', 'a', op_id='op-retry-after-silence')])['outcomes'][0]['state'] == 'applied'
    assert q.next('r1')['gen'] == 1
    # host2, back again, learns of the next generation and is the one that stops its run
    assert remote.check_lost('r2', ['a']) == ['a']
    assert q.task('a')['runner'] == 'r1'


def test_restarted_worker_withdraws_its_open_offers(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}, {'id': 'b'}], assignment={'claim_settle_seconds': 100})
    remote = other(q)
    assert remote.next('r2') is None
    assert remote.abandon_claims('r2') == 2
    q.job['assignment']['claim_settle_seconds'] = 0
    assert q.next('r1')['id'] in {'a', 'b'}


def test_other_workers_do_not_offer_for_a_claimed_task(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, assignment={'claim_settle_seconds': 100})
    assert q.next('r1') is None and q.next('r1') is None
    offers = lambda runner: {e['task'] for e in q.events() if e['kind'] == 'claim.offer' and e['runner'] == runner}
    assert len(offers('r1')) == 2
    remote = other(q)
    assert remote.next('r2') is None
    assert offers('r2') and not offers('r2') & offers('r1')


def test_spread_keeps_priority_order(tmp_path, monkeypatch):
    items = [{'id': 'low1'}, {'id': 'low2'}, {'id': 'top', 'priority': 5}]
    q = make(tmp_path, monkeypatch, items, assignment={'claim_settle_seconds': 100}, parallel={'max_total': 4, 'default': {'shell': 1}})
    assert q.next('r1') is None
    assert [e['task'] for e in q.events() if e['kind'] == 'claim.offer'] == ['top']
    rows = q._sort([t for t in q.states() if t['id'] != 'top'])
    assert {t['id'] for t in q._spread(rows, 'r1')} == {'low1', 'low2'}


def test_paused_task_pinned_elsewhere_returns_to_the_pool(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}])
    q.next('r1')
    q.set('a', 'r1', 'paused', session='s1')
    ops.Store(q).sync([doc('task.pin', 'a', args={'runner': 'r2'})])
    assert other(q).next('r2') is None                # it continues the paused worker's work, so it cannot be taken yet
    assert q.reconcile('r1') == ['a']
    task = other(q).next('r2')
    assert task['id'] == 'a' and task['session'] == ''


def test_pasted_text_is_read_like_db_rows(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    text = f'{ops.TEXT_HEADER}\n' + json.dumps({'id': 'op-pasted-0001', 'run': q.run_id, 'kind': 'task.priority', 'target': 'b', 'args': {'priority': 3}}) + '\nthis line is not read\n'
    result = ops.Store(q).sync(ops.parse_text(text))
    assert result['outcomes'][0]['state'] == 'applied'
    assert q.next('r1')['id'] == 'b'


def test_ops_of_another_run_are_left_alone(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    foreign = doc('fleet.stop')
    foreign['data']['run'] = 'other-run'
    result = ops.Store(q).sync([foreign])
    assert i18n.key_of(result['outcomes'][0]['result']) == 'msg.op.other_run' and ops.Store(q).accepted() == []


def test_close_stops_every_worker(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    ops.Store(q).sync([doc('fleet.start'), doc('fleet.close')])
    assert q.overlay()['closed'] and q.runner('r1')['stopped'] is True and q.next('r1') is None


def test_broken_rows_are_rejected_one_by_one(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    broken = [{'id': 'op-broken-0001', 'data': {'kind': []}},
              {'id': '../outside/doc', 'data': {'kind': 'fleet.start'}},
              {'id': 'op-broken-0003', 'data': {'id': 'op-another-0003', 'kind': 'fleet.start'}},
              {'id': 'op-broken-0004', 'data': {'kind': 'worker.add', 'target': 'r9', 'args': {'host': 'host1', 'engine': []}}},
              'not a row', doc('task.priority', 'b', args={'priority': 3})]
    result = ops.Store(q).sync(broken)
    assert [o['state'] for o in result['outcomes']] == ['rejected'] * 4 + ['applied']
    assert q.next('r1')['id'] == 'b'                            # the request after the broken rows is accepted


def test_worker_names_with_search_symbols_or_long_names_are_rejected(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    result = ops.Store(q).sync([doc('worker.add', 'r[1]', args={'host': 'host1', 'engine': 'shell'}),
                                doc('worker.add', 'x' * 300, op_id='op-long-name-0001', args={'host': 'host1', 'engine': 'shell'})])
    assert [o['state'] for o in result['outcomes']] == ['rejected'] * 2


def test_incomplete_stored_op_is_left_out_instead_of_crashing(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    q._append('op.accepted', data={'id': 'op-incomplete-0001', 'kind': 'task.priority', 'target': 'b', 'args': {}})
    assert ops.Store(q).accepted() == [] and q.next('r1')['id'] == 'a'


def test_worker_added_and_started_in_one_sync(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    result = ops.Store(q).sync([doc('worker.add', 'r3', args={'host': 'host1', 'engine': 'shell'}), doc('worker.start', 'r3')])
    assert 'rejected' not in {o['state'] for o in result['outcomes']} and q.runner('r3')['stopped'] is False


def test_closed_run_is_not_reopened(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    store = ops.Store(q)
    store.sync([doc('fleet.close')])
    result = store.sync([doc('fleet.start'), doc('task.priority', 'b', args={'priority': 3})])
    assert [o['state'] for o in result['outcomes']] == ['rejected'] * 2 and q.overlay()['closed'] and q.next('r1') is None
    assert ops.fold([{'kind': 'fleet.close'}, {'kind': 'fleet.start'}], ['r1'])['closed']





def test_gen_is_available_to_completion_checks(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    assert q.render({'id': 'a', 'gen': 2}, 'out/{task_id}/{gen}/result.txt') == 'out/a/2/result.txt'


def test_rerun_adds_a_branch_task_with_the_same_content(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a', 'vars': {'k': 'v'}, 'priority': 1}, {'id': 'b'}])
    q.next('r1')
    q.complete = lambda task: True
    q.done('a', 'r1')
    store = ops.Store(q)
    rerun = doc('task.rerun', 'a', args={'id': 'a-2', 'priority': 5, 'pin_runner': 'r1'})
    assert store.sync([rerun])['outcomes'][0]['state'] == 'applied'
    states = {t['id']: t for t in q.states()}
    assert [t['id'] for t in q.states()] == ['a', 'a-2', 'b']        # placed next to the original task
    assert states['a']['state'] == 'done'                            # the original stays done
    new = states['a-2']
    assert (new['state'], new['vars'], new['priority'], new['pin_runner'], new['origin'], new['rerun_op']) == ('pending', {'k': 'v'}, 5, 'r1', 'a', rerun['id'])
    assert q.out_dir(new) != q.out_dir(states['a'])                  # the output goes to the place of the new ID
    assert store.rows()[0]['state'] == 'applied' and store.rows()[0]['result'] == msg('msg.op.rerun_added', id='a-2')
    # another machine sees the same tasks; accepting the same request twice still makes one task
    remote = other(q)
    assert [t['id'] for t in remote.states()] == ['a', 'a-2', 'b']
    ops.Store(remote).sync([rerun])
    assert [t['id'] for t in remote.states()] == ['a', 'a-2', 'b']
    # re-running a numbered task keeps counting from the original ID
    assert ops.Store(q).sync([doc('task.rerun', 'a-2', op_id='op-rerun-second', args={'id': 'a-3'})])['outcomes'][0]['result'] == msg('msg.op.rerun_not_done')


def test_rerun_is_checked(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, [{'id': 'a'}, {'id': 'b'}])
    q.next('r1')
    q.complete = lambda task: True
    q.done('a', 'r1')
    store = ops.Store(q)
    count = []

    def result(target='a', **args):
        count.append(1)
        return store.sync([doc('task.rerun', target, op_id=f'op-rerun-{len(count):04d}', args=args)])['outcomes'][0]
    assert result(id='zz')['result'] == msg('msg.op.rerun_id_form', root='a')
    assert result(id='b-2')['result'] == msg('msg.op.rerun_id_form', root='a')
    assert result('b', id='b-2')['result'] == msg('msg.op.rerun_not_done')
    assert result(id='a-2', pin_runner='nobody')['result'] == msg('msg.op.pin_runner', name='nobody')
    assert store.sync([doc('task.retry', 'a')])['outcomes'][0]['result'] == msg('msg.op.retry_done')
    assert result(id='a-2')['state'] == 'applied'
    assert result(id='a-2')['result'] == msg('msg.op.rerun_id_taken', id='a-2')


def test_fleet_start_leaves_a_worker_that_was_stopped_on_its_own(tmp_path, monkeypatch):
    """worker.stop holds until worker.start; fleet.stop and fleet.start move the other workers."""
    from agent_fleet import dispatcher, status
    q = make(tmp_path, monkeypatch, runners=[{'name': 'r1', 'host': 'host1', 'engine': 'shell'}, {'name': 'r2', 'host': 'host1', 'engine': 'shell'}])
    state = lambda: {r['name']: (r['stopped'], r['stopped_by']) for r in status.build_status(dispatcher.open_queue(q.run_id))['runners']}
    assert state() == {'r1': (None, ''), 'r2': (None, '')}
    dispatcher.operate(q.run_id, 'fleet.start')
    dispatcher.operate(q.run_id, 'worker.stop', ['r1'])
    assert state() == {'r1': (True, 'worker'), 'r2': (False, '')}
    dispatcher.operate(q.run_id, 'fleet.stop')
    assert state() == {'r1': (True, 'worker'), 'r2': (True, 'fleet')}
    dispatcher.operate(q.run_id, 'fleet.start')
    assert state() == {'r1': (True, 'worker'), 'r2': (False, '')}                          # r1 waits for its own start
    dispatcher.operate(q.run_id, 'worker.start', ['r1'])
    assert state() == {'r1': (False, ''), 'r2': (False, '')}


def test_an_added_worker_without_concurrency_gets_the_default_of_its_engine(tmp_path, monkeypatch):
    from agent_fleet import dispatcher, engines
    q = make(tmp_path, monkeypatch, parallel={'max_total': 8})          # no default per engine in the job definition
    monkeypatch.setattr(engines.registry.get('shell'), 'default_concurrency', 3)
    assert 'concurrency' not in ops.normalize({'id': 'op-00000001', 'kind': 'worker.add', 'target': 'r9', 'args': {'host': 'host1', 'engine': 'shell'}})['args']
    assert dispatcher.operate(q.run_id, 'worker.add', ['r9', 'host=host1', 'engine=shell'])['ops'][0]['state'] == 'applied'
    assert dispatcher.operate(q.run_id, 'worker.add', ['r8', 'host=host1', 'engine=shell', 'concurrency=2'])['ops'][0]['state'] == 'applied'
    fresh = dispatcher.open_queue(q.run_id)
    assert fresh.runner('r9')['concurrency'] == 3 and fresh.runner('r8')['concurrency'] == 2
    with pytest.raises(ops.Rejected):
        ops.normalize({'id': 'op-00000001', 'kind': 'worker.add', 'target': 'r7', 'args': {'host': 'host1', 'engine': 'shell', 'concurrency': 0}})
