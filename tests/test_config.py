"""Settings of this machine: where they are, the keys, environment overrides and the `config` command."""
import json

import pytest
import yaml

from agent_fleet import config, dispatcher, names


def cli(capsys, *args, code=0):
    capsys.readouterr()
    assert dispatcher.main([str(a) for a in args]) == code
    out = capsys.readouterr()
    return json.loads(out.out) if code == 0 else out.err


def test_the_settings_file_follows_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_CONFIG', str(tmp_path / 'given' / 'c.yaml'))
    assert config.config_path() == tmp_path / 'given' / 'c.yaml' and config.config_dir() == tmp_path / 'given'
    monkeypatch.delenv('AGENT_FLEET_CONFIG')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    assert config.config_path() == tmp_path / 'xdg' / 'agent-fleet' / 'config.yaml'
    monkeypatch.delenv('XDG_CONFIG_HOME')
    assert config.config_path() == tmp_path / 'home' / '.config' / 'agent-fleet' / 'config.yaml'   # conftest moved the home folder
    assert config.state_dir() == tmp_path / '.fleet-state' / 'agent-fleet'
    monkeypatch.delenv('XDG_STATE_HOME')
    assert config.state_dir() == tmp_path / 'home' / '.local' / 'state' / 'agent-fleet'
    assert config.work_dir() == tmp_path / 'home' / '.local' / 'share' / 'agent-fleet' / 'work'


def test_set_get_unset_keep_one_yaml_file(tmp_path, capsys):
    assert config.load() == {}
    assert cli(capsys, 'config', 'set', 'host', 'mac-1') == {'host': 'mac-1'}
    cli(capsys, 'config', 'set', 'roots.shared', '~/Shared')
    cli(capsys, 'config', 'set', 'roots.team', str(tmp_path / 'team'))
    cli(capsys, 'config', 'set', 'language', 'ja')
    cli(capsys, 'config', 'set', 'work_dir', str(tmp_path / 'work'))
    assert yaml.safe_load(config.config_path().read_text()) == {
        'host': 'mac-1', 'roots': {'shared': '~/Shared', 'team': str(tmp_path / 'team')}, 'language': 'ja', 'work_dir': str(tmp_path / 'work')}
    assert cli(capsys, 'config', 'get', 'roots.shared') == {'roots.shared': '~/Shared'}
    assert config.roots() == {'shared': tmp_path / 'home' / 'Shared', 'team': tmp_path / 'team'}
    assert config.host() == 'mac-1' and config.language() == 'ja' and config.work_dir() == tmp_path / 'work'
    cli(capsys, 'config', 'unset', 'roots.team')
    assert config.roots() == {'shared': tmp_path / 'home' / 'Shared'}
    shown = cli(capsys, 'config', 'show')
    assert shown['file'] == str(config.config_path()) and shown['settings']['host'] == 'mac-1' and shown['state'] == str(config.state_dir())


@pytest.mark.parametrize('key, value', [
    ('host', 'a/b'), ('host', '.x'), ('host', 'pc 1'), ('host', '\u7d4c\u7406'),
    ('language', 'x'), ('language', '../ja'),
    ('ledger', '/abs/ledger'), ('ledger', 'relative/ledger'), ('ledger', 'shared:../up'), ('events', '/abs'),
    ('roots.c', '/x'), ('roots.shared', 'relative'), ('roots.a/b', '/x'),
    ('work_dir', 'relative'), ('unknown', 'x'), ('', 'x'),
])
def test_values_that_would_break_the_tool_are_refused(capsys, key, value):
    assert 'agent-fleet:' in cli(capsys, 'config', 'set', key, value, code=1)
    assert config.load() == {}


def test_environment_overrides_the_file(monkeypatch, tmp_path, capsys):
    cli(capsys, 'config', 'set', 'host', 'from-file')
    cli(capsys, 'config', 'set', 'language', 'ja')
    monkeypatch.setenv('AGENT_FLEET_HOST', 'from-env')
    monkeypatch.setenv('AGENT_FLEET_LANG', 'en')
    assert config.host() == 'from-env' and config.language() == 'en'
    assert cli(capsys, 'config', 'show')['env'] == {'AGENT_FLEET_CONFIG': str(config.config_path()), 'AGENT_FLEET_HOST': 'from-env', 'AGENT_FLEET_LANG': 'en'}
    monkeypatch.setenv('AGENT_FLEET_HOST', 'bad name')
    with pytest.raises(ValueError, match='config set host'):
        config.host()


def test_a_machine_without_a_name_is_told_the_command(capsys):
    with pytest.raises(ValueError, match='agent-fleet config set host <name>'):
        config.host()


def test_setting_the_ledger_states_the_trust_premise(capsys):
    cli(capsys, 'config', 'set', 'roots.shared', '~/Shared')
    out = cli(capsys, 'config', 'set', 'ledger', 'shared:fleet/ledger')
    assert out['ledger'] == 'shared:fleet/ledger' and 'anyone who can write to the ledger folder' in out['note']
    assert 'note' not in cli(capsys, 'config', 'set', 'host', 'mac-1')


def test_events_is_a_place_or_a_folder_with_a_command(capsys):
    cli(capsys, 'config', 'set', 'events', '~/events')
    assert config.events_setting() == ('~/events', '')
    config.set_value('events', {'dir': 'shared:ev', 'command': 'cat > /dev/null'})
    assert config.events_setting() == ('shared:ev', 'cat > /dev/null')


def test_machine_id_is_made_once_per_state_folder(monkeypatch, tmp_path):
    first = config.machine_id()
    assert len(first) == 32 and config.machine_id() == first
    assert (config.state_dir() / 'machine-id').read_text().strip() == first
    assert [p.name for p in config.state_dir().iterdir()] == ['machine-id']         # no temporary file is left
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'another-machine'))
    assert config.machine_id() != first
    monkeypatch.setenv('AGENT_FLEET_MACHINE_ID', 'given')
    assert config.machine_id() == 'given'


def test_a_broken_settings_file_is_reported_with_its_path(capsys):
    config.config_path().parent.mkdir(parents=True)
    config.config_path().write_text('- a list\n')
    with pytest.raises(ValueError, match='must be a mapping'):
        config.load()
    config.config_path().write_text('host: [\n')
    assert str(config.config_path()) in cli(capsys, 'config', 'show', code=1)


def test_names_come_from_one_module():
    assert names.TOOL == 'agent-fleet' and names.env('HOST') == 'AGENT_FLEET_HOST'
    assert names.STATUS_SCHEMA == 'agent-fleet.status/1' and names.PACK_PREFIX == 'fdz1:' and names.LEDGER_FORMAT == 1
