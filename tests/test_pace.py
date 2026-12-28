"""Classification of changes (changes.py) and the decision to wait (pace.py). Both answer from the values passed alone."""
import time

import pytest

from helpers import setup_env  # noqa: F401 (loads agent_fleet)
from agent_fleet import changes, pace
from agent_fleet.status import public_status

NOW = 1_000_000


def facts(**more):
    """An updater with no activity, and nothing happened since it started."""
    return pace.Facts(**{'now': NOW, 'polled_at': NOW - 100, 'event_at': NOW - 1000, 'human_at': NOW - 1000} | more)


@pytest.mark.parametrize('fields, todo, why', [
    ({}, 'end', []),
    ({'garbage': True}, 'write', ['delete old assets']),
    ({'event_at': NOW - 299}, 'wait', []),
    ({'event_at': NOW - 299, 'garbage': True}, 'wait', []),
    ({'event_at': NOW - 300}, 'end', []),
    ({'human_at': NOW - 599}, 'wait', []),
    ({'human_at': NOW - 600}, 'end', []),
    ({'poked': True}, 'write', ['poked']),
    ({'events': ('the status changed',)}, 'write', ['the status changed']),
    ({'polled_at': 0}, 'write', ['check for requests']),                            # right after start, requests are always read
    ({'active': True, 'polled_at': NOW - 299}, 'wait', []),                         # running with no recent action: requests are read every 5 minutes
    ({'active': True, 'polled_at': NOW - 300}, 'write', ['check for requests']),
    ({'active': True, 'polled_at': NOW - 59, 'human_at': NOW - 100}, 'wait', []),    # every minute after an action
    ({'active': True, 'polled_at': NOW - 60, 'human_at': NOW - 100}, 'write', ['check for requests']),
    ({'polled_at': NOW - 299, 'human_at': NOW - 100}, 'wait', []),                   # with no activity, every 5 minutes even after an action
    ({'engaged': True, 'polled_at': NOW - 60, 'human_at': NOW - 100}, 'write', ['check for requests']),   # the main session cannot pass on the page's calls
    ({'polled_at': NOW - 300, 'human_at': NOW - 100}, 'write', ['check for requests']),
    ({'polled_at': NOW - 119}, 'end', []),                                          # requests are read once more before ending
    ({'polled_at': NOW - 120}, 'write', ['check for requests before ending']),
    ({'active': True, 'polled_at': NOW - 1, 'loose': ('usage',)}, 'write', ['usage']),
])
def test_decision_table(fields, todo, why):
    assert pace.decide(facts(**fields)) == (todo, why)


def test_limits_come_from_the_environment(monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_PAGE_QUIET', '10')
    monkeypatch.setenv('AGENT_FLEET_PAGE_WARM', '20')
    assert pace.decide(facts(event_at=NOW - 11, human_at=NOW - 21)) == ('end', [])
    assert pace.decide(facts(event_at=NOW - 9, human_at=NOW - 21))[0] == pace.decide(facts(event_at=NOW - 11, human_at=NOW - 19))[0] == 'wait'


@pytest.mark.parametrize('active, ledger_ago, scan_ago, took, watching, due', [
    (True, 9000, 10, 1, False, True),         # there is activity
    (False, 9000, 10, 1, False, False),       # no activity
    (False, 299, 10, 1, False, True),         # a while after the ledger changed (waiting for outputs of other machines to sync)
    (False, 9000, 9100, 1, False, True),      # no scan since the ledger changed
    (False, 9000, 8990, 60, False, True),     # a scan started before the change does not count as one after it
    (False, 9000, 10, 1, True, True),         # a person is viewing an opened file
])
def test_folders_are_scanned_only_while_something_can_change(active, ledger_ago, scan_ago, took, watching, due):
    assert pace.scan_due(NOW, active, NOW - ledger_ago, NOW - scan_ago, took, watching) is due


def runner(pct=10.1, cap=90, generated='t0', cost=1, **more):
    usage = {'five_hour': {'pct': pct, 'resets': generated, 'cap': cap}, 'at': generated, 'read_at': generated,
             'windows': {'five_hour': {'used_percent': pct, 'cap': cap, 'observed_at': generated}}} | more.pop('usage', {})
    return {'name': 'w', 'last_seen': generated, 'stopped': False, 'engine': 'sidecar', 'account': 'token-a', 'cost_usd': cost, 'hold': '', 'usage': usage} | more


def public(generated='t0', cost=1, state='running', **more):
    task = {'id': 'a', 'state': state, 'cost_usd': cost, 'tokens': cost, 'claim': 'c', 'session': 's'}
    return public_status({'engines': [{'name': 'sidecar', 'fields': [{'key': 'account'}]}], 'generated': generated, 'job': {'name': 'x'}, 'tasks': [task], 'events': [], 'ops': [], 'conflicts': [], 'fleet': 'running',
                          'totals': {'all': 1, 'cost_usd': cost}, 'runners': [runner(generated=generated, cost=cost, **more)]})


def test_values_that_come_along_are_not_events():
    first, later = changes.digests(public()), changes.digests(public(generated='t9', cost=2, pct=55))
    assert later['core'] == first['core'] and later['whole'] != first['whole']     # changes of time, cost and the integer part of usage
    assert public()['runners'][0]['account'] == 'token-a'


@pytest.mark.parametrize('change', [
    {'pct': 90}, {'usage': {'error': 'cannot read'}}, {'usage': {'using_extra_usage': True}}, {'usage': {'read_at': '', 'at': ''}},
    {'hold': {'t': 'msg.hold.near_cap', 'a': {}}}, {'stopped': True}, {'alive': True}, {'state': 'done'},
])
def test_changes_a_reader_acts_on_are_events(change):
    assert changes.digests(public(**change))['core'] != changes.digests(public())['core']


def test_the_same_milestones_feed_the_notice_and_the_trigger():
    data = {'tasks': [{'id': 'a', 'state': 'failed', 'host': 'pc-a'}, {'id': 'b', 'state': 'paused', 'host': 'pc-b', 'runner': 'w', 'memo': {'t': 'msg.memo.auth', 'a': {}}},
                      {'id': 'c', 'state': 'running', 'stale': True, 'host': 'pc-b'}], 'conflicts': ['x']}
    marks = changes.milestones(data)
    assert ([t['id'] for t in marks['failed']], [t['id'] for t in marks['auth']], marks['stale'], marks['conflicts'], marks['ended']) == (['a'], ['b'], ['c'], ['x'], False)
    assert changes.milestones(data, 'pc-a')['auth'] == [] and changes.milestones(data, 'pc-a')['stale'] == ['c']
    calm = changes.signature({'tasks': [{'id': t, 'state': 'running'} for t in 'abc']})
    assert changes.attention(calm, changes.signature(data)) == ['failed tasks a', 'workers that need a login check w', 'unresponsive tasks c', 'waiting to start because of a sync gap']
    over = changes.signature({'tasks': [{'id': t, 'state': 'done'} for t in 'abc']})
    assert changes.attention(calm, over) == ['no task is left to take'] and changes.attention(over, over) == []


def test_classifying_ten_thousand_tasks_is_quick():
    rows = [{'id': f't{i:05d}', 'state': 'running' if i % 3 else 'done', 'cost_usd': i, 'memo': 'x' * 40, 'vars': {'name': f'\u540d\u524d {i}'}} for i in range(10_000)]
    data = {'generated': 't', 'tasks': rows, 'runners': [runner()], 'ops': [], 'events': [], 'job': {}, 'totals': {'all': 10_000, 'cost_usd': 1}}
    begun = time.perf_counter()
    changes.digests(data)
    changes.attention(changes.signature(data), changes.signature(data))
    took = time.perf_counter() - begun
    print(f'classified 10,000 tasks: {took:.3f} seconds')
    assert took < 3
