"""The ledger and its fold. The sync between two copies (the synced folders of two machines) is imitated by copying files."""
import json
import random
import shutil
from pathlib import Path

import pytest

from agent_fleet import fold, ledger

DEFS = [{'id': 'a'}, {'id': 'b'}]


def sync(src, dst, skip=lambda path: False):
    """Copy the files that are in src and missing in dst (an imitation of folder sync). Files the machine of src deleted are deleted from dst too."""
    for path in (src / 'runs').rglob('*'):
        if path.is_file() and not path.name.startswith('.') and not skip(path):
            target = dst / path.relative_to(src)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
    for path in list((dst / 'runs').rglob('*')) if (dst / 'runs').exists() else []:
        if path.is_file() and not (src / path.relative_to(dst)).exists() and _writer(path) == src.name:
            path.unlink()


def _writer(path):
    try:
        return json.loads(path.read_text(encoding='utf-8')).get('host', '')
    except (OSError, ValueError):
        return ''


@pytest.fixture
def two(tmp_path):
    a, b = tmp_path / 'h1', tmp_path / 'h2'
    a.mkdir(), b.mkdir()
    return ledger.Ledger('run-1', 'h1', root=a), ledger.Ledger('run-1', 'h2', root=b)


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def state(lg):
    events, gaps = lg.read()
    return fold.fold(DEFS, ['r1', 'r2'], events), gaps


def test_append_creates_new_files_only(two, monkeypatch):
    """The ledger only creates new files. A written file never changes afterwards."""
    a, _ = two
    seen = {}
    for kind in ('worker.up', 'claim.offer', 'claim.start', 'task.note', 'task.done'):
        a.append(kind, task='a', runner='r1', claim='c1')
        now = tree(a.base)
        for name, data in seen.items():
            assert now[name] == data   # earlier files are not rewritten
        seen = now
    names = [n for n in seen if '/ev/' in n]
    assert len(names) == 5
    with pytest.raises(FileExistsError):
        ledger.create(a.base / names[0], {'x': 1})


def test_stale_counter_recovers(two):
    a, _ = two
    a.append('worker.up', runner='r1')
    a._counter_path().unlink()   # the local record is lost
    a._counter_path().parent.joinpath(a._counter_path().name).write_text('{"seq": 0, "lc": 0}')
    event = a.append('worker.up', runner='r1')
    assert event['seq'] == 2


def test_same_host_name_on_two_terminals_stops(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    monkeypatch.setenv('AGENT_FLEET_MACHINE_ID', 'term-a')
    ledger.Ledger('run-1', 'h1', root=root).append('worker.up', runner='r1')
    monkeypatch.setenv('AGENT_FLEET_MACHINE_ID', 'term-b')
    with pytest.raises(ValueError, match='another machine'):
        ledger.Ledger('run-1', 'h1', root=root).append('worker.up', runner='r1')


def test_lamport_clock_follows_reads(two):
    a, b = two
    for _ in range(5):
        a.append('task.note', task='a')
    sync(a.base, b.base)
    b.read()
    assert b.append('task.note', task='b')['lc'] == 6


def test_gap_is_detected_and_filled(two):
    a, b = two
    for _ in range(3):
        a.append('task.note', task='a')
    sync(a.base, b.base, skip=lambda p: p.name.startswith('h1_00000002'))
    _, gaps = b.read()
    assert gaps == {'h1': [2]}
    sync(a.base, b.base)
    assert b.read()[1] == {}


def offer_and_start(lg, task, runner, claim, prev=''):
    lg.read()
    lg.append('claim.offer', task=task, runner=runner, claim=claim, data={'prev': prev})
    return lg


def test_two_starts_same_winner_on_both_copies(two):
    """Even when both machines start because of sync delay, the holder of the claim is the same in either copy. The side that lost learns that it lost."""
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='ca', data={'prev': ''})
    b.append('claim.start', task='a', runner='r2', claim='cb', data={'prev': ''})
    sync(a.base, b.base), sync(b.base, a.base)
    sa, _ = state(a)
    sb, _ = state(b)
    win_a = sa['tasks']['a']['claim']
    assert win_a == sb['tasks']['a']['claim']
    loser = 'cb' if win_a == 'ca' else 'ca'
    assert fold.lost(sa['claims']['a'], loser) and fold.lost(sb['claims']['a'], loser)
    assert not fold.lost(sa['claims']['a'], win_a)


def test_loser_done_is_not_the_result_when_winner_done(two):
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='ca', data={'prev': ''})
    b.append('claim.start', task='a', runner='r2', claim='cb', data={'prev': ''})
    sync(a.base, b.base), sync(b.base, a.base)
    s, _ = state(a)
    winner = s['tasks']['a']['claim']
    a.append('task.done', task='a', runner='r1', claim='ca', data={'files': [{'path': 'x', 'sha256': 'A'}]})
    b.append('task.done', task='a', runner='r2', claim='cb', data={'files': [{'path': 'x', 'sha256': 'B'}]})
    sync(a.base, b.base), sync(b.base, a.base)
    for lg in (a, b):
        s, _ = state(lg)
        assert s['tasks']['a']['state'] == 'done'
        assert s['tasks']['a']['claim'] == winner
        assert s['tasks']['a']['files'][0]['sha256'] == ('A' if winner == 'ca' else 'B')


def test_paused_then_resumed_by_other(two):
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='c1', data={'prev': ''})
    a.append('task.paused', task='a', runner='r1', claim='c1', data={'memo': 'usage'})
    sync(a.base, b.base)
    s, _ = state(b)
    assert s['tasks']['a']['state'] == 'paused'
    assert s['claims']['a']['prev'] == 'c1'
    b.append('claim.start', task='a', runner='r2', claim='c2', data={'prev': 'c1'})
    s, _ = state(b)
    assert s['tasks']['a']['state'] == 'running' and s['tasks']['a']['runner'] == 'r2' and s['tasks']['a']['attempt'] == 2


def test_note_data_cannot_change_state(two):
    a, _ = two
    a.append('claim.start', task='a', runner='r1', claim='c1', data={'prev': ''})
    a.append('task.note', task='a', runner='r1', claim='c1', data={'state': 'done', 'runner': 'x', 'memo': 'm', 'step': 'read it'})
    s, _ = state(a)
    row = s['tasks']['a']
    assert row['state'] == 'running' and row['runner'] == 'r1' and row['memo'] == 'm' and row['step'] == 'read it'


def op_event(lg, op):
    return lg.append('op.accepted', data=op)


def test_retry_generation(two):
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='c1', data={'prev': ''})
    a.append('task.failed', task='a', runner='r1', claim='c1', data={'memo': 'x'})
    sync(a.base, b.base)
    events, _ = b.read()
    op_event(b, {'id': 'op-00000001', 'kind': 'task.retry', 'target': 'a', 'args': {}, 'seen': fold.seen_marks(events, 'a')})
    s, _ = state(b)
    assert s['tasks']['a']['state'] == 'pending' and s['tasks']['a']['gen'] == 1


def test_retry_ignored_when_task_moved_after_it(two):
    """When there is an event that the accepting machine had not seen when it accepted a retry, the retry has no effect."""
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='c1', data={'prev': ''})
    sync(a.base, b.base)
    events, _ = b.read()
    op_event(b, {'id': 'op-00000001', 'kind': 'task.retry', 'target': 'a', 'args': {}, 'seen': fold.seen_marks(events, 'a')})
    a.append('task.done', task='a', runner='r1', claim='c1', data={'files': []})
    sync(a.base, b.base), sync(b.base, a.base)
    for lg in (a, b):
        s, _ = state(lg)
        assert s['tasks']['a']['state'] == 'done' and s['tasks']['a']['gen'] == 0


def all_events(lg):
    return lg.read()[0]


def test_fold_is_order_independent_and_idempotent(two):
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='ca', data={'prev': ''})
    b.append('claim.start', task='a', runner='r2', claim='cb', data={'prev': ''})
    a.append('task.note', task='a', runner='r1', claim='ca', data={'cost_usd': 1})
    b.append('claim.offer', task='b', runner='r2', claim='cc', data={'prev': ''})
    a.append('task.done', task='a', runner='r1', claim='ca', data={'files': []})
    b.append('claim.yield', task='a', runner='r2', claim='cb')
    sync(a.base, b.base), sync(b.base, a.base)
    events = all_events(a)
    expected = fold.fold(DEFS, ['r1', 'r2'], events)
    rng = random.Random(1)
    for _ in range(20):
        shuffled = events[:]
        rng.shuffle(shuffled)
        shuffled.sort(key=fold.order)   # readers always sort in ledger order
        assert fold.fold(DEFS, ['r1', 'r2'], shuffled)['tasks'] == expected['tasks']
    assert fold.fold(DEFS, ['r1', 'r2'], all_events(b))['tasks'] == expected['tasks']
    assert fold.fold(DEFS, ['r1', 'r2'], events)['tasks'] == expected['tasks']   # reading twice gives the same


def random_events(rng, count):
    """Claim, state change and request events written by two machines. The logical clock goes back and forth between machines."""
    events, seq, clock = [], {'h1': 0, 'h2': 0}, 0
    for number in range(count):
        host = rng.choice(['h1', 'h2'])
        clock, seq[host] = max(1, clock + rng.choice([-2, 0, 1, 1])), seq[host] + 1
        event = {'host': host, 'seq': seq[host], 'lc': clock, 'at': f'2026-12-01T00:00:{number % 60:02d}+00:00', 'task': '', 'gen': 0, 'runner': 'r' + host[1], 'claim': '', 'data': {}}
        if rng.random() < .25:
            kind = rng.choice(['task.retry', 'task.rerun', 'task.skip', 'task.unskip', 'worker.add', 'worker.stop', 'fleet.start', 'fleet.stop'])
            target = 'w-new' if kind.startswith('worker.') else rng.choice('ab')
            args = {'task.rerun': {'id': f'{target}-{number}'}, 'worker.add': {'host': host, 'engine': 'shell'}}.get(kind, {})
            event.update(kind='op.accepted', data={'id': f'op-{number:08d}', 'kind': kind, 'target': target, 'args': args, 'taken_at': event['at'],
                                                   'seen': {h: rng.randint(0, n) for h, n in seq.items()}})
        else:
            event.update(kind=rng.choice(['claim.offer', 'claim.start', 'claim.withdraw', 'task.note', 'task.paused', 'task.done']), task=rng.choice('ab'), gen=rng.choice([0, 0, 1]),
                         claim=f'c{rng.randint(0, 6)}', data={'prev': rng.choice(['', 'c1', 'c2']), 'step': str(number)})
        events.append(event)
    return events


@pytest.mark.parametrize('seed', range(8))
def test_late_events_give_the_same_result_as_folding_everything(seed):
    """Events arriving in any order a few at a time give, each time, the same result as folding everything that arrived from the start."""
    rng = random.Random(seed)
    events = random_events(rng, 80)
    rng.shuffle(events)
    folder, arrived = fold.Folder(DEFS, ['r1', 'r2']), []
    while events:
        size = rng.choice([1, 3, 9])
        part, events = events[:size], events[size:]
        arrived += part
        folder.add(part)
        whole = fold.Folder(DEFS, ['r1', 'r2'])
        whole.add(sorted(arrived, key=fold.order))
        assert folder.state() == whole.state()
        assert folder.definitions == whole.definitions and folder.added == whole.added


def test_one_new_event_refolds_only_its_task(monkeypatch):
    folder = fold.Folder([{'id': f't{i}'} for i in range(50)], ['r1'])
    folder.state()
    done, real = [], fold._fold_task
    monkeypatch.setattr(fold, '_fold_task', lambda definition, *rest: done.append(definition['id']) or real(definition, *rest))
    folder.add([{'host': 'h1', 'seq': 1, 'lc': 1, 'at': '', 'kind': 'claim.start', 'task': 't7', 'gen': 0, 'runner': 'r1', 'claim': 'c', 'data': {'prev': ''}}])
    assert folder.state()['tasks']['t7']['state'] == 'running' and done == ['t7']


def test_done_is_never_overturned_by_later_events(two):
    a, b = two
    a.append('claim.start', task='a', runner='r1', claim='ca', data={'prev': ''})
    a.append('task.done', task='a', runner='r1', claim='ca', data={'files': []})
    sync(a.base, b.base)
    b.read()
    b.append('claim.start', task='a', runner='r2', claim='late', data={'prev': ''})   # started on a stale view
    sync(b.base, a.base)
    for lg in (a, b):
        s, _ = state(lg)
        assert s['tasks']['a']['state'] == 'done' and s['tasks']['a']['claim'] == 'ca'


def test_heartbeats_keep_last_three(two):
    a, _ = two
    for i in range(6):
        a.heartbeat('r1', {'i': i})
    a.heartbeat('r2', {'i': 9})
    files = sorted(p.name for p in (a.dir / 'hb').iterdir())
    assert len(files) == 4   # the newest 3 of r1 and 1 of r2
    assert a.heartbeats()[('h1', 'r1')]['data'] == {'i': 5}


def test_layout_has_no_folder_per_host(two):
    a, _ = two
    a.append('worker.up', runner='r1')
    a.heartbeat('r1', {})
    a.compact(final=True)
    folders = {p.relative_to(a.dir).parts[0] for p in a.dir.rglob('*') if p.is_file()}
    assert folders == {'owner', 'ev', 'hb', 'bundle'}
    assert not any(p.is_dir() and p.name == 'h1' for p in a.dir.rglob('*'))


def test_compact_then_remove_keeps_events_readable(two):
    a, b = two
    for _ in range(5):
        a.append('task.note', task='a')
    before = [e['seq'] for e in a.read()[0]]
    result = a.compact(threshold=3, keep_hours=0)
    assert result['bundled'] == 5
    result = a.compact(threshold=3, keep_hours=0)
    assert result['removed'] == 5
    fresh = ledger.Ledger('run-1', 'h1', root=a.base)
    assert [e['seq'] for e in fresh.read()[0]] == before
    assert fresh.read()[1] == {}
    sync(a.base, b.base)
    assert [e['seq'] for e in b.read()[0] if e['host'] == 'h1'] == before
    assert a.append('task.note', task='a')['seq'] == 6


def test_bundled_originals_are_not_opened(two, monkeypatch):
    """Originals that remain for a while after bundling are not opened even by a new process (opening them would make every command slow on a run with many events)."""
    a, _ = two
    for _ in range(4):
        a.append('task.note', task='a')
    a.compact(final=True)
    a.append('task.note', task='b')
    opened, real = [], ledger._read
    monkeypatch.setattr(ledger, '_read', lambda path: opened.append(Path(path).name) or real(path))
    events, gaps = ledger.Ledger('run-1', 'h1', root=a.base).read()
    assert [e['seq'] for e in events] == [1, 2, 3, 4, 5] and gaps == {}
    assert sorted(opened) == ['h1_00000001-00000004.json', 'h1_00000005_task.note_b.json']


def test_unreadable_event_is_not_treated_as_bundled(two):
    """An unreadable event is not counted as bundled; its original file stays."""
    a, _ = two
    for _ in range(3):
        a.append('task.note', task='a')
    path = next((a.dir / 'ev').rglob('h1_00000002_*.json'))
    text = path.read_text()
    path.write_text('')
    assert ledger.Ledger('run-1', 'h1', root=a.base).compact(final=True)['bundled'] == 1
    ledger.Ledger('run-1', 'h1', root=a.base).compact(threshold=99, keep_hours=0)
    path.write_text(text)
    assert [e['seq'] for e in ledger.Ledger('run-1', 'h1', root=a.base).read()[0]] == [1, 2, 3]
