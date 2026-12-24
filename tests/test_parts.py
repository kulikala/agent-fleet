"""Split the status into parts and send only the changed ones to the page: how parts are cut, more parts than one round can send, failures midway, changing divisions, deleting assets."""
import json

import pytest

from helpers import Artifact, join_parts, page_waits
from agent_fleet import dispatcher, live, page, parts
from agent_fleet.i18n import t
from test_dispatcher import begin, run  # noqa: F401  (run is a test fixture)
from test_page import OWNER, PAGE, monkey_idle


def task(i, state='pending', **fields):
    return {'id': f't-{i:05d}', 'state': state, 'gen': 0, 'step': '', 'vars': {'title': f'\u8cc7\u6599 {i}\n2 \u884c\u76ee'}, **fields}


def event(i):
    return {'at': f'{i:08d}', 'runner': 'w-a', 'host': 'pc-a', 'what': 'task.started', 'task': f't-{i % 100:05d}', 'text': ''}


class Work:
    """Stands in for the ledger. Tasks and events are changed directly and sent to the page."""

    def __init__(self, run_id, monkeypatch):
        self.id, self.tasks, self.events, self.db = run_id, [], [], Artifact()
        read = dispatcher.snapshot_data

        def snapshot_data(run_id, q=None):
            q, data = read(run_id, q)
            return q, data | {'tasks': list(self.tasks), 'events': list(self.events)} if run_id == self.id else data
        monkeypatch.setattr(dispatcher, 'snapshot_data', snapshot_data)

    def fill(self, tasks, events=0):
        self.tasks, self.events = [task(i) for i in range(tasks)], [event(i) for i in range(events)]
        return self

    def ref(self):
        return self.db.data(f'runs/{self.id}')

    def check(self):
        shown = self.db.status(self.id)
        assert [t['id'] for t in shown['tasks']] == [t['id'] for t in self.tasks]
        assert [(t['state'], t['step']) for t in shown['tasks']] == [(t['state'], t['step']) for t in self.tasks]
        assert shown['events'] == self.events and shown['job']['run_id'] == self.id

    def settle(self):
        """Run rounds until everything has reached the page. Returns the number of files uploaded and the references written."""
        sent, ops = [], []
        for _ in range(60):
            out = self.db.round(PAGE)
            sent.append(len(out.get('upload', [])))
            ops += [op for op in out['ops'] if op['path'].startswith('runs/')]
            if out.get('why') == [t('cli.page.why.unchanged')]:
                self.check()
                return [n for n in sent if n], ops
        raise AssertionError('writing did not finish')


@pytest.fixture
def work(run, monkeypatch):
    page_waits(monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_PAGE_LOOSE_GAP', '3600')
    run_id = begin(run)
    page.register_page(PAGE, owner=OWNER, add=[run_id])
    return Work(run_id, monkeypatch)


def test_event_ranges_cover_the_finished_part_and_only_the_end_moves():
    before = []
    for count in range(0, 60_000, parts.EVENTS):
        ranges = parts.event_ranges(count)
        assert [s for s, _ in ranges] == [0, *(e for _, e in ranges)][:len(ranges)] and (ranges[-1][1] if ranges else 0) == count
        assert len(ranges) <= 12 and count - sum(e - s for s, e in ranges if (s, e) in before) <= parts.EVENTS * parts.EVENT_RUN
        before = ranges
    assert parts.event_ranges(60_199) == parts.event_ranges(60_000)


@pytest.mark.parametrize('count', [0, 1, 49, 51, 3200, 3201, 10_000])
def test_parts_make_the_same_status(count):
    public = {'generated': 't', 'runners': [], 'job': {'name': 'x'}, 'tasks': [task(i) for i in range(count)], 'events': [event(i) for i in range(count * 6)]}
    texts = parts.cut(public, lambda name: None)
    assert join_parts({k: json.loads(v) for k, v in texts.items()}) == public
    assert len(texts) <= 2 + parts.TASK_PARTS + 12 and list(texts)[-1] == 'base'


def test_one_change_sends_one_part_and_many_changes_send_only_their_parts(work):
    work.fill(2000, 1000).settle()
    first = dict(work.ref()['parts'])
    work.tasks[700] = task(700, 'running', step='\u8aad\u3093\u3067\u3044\u308b')
    work.events.append(event(1000))
    uploads, ops = work.settle()
    assert uploads == [1] and ops[0]['op'] == 'merge' and set(ops[0]['data']) == {'rev', 'parts'} and set(ops[0]['data']['parts']) == {'base'}
    for i in range(750, 850):
        work.tasks[i] = task(i, 'done')
    uploads, ops = work.settle()                                         # the changed rows exceeded the limit of base
    assert uploads == [3] and set(ops[0]['data']['parts']) == {'t15', 't16', 'base'}
    assert {n: a for n, a in work.ref()['parts'].items() if n not in ('t15', 't16', 'base')} == {n: a for n, a in first.items() if n not in ('t15', 't16', 'base')}
    work.events += [event(i) for i in range(1001, 1210)]
    uploads, ops = work.settle()
    assert set(ops[0]['data']['parts']) == {'e4', 'base'}                # finished ranges of events do not change


def test_a_small_work_sends_only_the_base_after_the_first_round(work):
    work.fill(20, 30)
    assert work.settle()[0] == [3]
    for i in range(20):
        work.tasks[i] = task(i, 'done')
        work.events.append(event(30 + i))
        assert work.settle()[0] == [1]


def test_more_parts_than_one_round_can_send_are_written_at_once(work):
    work.fill(3000, 1000)
    out = work.db.round(PAGE)
    assert len(out['upload']) == live.MAX_UPLOADS and out['ops'] == [] and work.ref() is None
    work.tasks[5] = task(5, 'running')                                   # a change while sending goes out with the next status, after writing is done
    out = work.db.round(PAGE)
    assert out['why'] == [t('cli.live.why.continue')] and out['ops'] == []
    shown = work.db.round(PAGE)
    assert len(shown['ops']) == 1 and work.db.status(work.id)['tasks'][5]['state'] == 'pending'
    assert work.settle()[0] == [1]


def test_a_failed_round_resumes_without_sending_the_same_file_again(work):
    work.fill(3000, 1000)
    db = work.db
    first = db.next(PAGE)
    page.plan_round(PAGE)                                                # upload_asset failed
    db.ok = ''
    again = db.next(PAGE)
    assert [f['key'] for f in again['upload']] == [f['key'] for f in first['upload']]
    page.plan_round(PAGE, db.upload(again))                              # the updater stopped without confirming
    db.ok, db.started = '', False
    seen = {f['key'] for f in again['upload']}
    while True:
        out = db.next(PAGE)
        assert not seen & {f['key'] for f in out['upload']}
        seen |= {f['key'] for f in out['upload']}
        planned = page.plan_round(PAGE, db.upload(out))
        if planned['ops']:
            break
        db.ok = planned['plan']
    db.ok = ''                                                           # db_write was refused
    again = db.round(PAGE)
    assert again['upload'] == [] and again['write'] and again['ops'] == planned['ops']
    work.check()
    monkey_idle(PAGE)
    db.apply(PAGE)
    assert set(db.assets) == set(work.ref()['parts'].values())


def test_an_abandoned_status_is_replaced_by_the_present_one(work, monkeypatch):
    work.fill(3000)
    work.db.round(PAGE)
    work.tasks[2999] = task(2999, 'done')
    monkeypatch.setattr(live, 'AIM_SECONDS', -1)
    out = work.db.next(PAGE)
    monkeypatch.setattr(live, 'AIM_SECONDS', 600)
    work.db.ok = ''
    assert out['why'] == [t('cli.live.why.changed')] and sum(work.settle()[0]) == 38   # the 25 already uploaded are used
    monkey_idle(PAGE)
    work.db.apply(PAGE)
    assert set(work.db.assets) == set(work.ref()['parts'].values())


def test_added_tasks_change_the_division_and_removed_ones_leave_no_reference(work):
    work.fill(3200).settle()
    assert len([n for n in work.ref()['parts'] if n[0] == 't']) == 64
    work.tasks.append(task(3200))
    uploads, ops = work.settle()
    assert sum(uploads) == 33 and ops[0]['op'] == 'merge'                # 32 parts of 100 each, and base; the entries of leftover parts are removed
    assert ops[0]['data']['parts']['t40'] == {'__delete__': True} and len([n for n in work.ref()['parts'] if n[0] == 't']) == 32
    work.tasks += [task(i) for i in range(3201, 3230)]
    assert work.settle()[0] == [1]                                       # rows added at the end go into base
    del work.tasks[10:]
    work.settle()


def test_removed_work_takes_every_asset_away_even_in_the_middle_of_sending(work):
    work.fill(3000, 1000)
    work.db.round(PAGE)
    page.register_page(PAGE, remove=[work.id])
    work.db.round(PAGE)
    assert live.load_memory(PAGE)['items'] == {}
    page.register_page(PAGE, add=[work.id])
    work.db.started = False
    work.settle()
    page.register_page(PAGE, remove=[work.id])
    rounds = 0
    work.db.round(PAGE)                                                  # delete the references
    work.db.round(PAGE)                                                  # confirm the deletion
    while live.load_memory(PAGE)['garbage']:
        monkey_idle(PAGE)
        out = work.db.round(PAGE)
        assert len(out.get('delete', [])) <= live.MAX_DELETES
        rounds += 1
    assert work.db.docs == {} and work.db.assets == {} and rounds <= 9


@pytest.mark.parametrize('spoil', [lambda a: a.popitem(), lambda a: a.update({list(a)[0]: 'x'}), lambda a: a.update({list(a)[0]: a[list(a)[1]]}), lambda a: a.update({'9999': 'f' * 32})])
def test_ids_that_do_not_fit_the_upload_are_refused_and_can_be_given_again(work, spoil):
    work.fill(200)
    assets = work.db.upload(work.db.next(PAGE))
    wrong = dict(assets)
    spoil(wrong)
    with pytest.raises(ValueError, match='invalid asset id|--asset is missing|not in the upload list'):
        page.plan_round(PAGE, wrong)
    assert not work.db.write(page.plan_round(PAGE, assets)['ops'])
    work.check()


def test_forget_sends_every_part_again(work):
    work.fill(200).settle()
    before = set(work.ref()['parts'].values())
    page.versions_round(PAGE, [f'{p}={v[0]}' for p, v in work.db.docs.items()], forget=True)
    work.db.ok = ''
    uploads, [op] = work.settle()
    assert op['op'] == 'set' and not before & set(work.ref()['parts'].values())
    monkey_idle(PAGE)
    work.db.apply(PAGE)
    assert not before & set(work.db.assets)
