"""The ledger's format number, and the names that may be used in shared records."""
import json

import pytest

from helpers import make, other_host, setup_env
from agent_fleet import dispatcher, job, ledger, ops
from agent_fleet.queue import Queue


def files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob('*') if p.is_file())


def test_a_new_ledger_records_its_format_and_every_event_carries_it(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    root = tmp_path / 'shared' / 'ledger'
    assert json.loads((root / 'format.json').read_text()) == {'format': 1}
    q.next('r1')
    events = [json.loads(p.read_text()) for p in (q.ledger.dir / 'ev').rglob('*.json')]
    assert events and all(e['format'] == 1 for e in events)
    assert json.loads(next((q.ledger.dir / 'def').glob('*.json')).read_text())['format'] == 1


def test_a_ledger_of_a_newer_format_is_neither_written_nor_read(tmp_path, monkeypatch, capsys):
    q = make(tmp_path, monkeypatch)
    root = tmp_path / 'shared' / 'ledger'
    (root / 'format.json').write_text('{"format": 2}')
    before = files(root)
    with pytest.raises(ledger.FormatError, match='Update agent-fleet'):
        q.next('r1')
    with pytest.raises(ledger.FormatError):
        ledger.Ledger('run-new', 'host1').append('worker.up', runner='r1')
    with pytest.raises(ledger.FormatError):
        q.ledger.heartbeat('r1', {'alive': True})
    assert files(root) == before                                             # nothing was written
    assert dispatcher.main(['runs']) == 1
    err = capsys.readouterr().err
    assert 'format 2' in err and 'nothing was written' in err and str(tmp_path) not in err


def test_an_event_of_a_newer_format_stops_the_reader(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    q.next('r1')
    path = sorted((q.ledger.dir / 'ev').rglob('*.json'))[-1]
    event = json.loads(path.read_text())
    newer = path.with_name(path.name.replace(f'_{event["seq"]:08d}_', f'_{event["seq"] + 1:08d}_'))
    newer.write_text(json.dumps(event | {'seq': event['seq'] + 1, 'format': 2}))
    with pytest.raises(ledger.FormatError):
        Queue(q.run_id, host='host1').states()


def test_a_half_synced_format_file_asks_to_wait(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / 'ledger').mkdir()
    (shared / 'ledger' / 'format.json').write_text('{"form')
    with pytest.raises(ledger.FormatError, match='syncing'):
        ledger.Ledger('run-1', 'host1').append('worker.up', runner='r1')


@pytest.mark.parametrize('change', [
    {'runners': [{'name': 'a/b', 'host': 'host1', 'engine': 'shell'}]},
    {'runners': [{'name': '-rf', 'host': 'host1', 'engine': 'shell'}]},
    {'runners': [{'name': 'r1', 'host': 'pc one', 'engine': 'shell'}]},
    {'runners': [{'name': 'r1', 'host': '../x', 'engine': 'shell'}]},
    {'runners': [{'name': '\u30ef\u30fc\u30ab\u30fc', 'host': 'host1', 'engine': 'shell'}]},
    {'tasks': {'list': [{'id': 'a;b'}]}},
    {'tasks': {'list': [{'id': '.hidden'}]}},
    {'tasks': {'list': [{'id': 'a b'}]}},
])
def test_names_in_a_job_use_letters_digits_dot_underscore_and_hyphen(tmp_path, monkeypatch, change):
    with pytest.raises(job.ValidationError):
        make(tmp_path, monkeypatch, **change)


def test_good_names_pass(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, runners=[{'name': 'w.1_a-b', 'host': 'host1', 'engine': 'shell'}], tasks={'list': [{'id': '2026.Q1_a-b'}]})
    assert q.next('w.1_a-b')['id'] == '2026.Q1_a-b'


@pytest.mark.parametrize('field, value', [('host', '../../etc'), ('task', 'a; rm -rf x'), ('runner', '$(id)'), ('host', 'pc one')])
def test_ledger_records_with_unusable_names_are_ignored_with_a_warning(tmp_path, monkeypatch, capsys, field, value):
    q = make(tmp_path, monkeypatch)
    q.next('r1')
    path = sorted((q.ledger.dir / 'ev').rglob('*.json'))[-1]
    event = json.loads(path.read_text())
    forged = event | {'seq': event['seq'] + 1, 'lc': event['lc'] + 1, 'kind': 'task.done', field: value}
    path.with_name(path.name.replace(f'_{event["seq"]:08d}_', f'_{event["seq"] + 1:08d}_')).write_text(json.dumps(forged))
    capsys.readouterr()
    fresh = other_host(q, 'host1')
    states = fresh.states()
    assert [t['state'] for t in states][0] == 'running' and value not in json.dumps(states)
    err = capsys.readouterr().err
    assert 'ignored a ledger record' in err and err.count('ignored') == 1


@pytest.mark.parametrize('kind, target, args', [
    ('worker.add', 'a/b', {'host': 'host1', 'engine': 'shell'}),
    ('worker.add', 'new', {'host': 'pc one', 'engine': 'shell'}),
    ('worker.add', '-x', {'host': 'host1', 'engine': 'shell'}),
    ('task.rerun', 'a', {'id': '../a'}),
])
def test_requests_with_unusable_names_are_rejected(tmp_path, monkeypatch, kind, target, args):
    q = make(tmp_path, monkeypatch)
    doc = {'id': ops.new_id(), 'kind': kind, 'target': target, 'args': args}
    [outcome] = ops.Store(q).sync([{'id': doc['id'], 'data': doc}])['outcomes']
    assert outcome['state'] == 'rejected'
