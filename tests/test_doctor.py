"""`doctor`: what must hold on this machine before it joins a ledger."""
import json
import os
from types import SimpleNamespace

import pytest

from helpers import setup_env, write_config
from agent_fleet import config, dispatcher, doctor, ledger


def checks(result):
    return {item['check']: item for item in result['checks']}


def test_a_usable_setup_passes_and_leaves_nothing_behind(tmp_path, monkeypatch, capsys):
    shared = setup_env(tmp_path, monkeypatch)
    monkeypatch.delenv('AGENT_FLEET_LEDGER', raising=False)
    ledger.Ledger('run-1', 'host1').append('worker.up', runner='r1')
    monkeypatch.delenv('AGENT_FLEET_MACHINE_ID')
    before = sorted(str(p) for p in shared.rglob('*'))
    assert dispatcher.main(['doctor']) == 0
    found = checks(json.loads(capsys.readouterr().out))
    assert all(item['ok'] for item in found.values())
    assert {'config.file', 'config.host', 'roots.shared', 'ledger.place', 'ledger.writable', 'ledger.local', 'ledger.exclusive_link',
            'ledger.exclusive_create', 'ledger.files_local', 'ledger.format', 'work_dir', 'timer'} <= set(found)
    assert found['ledger.place']['detail'] == 'shared:ledger' and found['ledger.format']['detail'] == '1'
    assert sorted(str(p) for p in shared.rglob('*')) == before                      # the probe files are gone
    assert not (config.state_dir() / 'machine-id').exists() and not (tmp_path / 'local').exists()   # nothing is made on this machine


def test_missing_settings_fail_with_the_command_to_run(capsys):
    assert dispatcher.main(['doctor']) == 1
    found = checks(json.loads(capsys.readouterr().out))
    assert not found['config.host']['ok'] and 'config set host' in found['config.host']['detail']
    assert not found['ledger.place']['ok'] and 'config set ledger' in found['ledger.place']['detail']
    assert 'ledger.writable' not in found


def test_a_root_that_is_not_there_and_a_folder_that_cannot_be_written_fail(tmp_path, monkeypatch):
    locked = tmp_path / 'locked'
    locked.mkdir()
    write_config(config.config_path(), host='pc-a', roots={'gone': str(tmp_path / 'gone'), 'locked': str(locked)}, ledger='locked:ledger')
    locked.chmod(0o500)
    try:
        found = checks(doctor.run())
    finally:
        locked.chmod(0o700)
    assert not found['roots.gone']['ok'] and found['roots.locked']['ok']
    assert not found['ledger.writable']['ok'] and found['ledger.writable']['detail']
    if os.geteuid() == 0:
        pytest.skip('the superuser can write anywhere')


def test_a_folder_that_keeps_files_online_only_is_found(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    ledger.Ledger('run-1', 'host1').append('worker.up', runner='r1')
    monkeypatch.setattr(doctor, '_placeholder', lambda info: True)
    found = checks(doctor.run())
    assert not found['ledger.local']['ok'] and not found['ledger.files_local']['ok']
    assert 'online-only' in found['ledger.files_local']['detail']


def test_a_small_file_without_blocks_is_not_online_only():
    """NTFS keeps a small file in its record, so WSL reports no blocks for a file that is on this machine."""
    info = lambda size, blocks, flags=0: SimpleNamespace(st_size=size, st_blocks=blocks, st_flags=flags)
    assert not doctor._placeholder(info(442, 0)) and not doctor._placeholder(info(9000, 24))
    assert doctor._placeholder(info(9000, 0)) and doctor._placeholder(info(442, 0, 0x40000000))


def test_a_folder_where_a_taken_name_can_be_created_again_is_found(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    real = ledger.create

    def careless(path, data, scrub=True):            # a file system that lets a second writer take the same name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path
    monkeypatch.setattr(ledger, 'create', careless)
    found = checks(doctor.run())
    monkeypatch.setattr(ledger, 'create', real)
    assert not found['ledger.exclusive_link']['ok'] and found['ledger.exclusive_create']['ok']
    assert doctor.run()['ok']


def test_a_ledger_of_an_unknown_format_is_reported(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / 'ledger').mkdir()
    (shared / 'ledger' / 'format.json').write_text('{"format": 7}')
    found = checks(doctor.run())
    assert not found['ledger.format']['ok'] and 'Update agent-fleet' in found['ledger.format']['detail']


def test_a_ledger_below_the_home_folder_is_said_to_be_local_to_this_machine(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch)
    monkeypatch.delenv('AGENT_FLEET_LEDGER', raising=False)
    assert dispatcher.main(['doctor']) == 0
    assert json.loads(capsys.readouterr().out)['warnings'] == []                    # a place below a root: nothing to say
    assert dispatcher.main(['config', 'set', 'ledger', '~/fleet/ledger']) == 0      # allowed: one machine can work alone
    out = json.loads(capsys.readouterr().out)
    assert 'other machines cannot join' in out['warning'] and '<root>:<relative>' in out['warning'] and '~/fleet/ledger' in out['warning']
    assert dispatcher.main(['doctor']) == 0                                         # a warning, not a failure
    found = json.loads(capsys.readouterr().out)
    assert found['ok'] and [w['check'] for w in found['warnings']] == ['ledger.place'] and 'other machines cannot join' in found['warnings'][0]['detail']
    assert dispatcher.main(['config', 'set', 'ledger', 'shared:ledger']) == 0
    assert 'warning' not in json.loads(capsys.readouterr().out)
