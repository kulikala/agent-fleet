"""The event ledger: one file per milestone, read and waited for by other programs."""
import json
import re
import threading
import time

import pytest

from helpers import setup_env, use_pc
from agent_fleet import config, dispatcher, events, ledger


@pytest.fixture
def shared(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch, 'pc-a')
    monkeypatch.delenv('AGENT_FLEET_EVENTS')
    return shared


def test_a_milestone_is_one_new_file_named_by_day_host_sequence_and_kind(shared):
    out = events.emit('work_stopped', 'Run one: task a stopped', 'run-1', {'reason': 'exit code 2', 'empty': ''})
    assert out['emitted'] and out['kind'] == 'work_stopped'
    [path] = (shared / 'ledger' / 'events').glob('*/*.json')
    assert re.fullmatch(r'\d{8}', path.parent.name) and path.name == 'pc-a_00000001_work_stopped.json' and out['id'] == path.stem
    record = json.loads(path.read_text())
    assert record == {'schema': 'agent-fleet.milestone/1', 'format': 1, 'kind': 'work_stopped', 'title': 'Run one: task a stopped', 'run_id': 'run-1',
                      'time': record['time'], 'host': 'pc-a', 'seq': 1, 'fields': {'reason': 'exit code 2'}}
    assert json.loads((shared / 'ledger' / 'events' / 'format.json').read_text()) == {'format': 1}
    assert events.emit('work_completed', 'done', 'run-1')['id'] == 'pc-a_00000002_work_completed'
    assert not list((shared / 'ledger' / 'events').rglob('*.tmp'))


def test_a_taken_name_is_never_overwritten_and_the_next_number_is_used(shared, monkeypatch):
    events.emit('change_detected', 'first', 'run-1')
    for path in (config.state_dir() / 'events').glob('*.json'):       # the counter of this machine was lost
        path.write_text('{"seq": 0}')
    assert events.emit('change_detected', 'second', 'run-1')['id'] == 'pc-a_00000002_change_detected'
    for path in (config.state_dir() / 'events').glob('*.json'):
        path.unlink()
    assert events.emit('work_stopped', 'third', 'run-1')['id'] == 'pc-a_00000003_work_stopped'
    assert [e['title'] for e in events.read()] == ['first', 'second', 'third']


def test_list_filters_by_run_and_time(shared, tmp_path, monkeypatch, capsys):
    events.emit('work_stopped', 'old', 'run-1')
    use_pc(tmp_path, monkeypatch, 'pc-b')
    events.emit('work_completed', 'other run', 'run-2')
    middle = events.now()
    time.sleep(.01)
    events.emit('change_detected', 'new', 'run-1')
    assert [e['id'].split('_')[0] for e in events.read()] == ['pc-a', 'pc-b', 'pc-b']
    assert [e['title'] for e in events.read(run_id='run-1')] == ['old', 'new']
    assert [e['title'] for e in events.read(since=middle)] == ['new']
    assert len(events.read(since='1h')) == 3
    capsys.readouterr()
    assert dispatcher.main(['events', 'list', '--run', 'run-2', '--json']) == 0
    assert [e['title'] for e in json.loads(capsys.readouterr().out)] == ['other run']
    assert dispatcher.main(['events', 'list', '--since', 'yesterday']) == 1 and '--since' in capsys.readouterr().err


def test_wait_returns_what_arrives_after_it_began(shared, capsys):
    events.emit('work_stopped', 'before the wait', 'run-1')
    threading.Timer(.2, lambda: events.emit('work_completed', 'other', 'run-2')).start()
    threading.Timer(.4, lambda: events.emit('work_completed', 'arrived', 'run-1')).start()
    out = events.wait(run_id='run-1', timeout=20, poll=.05)
    assert [e['title'] for e in out['events']] == ['arrived']
    assert events.wait(timeout=.2, poll=.05) == {'events': [], 'timeout': True}
    capsys.readouterr()
    assert dispatcher.main(['events', 'wait', '--timeout', '0.2']) == 0 and json.loads(capsys.readouterr().out)['timeout'] is True


def test_the_command_in_the_settings_gets_the_record_on_stdin(shared, tmp_path):
    got = tmp_path / 'got.jsonl'
    config.set_value('events', {'dir': 'shared:milestones', 'command': f'cat >> "{got}"'})
    out = events.emit('work_stopped', f'failed in {shared}/in', 'run-1', {'reason': 'x'})
    assert out['command'] == {'returncode': 0}
    record = json.loads(got.read_text())
    assert record['kind'] == 'work_stopped' and record['title'] == 'failed in shared:in' and record['seq'] == 1
    assert [p.name for p in (shared / 'milestones').glob('*/*.json')] == ['pc-a_00000001_work_stopped.json']
    config.set_value('events', {'dir': 'shared:milestones', 'command': 'exit 3'})
    assert events.emit('work_stopped', 'again', 'run-1')['command']['returncode'] == 3      # the milestone is written all the same
    assert len(events.read()) == 2


def test_a_failure_to_write_is_reported_and_never_raised(shared, monkeypatch):
    assert events.emit('Bad Kind', 'x')['emitted'] is False
    (shared / 'ledger').mkdir(exist_ok=True)
    (shared / 'ledger' / 'events').write_text('a file where the folder should be')
    out = events.emit('work_stopped', 'x', 'run-1')
    assert out['emitted'] is False and out['reason'] and str(shared) not in out['reason']
    monkeypatch.setenv('AGENT_FLEET_EVENTS', 'off')
    assert events.emit('work_stopped', 'x') == {'emitted': False, 'reason': 'events are off'}


def test_events_of_an_unknown_format_stop_the_reader(shared):
    events.emit('work_stopped', 'x', 'run-1')
    (shared / 'ledger' / 'events' / 'format.json').write_text('{"format": 2}')
    with pytest.raises(ledger.FormatError, match='Update agent-fleet'):
        events.read()
    out = events.emit('work_stopped', 'y', 'run-1')
    assert out['emitted'] is False and 'format' in out['reason']
    assert len(list((shared / 'ledger' / 'events').glob('*/*.json'))) == 1


def test_a_list_of_receivers_is_filtered_by_kind_and_a_failing_one_stops_nothing(shared, tmp_path):
    all_, some = tmp_path / 'all.jsonl', tmp_path / 'some.jsonl'
    config.set_value('events', {'command': ['exit 3', f'cat >> "{all_}"',
                                            {'command': f'cat >> "{some}"', 'kinds': ['work_completed']},
                                            {'command': 'sleep 30', 'timeout': .3}, {'kinds': []}]})
    began = time.monotonic()
    out = events.emit('work_stopped', 'x', 'run-1')
    assert time.monotonic() - began < 10
    assert out['emitted'] and 'command' not in out
    assert [(f['receiver'], f['returncode']) for f in out['receivers']] == [('events.command[1]', 3), ('events.command[4]', None), ('events.command[5]', None)]
    assert 'receivers' not in events.emit('work_stopped', 'again', 'run-1')       # reported once per kind
    assert [f['receiver'] for f in events.emit('work_completed', 'y', 'run-1')['receivers']] == ['events.command[1]', 'events.command[4]', 'events.command[5]']
    assert [json.loads(line)['title'] for line in all_.read_text().splitlines()] == ['x', 'again', 'y']
    assert [json.loads(line)['title'] for line in some.read_text().splitlines()] == ['y']
    assert len(events.read()) == 3


def test_plugin_folders_add_receivers_from_yaml_and_sinks(shared, tmp_path):
    plugin = tmp_path / 'plugin'
    (plugin / 'events').mkdir(parents=True)
    got, sunk = tmp_path / 'got.jsonl', tmp_path / 'sunk.txt'
    (plugin / 'events' / 'chat.yaml').write_text(f"- command: 'cat >> \"{got}\"'\n  kinds: [work_stopped]\n")
    (plugin / 'sink.py').write_text(f"""
def broken(record):
    raise RuntimeError('no')

def keep(record):
    with open({str(sunk)!r}, 'a') as fp:
        fp.write(record['title'] + '\\n')

SINKS = [broken, keep]
""")
    config.set_value('plugin_dirs', [str(plugin)])
    out = events.emit('work_stopped', f'in {shared}/x', 'run-1', run_name='test')
    assert out['receivers'] == [{'receiver': 'sink.py:broken', 'returncode': None, 'output': 'RuntimeError: no'}]
    events.emit('change_detected', 'later', 'run-1', run_name='test')
    assert json.loads(got.read_text())['title'] == 'in shared:x'
    assert sunk.read_text() == 'in shared:x\nlater\n'
    (plugin / 'plugin.yaml').write_text("runs: ['other-*']\n")                  # the folder is meant for other jobs
    events.emit('work_stopped', 'not mine', 'run-1', run_name='test')
    assert sunk.read_text() == 'in shared:x\nlater\n' and len(got.read_text().splitlines()) == 1
