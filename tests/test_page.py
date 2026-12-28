"""The exchange with the progress page (an artifact): who a requester is, which runs a page shows, replies to requests, and what must not be in the published status."""
import io
import json
import re
import threading
import time

import pytest

from helpers import Artifact, idle_updater, page_waits, write_def
from agent_fleet import dispatcher, live, names, ops, page
from agent_fleet.i18n import msg, t
from test_dispatcher import JOB, TEMPLATE, add, begin, run, use, wait_for  # noqa: F401  (run is a test fixture)

PAGE, OWNER, GUEST = 'page-1', 'u_owner', 'u_guest'


def item(run_id, kind, target='', **fields):
    return {'run': run_id, 'kind': kind, 'target': target, 'args': {}, 'text': '', 'at': '2026-12-22T00:00:00.000Z', **fields}


def row(viewer, **items):
    return {viewer: {k.replace('_', '-'): v for k, v in items.items()}}


@pytest.fixture
def two(run, tmp_path):
    """Two runs. Only the first one is registered on page 1."""
    first = begin(run)
    second = begin(write_def(tmp_path / 'shared', 'projects/run2', **dict(JOB, title='\u4e8c\u3064\u76ee')))
    page.register_page(PAGE, owner=OWNER, add=[first])
    return first, second


def accepted(run_id):
    return {o['id']: o for o in ops.Store(dispatcher.open_queue(run_id)).accepted()}


def test_requester_is_the_document_owner_whatever_the_request_says(two):
    run_id, _ = two
    forged = item(run_id, 'fleet.stop', by=OWNER, page='page-9', state='applied')
    result = page.take_in(PAGE, requests=row(GUEST, op_forged_0001=forged, op_comment_001=item(run_id, 'comment', 'task-1', text='\u78ba\u8a8d\u3057\u3066\u304f\u3060\u3055\u3044', by=OWNER)))
    assert [(r['id'], r['result']) for r in result['rejected']] == [('op-forged-0001', msg('msg.page.reject.owner_only'))]
    [op] = accepted(run_id).values()
    assert (op['by'], op['page'], op['kind']) == (GUEST, PAGE, 'comment') and result['agent'][0]['from_owner'] is False
    db = Artifact()
    db.apply(PAGE)
    assert db.data(f'status/{OWNER}') is None
    assert {k: v['state'] for k, v in db.data(f'status/{GUEST}').items()} == {'op-forged-0001': 'rejected', 'op-comment-001': 'accepted'}


@pytest.mark.parametrize('kind,fields', [('fleet.start', {}), ('worker.stop', {'target': 'w-a'}), ('task.skip', {'target': 'task-1'}),
                                         ('alert.resolve', {'args': {'key': 'idle'}}), ('request', {'text': '\u30bf\u30b9\u30af\u3092\u8ffd\u52a0'}), (['comment'], {'text': 'x'})])
def test_others_may_only_comment(two, kind, fields):
    run_id, _ = two
    result = page.take_in(PAGE, requests=row(GUEST, op_guest_00001=item(run_id, kind, **fields)))
    assert len(result['rejected']) == 1 and accepted(run_id) == {}
    assert page.take_in(PAGE, requests=row(OWNER, op_owner_00001=item(run_id, kind, **fields)))['accepted'] or isinstance(kind, list)


def test_requests_for_a_run_that_is_not_on_the_page_are_refused_and_answered(two):
    first, second = two
    result = page.take_in(PAGE, requests=row(OWNER, op_other_00001=item(second, 'fleet.start'), op_none_000001=item('', 'fleet.start'), op_broken_0001='x'))
    assert len(result['rejected']) == 3 and accepted(second) == {}
    db = Artifact()
    db.apply(PAGE)
    replies = db.data(f'status/{OWNER}')
    assert {e['state'] for e in replies.values()} == {'rejected'} and replies['op-other-00001']['result'] == msg('msg.page.reject.unregistered_run')
    # a refused request is refused only once however often it is passed until the page removes it from requests; it takes no effect even if the condition holds later
    page.register_page(PAGE, add=[second])
    again = page.take_in(PAGE, requests=row(OWNER, op_other_00001=item(second, 'fleet.start')))
    assert again['known'] == 1 and not again['accepted'] and accepted(second) == {}


def test_page_needs_an_owner_and_runs(run):
    run_id = begin(run)
    for call in (lambda: page.take_in('page-9'), lambda: page.next_round('page-9'), lambda: page.plan_round('page-9')):
        with pytest.raises(ValueError, match=re.escape(t('cli.live.unregistered', slug='page-9', tool=names.TOOL))):
            call()
    page.register_page('page-9', add=[run_id])
    with pytest.raises(ValueError, match=re.escape(t('cli.live.unregistered', slug='page-9', tool=names.TOOL))):
        page.take_in('page-9')          # without the owner it cannot be told whose request it is
    with pytest.raises(ValueError, match='slug'):
        page.register_page('../x', add=[run_id])


def test_only_registered_runs_are_shown(two):
    first, second = two
    db = Artifact()
    assert db.apply(PAGE) == [f'runs/{first}'] and len(db.assets) == 3      # a run in the ledger but not registered is not written
    assert set(db.data(f'runs/{first}')) == {'title', 'rev', 'parts'}
    page.register_page(PAGE, add=[second])
    add(first, 'fleet.start')
    assert set(db.apply(PAGE)) >= {f'runs/{first}', f'runs/{second}'}
    assert db.status(first)['fleet'] == 'running' and db.data(f'runs/{second}')['title'] == '\u4e8c\u3064\u76ee'


def test_removed_run_takes_its_reference_and_assets_away(two):
    first, second = two
    page.register_page(PAGE, add=[second])
    db = Artifact()
    db.apply(PAGE)
    page.register_page(PAGE, remove=[second])
    page_after = db.apply(PAGE)
    assert f'runs/{second}' in page_after and db.data(f'runs/{second}') is None and db.data(f'runs/{first}')
    with pytest.raises(ValueError, match=re.escape(t('cli.live.unknown_runs', runs=second))):
        page.register_page(PAGE, remove=[second])
    page.register_page(PAGE, remove=[first])          # after removing the last one, the remaining documents and assets can still be deleted
    db.apply(PAGE)
    memory = live.load_memory(PAGE)
    assert db.docs == {} and set(db.assets) == set(memory['garbage'])
    monkey_idle(PAGE)
    db.apply(PAGE)
    assert db.assets == {}


def monkey_idle(slug):
    """Pretend that the updater has been waiting with nothing changing."""
    idle_updater(live, slug)


def test_two_pages_share_a_run_without_mixing_requests(two):
    first, second = two
    page.register_page('page-2', owner=OWNER, add=[first, second])
    page.take_in(PAGE, requests=row(OWNER, op_page1_00001=item(first, 'task.priority', 'task-1', args={'priority': 1})))
    page.take_in('page-2', requests=row(OWNER, op_page2_00001=item(first, 'task.priority', 'task-2', args={'priority': 1}), op_page2_00002=item(second, 'fleet.start')))
    one, two_ = Artifact(), Artifact()
    one.apply(PAGE)
    two_.apply('page-2')
    assert set(one.data(f'status/{OWNER}')) == {'op-page1-00001'} and set(two_.data(f'status/{OWNER}')) == {'op-page2-00001', 'op-page2-00002'}
    # the effect shows on both pages; document versions and rev are per page
    assert [d.status(first)['tasks'][0]['priority'] for d in (one, two_)] == [1, 1]
    assert {o['page'] for o in accepted(first).values()} == {PAGE, 'page-2'}


def test_replies_keep_open_ones_the_requested_ones_and_the_latest_ten(two):
    run_id, _ = two
    many = {f'op_many_{i:06d}': item(run_id, 'task.priority', 'task-1', args={'priority': i}, at=f'2026-12-22T00:00:{i:02d}Z') for i in range(15)}
    page.take_in(PAGE, requests=row(OWNER, **many, op_open_000001=item(run_id, 'fleet.start')))
    db = Artifact()
    db.apply(PAGE)
    assert len(db.data(f'status/{OWNER}')) == 16                     # until the page tidies them, every request keeps its reply
    page.take_in(PAGE, requests=row(OWNER, op_open_000001=item(run_id, 'fleet.start')))      # a tidied request is found by the difference from the previous time
    db.apply(PAGE)
    left = db.data(f'status/{OWNER}')
    assert len(left) == 11 and left['op-open-000001']['state'] == 'accepted' and left['op-open-000001']['waiting'] == ['pc-a', 'pc-b']


def test_reply_document_stays_within_the_size_limit(two):
    run_id, _ = two
    big = {f'op_big_{i:07d}': item(run_id, 'comment', 'task-1', text='\u3042' * 3900) for i in range(40)}
    page.take_in(PAGE, requests=row(OWNER, **big))
    db = Artifact()
    db.apply(PAGE)
    entries = db.data(f'status/{OWNER}')
    assert len(entries) == 40 and len(json.dumps(entries, ensure_ascii=False).encode()) < 256 * 1024


def test_requests_run_in_the_order_the_page_sent_them(two):
    run_id, _ = two
    result = page.take_in(PAGE, requests=row(OWNER, op_a_00000001=item(run_id, 'worker.start', 'w-new', at='2026-12-22T00:00:02Z'),
                                                  op_b_00000001=item(run_id, 'worker.add', 'w-new', args={'host': 'pc-a', 'engine': 'shell'}, at='2026-12-22T00:00:01Z')))
    assert not result['rejected'] and [o['kind'] for o in accepted(run_id).values()] == ['worker.add', 'worker.start']


def paste(*items):
    return '\n'.join([ops.TEXT_HEADER, '\u9032\u6357\u306e\u753b\u9762\u3067\u51fa\u3057\u305f\u4f9d\u983c\u3067\u3059', *(json.dumps(i, ensure_ascii=False) for i in items)])


def paste_ascii(*items):
    return '\n'.join(json.dumps(i) for i in items)


def test_pasted_text_is_checked_by_the_viewer_and_the_page_of_each_line(two):
    run_id, second = two
    line = lambda n, **f: {'id': f'op-paste-{n:05d}', 'slug': PAGE, 'viewer': GUEST, **item(run_id, 'comment', 'task-1', text='\u6025\u304e\u3067\u3059'), **f}
    result = page.take_in(PAGE, text=paste(
        line(1), line(2, kind='fleet.close'), line(3, viewer=OWNER, kind='task.priority', args={'priority': 3}), line(4, run=second), line(5, viewer='../x'),
        line(6, slug='page-9'), line(7, slug=['x']), {k: v for k, v in line(8, kind='task.priority', args={'priority': 4}).items() if k not in {'slug', 'viewer'}}))
    assert [o['id'][-1] for o in result['accepted']] == ['1', '3', '8']             # a line the owner wrote by hand (no viewer, no slug) is the owner's request
    reasons = {r['id'][-1]: r['result'] for r in result['rejected']}
    assert set(reasons) == set('24567') and reasons['2'] == msg('msg.page.reject.owner_only') and reasons['6'] == msg('msg.page.reject.other_page')
    assert not dispatcher.open_queue(run_id).overlay()['closed']
    db = Artifact()
    db.apply(PAGE)
    assert {i[-1] for i in db.data(f'status/{GUEST}')} == set('124') and {i[-1] for i in db.data(f'status/{OWNER}')} == set('358')
    # the same request arrives later through the DB too: not taken twice
    again = page.take_in(PAGE, requests=row(GUEST, op_paste_00001=item(run_id, 'comment', 'task-1', text='\u6025\u304e\u3067\u3059')))
    assert again['known'] == 1 and len(accepted(run_id)) == 3


def test_all_pasted_requests_are_answered(two):
    run_id, _ = two
    lines = [{'id': f'op-paste-{n:05d}', 'slug': PAGE, 'viewer': OWNER, **item(run_id, 'task.priority', 'task-1', args={'priority': n})} for n in range(25)]
    lines += [dict(lines[0], id=f'op-wrong-{n:05d}', args={}) for n in range(15)]
    page.take_in(PAGE, text=paste(*lines))
    db = Artifact()
    db.apply(PAGE)
    assert len(db.data(f'status/{OWNER}')) == 40
    # once the page wrote it to the DB and then tidied it, only the newest 10 remain
    page.take_in(PAGE, requests={OWNER: {i['id']: i for i in lines}})
    page.take_in(PAGE, requests={OWNER: {}})
    db.apply(PAGE)
    assert len(db.data(f'status/{OWNER}')) == 10


BAD = [None, 5, True, 1.5, 'x', [], ['x'], {}, {'a': 1}, '\ud800', '\u3042' * 50000, float('nan'), float('inf'), 10 ** 400]


@pytest.mark.parametrize('field', ['run', 'kind', 'target', 'args', 'text', 'at', 'by', 'whole'])
def test_a_broken_request_never_stops_the_others(two, field):
    run_id, _ = two
    data = {f'op-bad-{field}-{n:03d}': value if field == 'whole' else item(run_id, 'comment', 'task-1', text='x') | {field: value} for n, value in enumerate(BAD)}
    data |= {f'op-arg-{field}-{n:03d}': item(run_id, kind, 'task-1' if kind.startswith('task') else 'w-a', args={key: value})
             for n, (kind, key, value) in enumerate((k, a, v) for k, a in (('task.priority', 'priority'), ('task.pin', 'runner'), ('worker.set', 'usage_cap'), ('worker.set', 'label'),
                                                                                                          ('worker.add', 'engine'), ('task.rerun', 'id'), ('alert.resolve', 'key')) for v in BAD)}
    rows = {'': {}, '../x': {}, 'u_a': None, 'u_b': 'x', 'u_c': [], 'u_d': 3, OWNER: data, **row(GUEST, op_good_00001=item(run_id, 'comment', 'task-1', text='\u5c4a\u304f\u3079\u304d\u30b3\u30e1\u30f3\u30c8'))}
    result = page.take_in(PAGE, requests=rows)
    assert 'op-good-00001' in {a['id'] for a in result['accepted']} and result['ignored'] == 6
    db = Artifact()
    db.apply(PAGE)
    json.dumps(list(db.docs.values()), ensure_ascii=False, default=str).encode()
    live_ids = {i for i, v in data.items() if v is not None}
    assert live_ids <= set(db.data(f'status/{OWNER}'))
    text = paste({'id': 'op-text-bad-01', **item(run_id, 'comment', text='x'), 'args': {'a': BAD[6]}, 'at': {}, 'viewer': {}}, {'id': ['x'], 'kind': 'comment'}, {'id': 'op-text-good-1', **item(run_id, 'comment', text='\u884c\u306e\u2028\u533a\u5207\u308a')})
    assert 'op-text-good-1' in {a['id'] for a in page.take_in(PAGE, text=text)['accepted']}


def test_field_sizes_and_the_number_per_person_are_limited(two):
    run_id, _ = two
    big = {'op-big-target1': item(run_id, 'comment', 'x' * 5000, text='x'), 'op-big-text001': item(run_id, 'comment', text='x' * 5000)}
    odd = {'op-odd-args001': item(run_id, 'comment', text='x', args={'account_aliases': 5, 'account': 'task', 'x': 'y' * 9000})}
    result = page.take_in(PAGE, requests={GUEST: big | odd})
    assert len(result['rejected']) == 2 and accepted(run_id)['op-odd-args001']['args'] == {}      # comments do not use args, so they are not kept in the ledger
    many = {f'op-many-{n:06d}': item(run_id, 'comment', text='x') for n in range(page.TAKE_LIMIT['others'] + 5)}
    other = {'op-other-one01': item(run_id, 'comment', text='x')}
    result = page.take_in(PAGE, requests={GUEST: many, 'u_second': other})
    assert len(result['accepted']) == page.TAKE_LIMIT['others'] + 1 and len(result['rejected']) == 5 and result['rejected'][0]['result'] == msg('msg.page.reject.too_many', limit=page.TAKE_LIMIT['others'])
    db = Artifact()
    db.apply(PAGE)
    assert set(many) <= set(db.data(f'status/{GUEST}'))          # the ones over the limit are answered too


def test_every_request_in_a_full_document_is_answered(two):
    run_id, _ = two
    full = {f'op-full-{n:013d}': item(run_id, 'fleet.start') for n in range(1500)}
    assert len(json.dumps(full).encode()) < 256 * 1024
    page.take_in(PAGE, requests={GUEST: full})
    db = Artifact()
    db.apply(PAGE)
    replies = db.data(f'status/{GUEST}')
    assert set(replies) == set(full) and len(json.dumps(replies, ensure_ascii=False).encode()) < 256 * 1024


def test_text_from_a_page_without_a_slug_is_taken_line_by_line(two, tmp_path, capsys):
    run_id, _ = two
    text = tmp_path / 'paste.txt'
    base = item(run_id, 'fleet.start')
    text.write_text(paste_ascii({'id': 'op-file-000001', **base}, {'id': 'op-file-000002', **base, 'run': 'missing'}, {'id': 'op-file-000003', **base, 'run': '\ud800'},
                          {'id': 'op-file-000004', **base, 'slug': PAGE}, {'id': 'op-file-000005', **base, 'viewer': OWNER}, {'id': 'op-file-000006', **base, 'kind': 'fleet.stop'}))
    assert dispatcher.main(['page', 'plan', '--text', str(text)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [o['id'][-1] for o in out['accepted']] == ['1', '6'] and [o['id'][-1] for o in out['rejected']] == ['2', '3', '4', '5']
    assert out['rejected'][2]['result'] == msg('msg.page.reject.published_page')
    db = Artifact()
    db.apply(PAGE)
    assert set(db.data(f'status/{OWNER}')) == {'op-file-000001', 'op-file-000006'}      # requests not made through a page are answered as the owner's


def test_private_values_reach_only_the_requesters_status(run, tmp_path, monkeypatch):
    marks = ['MARKtext', 'MARKskip', 'MARKresult', 'MARKviewer']
    from agent_fleet import status
    source = (run / 'job.yaml')
    import yaml
    config = yaml.safe_load(source.read_text())
    config['runners'].append({'name': 'w-side', 'host': 'pc-b', 'engine': 'sidecar', 'account': 'token-a'})
    source.write_text(yaml.safe_dump(config, allow_unicode=True))
    run_id = begin(run)
    q = dispatcher.open_queue(run_id)
    q.next('w-a')
    q.note('task-1', 'w-a', '\u30c8\u30fc\u30af\u30f3 token-a \u3067\u5b9f\u884c\u3057\u305f')
    page.register_page(PAGE, owner='MARKviewer', add=[run_id])
    page.take_in(PAGE, requests=row('MARKviewer', op_mark_000001=item(run_id, 'comment', 'task-1', text='MARKtext'),
                                         op_mark_000002=item(run_id, 'task.skip', 'task-2', text='MARKskip'),
                                         op_mark_000003=item(run_id, 'worker.set', 'w-side', args={'account': 'token-b'}),
                                         op_mark_000004=item(run_id, 'task.pin', 'MARKtext')))
    ops.Store(dispatcher.open_queue(run_id)).record('op-mark-000001', 'applied', 'MARKresult')
    db = Artifact()
    db.apply(PAGE)
    mine = json.dumps(db.data('status/MARKviewer'), ensure_ascii=False)
    assert all(m in mine for m in ('MARKtext', 'MARKskip', 'MARKresult', 'token-b'))
    shared = json.dumps([db.assets, {p: d for p, d in db.docs.items() if p != 'status/MARKviewer'}], ensure_ascii=False, default=str)
    # the embedded data is compressed, so look at the content before compression
    packed = []
    monkeypatch.setattr(dispatcher.status_module, 'pack_status', lambda data: packed.append(json.dumps(data, ensure_ascii=False, default=str)) or packed[-1])
    template = tmp_path / 'page.html'
    template.write_text(TEMPLATE)
    dispatcher.snapshot([run_id], template=template, out=tmp_path / 'page', slug=PAGE)
    html = (tmp_path / 'page/index.html').read_text() + ''.join(p.read_text() for p in (tmp_path / 'page').glob('status*.json'))
    assert packed and run_id in html and f'"slug": "{PAGE}"' in html and '"receipt_ms": 90000' in html
    for mark in marks:
        assert mark not in shared, mark
        assert mark not in html, mark
    task = db.status(run_id)['tasks'][1]
    assert task['state'] == 'skipped' and task['skip'] == msg('msg.skip.by_request')


def test_unreadable_registered_run_stops_the_plan_with_the_way_out(two, tmp_path):
    run_id, _ = two
    from agent_fleet import ledger
    (ledger.Ledger(run_id, 'pc-a').dir / 'def').rename(tmp_path / 'def-moved')
    with pytest.raises(ValueError, match='--remove'):
        page.plan_round(PAGE)
    with pytest.raises(ValueError, match=re.escape(t('cli.page.runs_unreadable', reason=''))):
        page.next_round(PAGE)


def test_token_names_are_shown():
    from agent_fleet import status
    source = 'runners:\n- {name: a, engine: claude, account: token-a, account_aliases: [token-old]}\n'
    data = {'engines': [{'name': 'sidecar', 'fields': [{'key': 'account'}]}, {'name': 'claude', 'fields': [{'key': 'model'}]}],
            'runners': [{'name': 'a', 'engine': 'sidecar', 'account': 'token-a', 'account_aliases': ['token-old'], 'hold': 'token-a \u3092\u5f85\u3064'},
                        {'name': 'b', 'engine': 'claude', 'account': 'login'}],
            'tasks': [{'id': 't', 'result': 'token-a \u3067\u78ba\u8a8d'}], 'job': {'title': 'token-a \u306e\u4f5c\u696d', 'name': 'x', 'source': source}}
    public = status.public_status(data)
    side, login = public['runners']
    assert (side['account'], side['hold']) == ('token-a', 'token-a \u3092\u5f85\u3064')   # the value of the engine's own field stays
    assert 'account' not in login and 'sidecar' not in side
    assert public['tasks'][0]['result'] == 'token-a \u3067\u78ba\u8a8d'
    assert public['job']['title'] == 'token-a \u306e\u4f5c\u696d' and public['job']['source'] == source


# ---- one round of the updater ----

@pytest.fixture
def shown(two):
    """A page that has finished showing the first run."""
    db = Artifact()
    db.apply(PAGE)
    return two[0], db


def test_next_waits_for_the_gap_between_status_writes_but_not_for_replies(shown, monkeypatch):
    run_id, db = shown
    page_waits(monkeypatch, GAP=3600, WAIT=0.1)
    add(run_id, 'task.priority', 'task-1', args={'priority': 1})        # a request not made through a page becomes a reply to the owner
    out = db.round(PAGE)
    assert out['why'] == [t('cli.live.why.replies')] and out['upload'] == [] and out['ops'][0]['path'] == f'status/{OWNER}'
    assert db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]                          # the status was written only a moment ago
    page_waits(monkeypatch)
    out = db.round(PAGE)
    assert out['why'] == [t('cli.live.why.changed')] and db.status(run_id)['tasks'][0]['priority'] == 1


def beat(q, pct, read_at, alive=False):
    q.ledger.heartbeat('w-a', {'alive': alive, 'usage': {'five_hour': {'pct': pct, 'cap': 90}, 'read_at': read_at}, 'hold': '', 'running': {}})


def test_usage_alone_is_written_every_five_minutes_only_while_a_task_runs(shown, monkeypatch):
    run_id, db = shown
    q = dispatcher.open_queue(run_id)
    beat(q, 10.2, 'r1')
    assert db.apply(PAGE) == [f'runs/{run_id}']                          # usage came in for the first time
    beat(q, 55, 'r2')
    monkeypatch.setenv('AGENT_FLEET_PAGE_LOOSE_GAP', '0')
    assert db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]                # in a run with nothing moving, usage alone is not written
    q.start('task-1', 'w-a')
    beat(q, 56, 'r2', alive=True)
    monkeypatch.setenv('AGENT_FLEET_PAGE_LOOSE_GAP', '300')
    assert t('cli.live.why.changed') in db.round(PAGE)['why'] and db.status(run_id)['runners'][0]['usage']['read_at'] == 'r2'   # arrives with the next event
    db.apply(PAGE)
    beat(q, 60, 'r3', alive=True)
    assert db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]
    with live.editing(PAGE) as memory:
        memory['shown'][run_id]['at'] -= 301
    out = db.round(PAGE)
    assert out['why'] == [t('cli.live.why.loose')] and db.status(run_id)['runners'][0]['usage']['read_at'] == 'r3'


def finish(run_id):
    """End every task. The fleet stays started."""
    q = dispatcher.open_queue(run_id)
    for task in ('task-1', 'task-2', 'task-3'):
        q.start(task, 'w-a')
        q.set(task, 'w-a', 'failed', memo='x')
    return q


def test_updater_stops_after_the_last_event_even_if_usage_keeps_changing(shown, monkeypatch):
    run_id, db = shown
    add(run_id, 'fleet.start')
    monkeypatch.setattr(live, 'OPEN_OP_SECONDS', -1)                     # the confirmation of the other machine never arrives
    q = finish(run_id)
    db.apply(PAGE)
    idle_updater(live, PAGE, 200)
    for n in range(3):                                                   # a change of the usage value, even by whole numbers, does not reset the clock
        beat(q, 20 + n, f'r{n}')
        if n == 0:
            db.apply(PAGE)                                               # being read for the first time is an event
            idle_updater(live, PAGE, 200)
        out = db.next(PAGE)
        assert out['why'] == [t('cli.page.why.unchanged')]
    assert dispatcher.snapshot_data(run_id)[1]['fleet'] == 'running'
    idle_updater(live, PAGE, 101)
    beat(q, 40, 'r9')
    out = db.next(PAGE)
    while 'stop' not in out:
        assert out['why'] == [t('cli.pace.garbage')]
        db.upload(out)
        out = db.next(PAGE)
    assert out['stop']['reason'] == t('cli.page.stop.idle.reason')


def test_updater_stays_ten_minutes_after_a_page_action(shown):
    run_id, db = shown
    db.apply(PAGE)
    idle_updater(live, PAGE)
    live.poke(PAGE)
    assert t('cli.pace.poked') in db.round(PAGE)['why']
    db.apply(PAGE)
    with live.editing(PAGE) as memory:
        memory['updater']['event_at'] -= 10000
    assert db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]                # 5 minutes have passed since the last event, but not 10 since the action
    idle_updater(live, PAGE, 601)
    out = db.next(PAGE)
    assert 'stop' in out or out['why'] == [t('cli.pace.garbage')]


def test_a_poke_just_before_the_end_is_not_lost(shown, monkeypatch):
    run_id, db = shown
    db.apply(PAGE)
    idle_updater(live, PAGE)
    with live.editing(PAGE) as memory:
        memory['garbage'] = []
    real, calls = page._stop, []

    def stop(*args, **more):                                             # an action on the page arrives between deciding to end and recording it
        if not calls:
            calls.append(live.poke(PAGE))
        return real(*args, **more)
    monkeypatch.setattr(page, '_stop', stop)
    page_waits(monkeypatch, WAIT=5)
    out = page.next_round(PAGE)
    assert calls == [{'slug': PAGE, 'updater': t('cli.live.updater.running'), 'updater_running': True}] and t('cli.pace.poked') in out['why'] and live.running(PAGE)


def test_empty_returns_count_toward_the_round_limit(shown, monkeypatch):
    run_id, db = shown
    db.apply(PAGE)
    with live.editing(PAGE) as memory:
        memory['updater'].update(rounds=0, empties=0)
    monkeypatch.setenv('AGENT_FLEET_PAGE_ROUNDS', '1')
    outs = []
    while not outs or 'stop' not in outs[-1]:
        outs.append(page.next_round(PAGE))
    assert outs[-1]['stop']['reason'] == t('cli.page.stop.rotate.reason') and len(outs) == 8          # 7 calls make one round


def test_changes_while_no_updater_runs_are_written_by_the_next_one(shown):
    run_id, db = shown
    db.apply(PAGE)
    with live.editing(PAGE) as memory:
        memory['updater']['stopped'] = {'reason': t('cli.page.stop.rotate.reason'), 'report': ''}
    finish(run_id)
    db.started, db.ok = False, ''
    db.apply(PAGE)
    assert {t['state'] for t in db.status(run_id)['tasks']} == {'failed'}


def test_unconfirmed_round_is_written_again_with_the_uploaded_assets(shown):
    run_id, db = shown
    add(run_id, 'task.priority', 'task-1', args={'priority': 1})
    out = db.next(PAGE)
    lost = db.upload(out)
    page.plan_round(PAGE, lost)                 # db_write was refused
    db.ok = ''
    again = db.round(PAGE)
    # the uploaded assets are used as they are
    assert out['upload'] and not again['upload'] and again['write'] and db.status(run_id)['tasks'][0]['priority'] == 1
    assert set(lost.values()) <= set(db.data(f'runs/{run_id}')['parts'].values())


def test_two_assets_are_kept_and_older_ones_are_deleted(shown):
    run_id, db = shown
    kept = []
    for n in range(5):
        kept.append(db.data(f'runs/{run_id}')['parts']['base'])
        add(run_id, 'task.priority', 'task-1', args={'priority': n + 1})
        db.apply(PAGE)
        db.round(PAGE)
        assert kept[-1] in db.assets             # the previous one is kept for pages that read late
    assert len(db.assets) <= 5 and not set(kept[:-2]) & set(db.assets)
    with live.editing(PAGE) as memory:
        memory['revs'] = {}                      # even if this machine loses its record, rev never goes back below the time
    add(run_id, 'task.priority', 'task-1', args={'priority': 9})
    db.apply(PAGE)
    assert abs(db.data(f'runs/{run_id}')['rev'] - time.time()) < 60


def test_version_mismatch_is_repaired_from_the_versions_read_from_the_database(shown):
    run_id, db = shown
    page.take_in(PAGE, requests=row(GUEST, op_first_00001=item(run_id, 'comment', text='x')))
    db.apply(PAGE)
    for path in list(db.docs):
        db.docs[path] = (db.docs[path][0] + 3, db.docs[path][1])          # another writer wrote
    out = db.next(PAGE)
    requests = row(GUEST, op_first_00001=item(run_id, 'comment', text='x'), op_other_00001=item(run_id, 'comment', text='y'))
    planned = page.plan_round(PAGE, db.upload(out), requests)
    first, path = planned['plan'], db.write(planned['ops'])
    for _ in range(3):
        if not path:
            break
        kind = path.split('/')[0]
        planned = page.versions_round(PAGE, [f'{p}={v[0]}' for p, v in db.docs.items() if p.startswith(kind)])
        path = db.write(planned['ops'])
        assert planned['plan'] == first                          # if the ID changed within a round, the updater would confirm with the old ID
    assert not path and set(db.data(f'status/{GUEST}')) == {'op-first-00001', 'op-other-00001'}
    db.ok = planned['plan']
    assert db.apply(PAGE) == []
    with pytest.raises(ValueError, match=re.escape(t('cli.page.versions.format', pair='runs/x'))):
        page.versions_round(PAGE, ['runs/x'])
    with pytest.raises(ValueError, match='collection: requests'):
        page.plan_round(PAGE, requests={run_id: {}})


def test_a_new_database_gets_the_reference_and_the_replies_again(shown):
    run_id, db = shown
    add(run_id, 'task.priority', 'task-1', args={'priority': 1})
    db.apply(PAGE)
    before, db.docs = dict(db.docs), {}
    page.versions_round(PAGE, forget=True)
    db.ok = ''
    db.apply(PAGE)
    path = f'runs/{run_id}'
    assert set(db.docs) == set(before) and db.docs[f'status/{OWNER}'][1] == before[f'status/{OWNER}'][1]
    assert db.data(path)['rev'] > before[path][1]['rev'] and db.status(run_id)['tasks'][0]['priority'] == 1
    monkey_idle(PAGE)
    db.apply(PAGE)
    assert set(db.assets) == set(db.data(path)['parts'].values())            # the previous assets are deleted after the writing is done


def test_replies_are_written_item_by_item(two, tmp_path, monkeypatch):
    run_id, _ = two
    db = Artifact()
    one = {f'op_old_{i:07d}': item(run_id, 'task.priority', 'task-1', args={'priority': i}, at=f'2026-12-22T00:00:{i:02d}Z') for i in range(12)}
    db.apply(PAGE, row(OWNER, **one))
    out = db.round(PAGE, row(OWNER, **one, op_new_0000001=item(run_id, 'fleet.start')))
    [op] = [o for o in out['ops'] if o['path'].startswith('status/')]
    assert op['op'] == 'merge' and list(op['data']) == ['op-new-0000001']
    entry = db.data(f'status/{OWNER}')['op-new-0000001']
    assert entry['state'] == 'accepted' and entry['waiting'] == ['pc-b']      # this machine's part is confirmed when it is taken in
    use(monkeypatch, tmp_path, 'pc-b')                                        # the other machine confirmed
    dispatcher.tend()
    use(monkeypatch, tmp_path, 'pc-a')
    [op] = [o for o in db.round(PAGE)['ops'] if o['path'].startswith('status/')]
    assert set(op['data']['op-new-0000001']) == {'state', 'result', 'closed_at', 'waiting', 'asking'} and db.data(f'status/{OWNER}')['op-new-0000001']['state'] == 'applied'
    out = db.round(PAGE, row(OWNER, op_new_0000001=item(run_id, 'fleet.start')))
    [op] = [o for o in out['ops'] if o['path'].startswith('status/')]
    assert op['data'] == dict.fromkeys(op['data'], {'__delete__': True}) and len(op['data']) == 3
    desired = live.viewer_docs(PAGE, live.load_memory(PAGE), {run_id: ops.Store(dispatcher.open_queue(run_id)).rows()})
    assert db.data(f'status/{OWNER}') == desired[OWNER]


def test_the_same_request_twice_is_accepted_once_and_unread_viewers_are_untouched(shown):
    run_id, db = shown
    request = row(OWNER, op_twice_00001=item(run_id, 'task.priority', 'task-1', args={'priority': 1}))
    assert page.plan_round(PAGE, requests=request)['accepted'] == 1
    assert page.plan_round(PAGE, requests=request)['accepted'] == 0
    page.plan_round(PAGE, requests={GUEST: {}})                          # requests of a viewer that were not read are not treated as tidied
    assert live.load_memory(PAGE)['requests'] == {OWNER: ['op-twice-00001']}


def test_large_replies_are_split_over_rounds(two):
    run_id, _ = two
    db = Artifact()
    many = {f'op_big_{i:07d}': item(run_id, 'comment', 'task-1', text='\u3042' * 1000) for i in range(30)}
    db.apply(PAGE, row(OWNER, **many))
    assert len(db.data(f'status/{OWNER}')) == 30 and max(db.sizes) < 16000


def test_plan_reports_bad_input_in_words_the_updater_can_act_on(shown, capsys):
    run_id, db = shown
    for args in (['--asset', '999=x'], ['--asset', 'x'], ['--requests', '{"a": '], ['--requests', '[]']):
        assert dispatcher.main(['page', 'plan', '--slug', PAGE, *args]) == 1
    err = capsys.readouterr().err
    assert all(w in err for w in (t('cli.live.asset.unknown', numbers='999'), t('cli.page.asset_format'), 'cannot read --requests as JSON', t('cli.page.requests.shape')))


def test_the_owner_changes_the_language_of_the_run_from_the_page(two):
    run_id, _ = two
    guest = page.take_in(PAGE, requests=row(GUEST, op_language_01=item(run_id, 'run.set', args={'language': 'ja'})))   # the language of the run is the owner's to change
    assert [r['result'] for r in guest['rejected']] == [msg('msg.page.reject.owner_only')] and dispatcher.open_queue(run_id).language() == ''
    result = page.take_in(PAGE, requests=row(OWNER, op_language_02=item(run_id, 'run.set', args={'language': 'ja'})))
    assert len(result['accepted']) == 1 and dispatcher.open_queue(run_id).language() == 'ja'


def test_poke_returns_the_wait_and_tells_whether_the_updater_runs(shown, monkeypatch):
    run_id, db = shown
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.running')
    assert db.next(PAGE)['why'] == [t('cli.pace.poked')] and db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]
    monkeypatch.setattr(live, 'RUNNING_SECONDS', -1)
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.needed')
    with pytest.raises(ValueError, match=re.escape(t('cli.live.unknown_page', slug='page-9'))):
        live.poke('page-9')


def test_the_updater_counts_as_running_only_after_it_was_briefed_or_called_next(two, monkeypatch):
    run_id, _ = two
    page_waits(monkeypatch)
    page.plan_round(PAGE)                                                # a command run by the main session, with no updater
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.needed') and page.show(PAGE)['updater']['running'] is False
    assert live.poke(PAGE)['updater_running'] is False
    page.brief(PAGE)
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.running')   # being started: no second start is asked for
    assert 'stop' not in page.next_round(PAGE)                           # the first call goes on even without --start
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.running') and page.show(PAGE)['updater']['running'] is True
    assert live.poke(PAGE)['updater_running'] is True
    monkeypatch.setattr(live, 'RUNNING_SECONDS', -1)
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.needed')


def test_every_stop_names_its_requests_and_the_brief_names_the_arguments_of_the_tools(shown, monkeypatch):
    run_id, db = shown
    monkey_idle(PAGE)
    out = db.next(PAGE)
    while 'stop' not in out:
        db.upload(out)
        out = db.next(PAGE)
    assert out['stop']['reason'] == t('cli.page.stop.idle.reason') and out['stop']['requests'] == [] and out['stop']['code'] == 'no_change'
    monkeypatch.setenv('AGENT_FLEET_PAGE_ROUNDS', '0')
    handed = page.next_round(PAGE, start=True)['stop']                   # the limit on the rounds
    assert handed['requests'] == [] and handed['code'] == 'handover'
    text = page.brief(PAGE)
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')
    assert page.brief(PAGE) == text                                     # instructions for an agent: English in every language
    assert 'the delete of this round' in text and 'contents of stop as they are' in text
    for words in ('files: [{name, path}]', 'slug, collection, limit', 'slug, ops', "tool's own schema"):
        assert words in text, words


def test_open_requests_are_polled_and_an_idle_updater_stops(shown, monkeypatch):
    run_id, db = shown
    monkeypatch.setenv('AGENT_FLEET_PAGE_POLL', '0')
    assert db.next(PAGE)['why'] == [t('cli.page.why.unchanged')]                          # with nothing moving, requests are not read
    page.plan_round(PAGE, requests=row(OWNER, op_open_000001=item(run_id, 'worker.start', 'w-b')))
    db.ok = ''
    assert t('cli.pace.requests') in db.round(PAGE)['why']
    monkeypatch.setattr(live, 'OPEN_OP_SECONDS', -1)                     # a request left open for long does not keep it running
    db.apply(PAGE)
    monkey_idle(PAGE)
    out = db.next(PAGE)
    while 'stop' not in out:                                             # end after deleting the old assets
        assert out['why'] == [t('cli.pace.garbage')]
        db.upload(out)
        out = db.next(PAGE)
    assert out['stop']['reason'] == t('cli.page.stop.idle.reason') and not live.running(PAGE) and live.poke(PAGE)['updater'] == t('cli.live.updater.needed')
    assert db.next(PAGE)['stop'] == out['stop']                          # until started again, further calls do not go on
    assert 'stop' not in page.next_round(PAGE, start=True)


def test_a_later_updater_takes_over_and_the_round_limit_asks_for_a_new_one(shown, monkeypatch):
    run_id, db = shown
    page_waits(monkeypatch, WAIT=20, REREAD=60, TICK=1)
    found = {}
    first = threading.Thread(target=lambda: found.update(first=page.next_round(PAGE)))
    first.start()
    time.sleep(.5)
    page_waits(monkeypatch)
    page.next_round(PAGE)
    first.join(10)
    assert found['first']['stop']['reason'] == t('cli.page.stop.duplicate.reason') and live.running(PAGE) and found['first']['stop']['code'] == 'duplicate'
    monkeypatch.setenv('AGENT_FLEET_PAGE_ROUNDS', '0')
    assert page.next_round(PAGE)['stop']['reason'] == t('cli.page.stop.rotate.reason')


def test_requests_for_the_agent_reach_the_main_session(shown, monkeypatch):
    run_id, db = shown
    page.plan_round(PAGE, requests=row(GUEST, op_agent_00001=item(run_id, 'comment', text='\u79d8\u5bc6\u306e\u6587')))
    db.ok = ''
    out = {}
    while 'stop' not in out:
        out = db.round(PAGE)
    assert db.data(f'status/{GUEST}')['op-agent-00001']['state'] == 'accepted'      # ends after writing the reply that it was accepted
    stop = out['stop']                                                   # on a machine with no session to notify, the updater ends and hands back to the main session
    assert stop['reason'] == t('cli.page.stop.agent.reason') and stop['code'] == 'agent_requests' and stop['requests'] == {run_id: ['op-agent-00001']} and '\u79d8\u5bc6' not in json.dumps(stop, ensure_ascii=False)
    assert dispatcher.main(['reply', run_id, 'op-agent-00001', '--result', '\u8aad\u307f\u307e\u3057\u305f']) == 0
    db.started = False
    db.apply(PAGE)
    assert db.data(f'status/{GUEST}')['op-agent-00001']['result'] == '\u8aad\u307f\u307e\u3057\u305f'


def test_commands_run_one_round(two, tmp_path, monkeypatch, capsys):
    """One round using only the commands: brief → wait → upload and write → confirmed by the next wait."""
    run_id, _ = two
    db = Artifact()

    def call(*args):
        assert dispatcher.main(['page', *args]) == 0
        return capsys.readouterr().out

    capsys.readouterr()
    text = call('brief', '--slug', PAGE)
    assert '__' not in text.replace('mcp__claude-artifacts__', '') and f'{dispatcher.entry()} page next --slug {PAGE} --start' in text
    assert live.poke(PAGE)['updater'] == t('cli.live.updater.running')                    # no second start in the time before it starts
    out = json.loads(call('next', '--slug', PAGE, '--start'))
    assets = db.upload(out)
    requests = {OWNER: {'op-cli-000001': item(run_id, 'task.priority', 'task-1', args={'priority': 3})}}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(requests)))
    pairs = [f'--asset={key}=/_blob/{asset}' for key, asset in assets.items()]
    planned = json.loads(call('plan', '--slug', PAGE, *pairs, '--requests', '-'))
    assert planned['accepted'] == 1 and {op['path'] for op in planned['ops']} == {f'runs/{run_id}', f'status/{OWNER}'}
    assert not db.write(planned['ops'])
    out = json.loads(call('next', '--slug', PAGE, '--ok', planned['plan']))
    assert out['why'] == [t('cli.live.why.changed')]                                  # the effect of the taken request shows in the status of the next round
    state = json.loads(call('show', '--slug', PAGE))
    assert state['shown'][run_id]['parts'] == len(assets) and state['updater']['running'] and state['sending'][run_id] == '2/3'
    before = live.load_memory(PAGE)['updater']
    assert before['token'] and call('brief', '--slug', PAGE) == text and live.load_memory(PAGE)['updater'] == before   # while it runs, reading the brief does not end the updater


def test_tend_runs_right_after_the_requests_are_taken(two):
    run_id, _ = two
    page.plan_round(PAGE, requests=row(OWNER, op_start_00001=item(run_id, 'worker.start', 'w-a'), op_start_00002=item(run_id, 'worker.start', 'w-b')))
    rows = {r['id']: r for r in ops.Store(dispatcher.open_queue(run_id)).rows()}
    assert rows['op-start-00001']['state'] == 'applied' and rows['op-start-00002']['waiting'] == ['pc-b']
    assert wait_for(lambda: all(t['state'] == 'done' for t in dispatcher.open_queue(run_id).states()))


# ---- requests taken in by the main session, and waiting for the user ----

def saved(requests):
    """What db_list writes to a file: one document per line."""
    return ''.join(json.dumps({'notice': 'data', 'id': viewer, 'data': data, 'version': 1}, ensure_ascii=False) + '\n' for viewer, data in requests.items())


def test_the_session_takes_in_requests_at_once_and_writes_the_replies_when_no_updater_runs(two):
    run_id, _ = two
    requests = row(OWNER, op_set_0000001=item(run_id, 'worker.set', 'w-a', args={'concurrency': 3}), op_text_000001=item(run_id, 'request', text='it\'s "q"\u2028\nnext')) | {GUEST: {'op-gone-00001': None}}
    out = page.take(PAGE, saved(requests))
    assert {a['id'] for a in out['accepted']} == {'op-set-0000001', 'op-text-000001'}
    assert out['updater_running'] is False and [a['id'] for a in out['agent']] == ['op-text-000001'] and not live.requests_waiting()   # no notice of what the session was just told
    db = Artifact()
    assert not db.write(out['ops']) and db.data(f'status/{OWNER}')['op-set-0000001']['state'] == 'applied'
    plan = re.search(r'--ok ([0-9a-f]{8})', ' '.join(out['next']))[1]
    page.brief(PAGE, ok=plan)
    db.apply(PAGE)                                                       # the updater goes on from the versions written
    again = page.take(PAGE, saved(requests))                             # now an updater runs: it writes the replies
    assert again['updater_running'] is True and again['accepted'] == [] and 'ops' not in again and 'agent' not in again
    with pytest.raises(ValueError, match=re.escape(t('cli.page.take.form'))):
        page.take(PAGE, json.dumps(requests))


def test_a_request_shows_that_it_waits_for_the_answer_of_the_owner(two, tmp_path, monkeypatch):
    run_id, _ = two
    page.take_in(PAGE, requests=row(OWNER, op_ask_0000001=item(run_id, 'request', text='x'), op_start_00001=item(run_id, 'worker.set', 'w-a', args={'concurrency': 2}))
                 | row(GUEST, op_guest_00001=item(run_id, 'comment', text='y')))
    shown = lambda: {k: v['asking'] for doc in live.viewer_docs(PAGE, live.load_memory(PAGE), {run_id: ops.Store(dispatcher.open_queue(run_id)).rows()}).values() for k, v in doc.items()}
    assert set(shown().values()) == {''}
    dispatcher.ask(run_id, 'op-ask-0000001', 'Go on?')
    assert shown() == {'op-ask-0000001': 'Go on?', 'op-start-00001': '', 'op-guest-00001': ''}
    dispatcher.ask(run_id, 'op-ask-0000001', '')
    # without a question recorded, the state of the session itself tells
    agents = tmp_path / 'agents.json'
    agents.write_text(json.dumps([{'sessionId': 'sid-1', 'pid': 1, 'name': 'n', 'status': 'waiting', 'waitingFor': 'permission prompt'}]))
    monkeypatch.setenv('AGENT_FLEET_AGENTS_JSON', str(agents))
    monkeypatch.setattr(live, 'notify_target', lambda: 'sid-1')
    monkeypatch.setitem(live._session, 'key', None)
    assert shown() == {'op-ask-0000001': msg('msg.op.session_permission'), 'op-start-00001': '', 'op-guest-00001': ''}
    dispatcher.ask(run_id, 'op-ask-0000001', 'Go on?')
    dispatcher.reply(run_id, 'op-ask-0000001', 'done')
    assert shown()['op-ask-0000001'] == '' and live.questions(run_id) == {}
    for op_id, text in (('op-ask-0000001', 'cli.dispatcher.reply.closed'), ('op-start-00001', 'cli.dispatcher.reply.not_agent')):
        with pytest.raises(ValueError, match=re.escape(t(text, op=op_id))):
            dispatcher.ask(run_id, op_id, 'q')
