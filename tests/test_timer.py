"""The timer files and the launcher. Files are written below tmp_path only; launchctl and systemctl are never called."""
import os
import plistlib
import subprocess

import pytest

from helpers import SCRIPTS, setup_env
from agent_fleet import config, dispatcher, localstop, names, shim, timer


@pytest.fixture
def calls(tmp_path, monkeypatch):
    """Record the calls to the timer services in place of making them."""
    made = []

    def fake(name):
        def run(*args, timeout=60):
            made.append((name, *args))
            return subprocess.CompletedProcess(args, 0 if args[0] not in ('print', 'is-active') else 1, '', '')
        return run
    monkeypatch.setattr(timer, '_launchctl', fake('launchctl'))
    monkeypatch.setattr(timer, '_systemctl', fake('systemctl'))
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
    (tmp_path / 'opt/tools/bin').mkdir(parents=True)
    monkeypatch.setattr(timer, 'passing_folders', lambda: [])   # the folders of the tests are temporary ones
    monkeypatch.setenv('PATH', f'{tmp_path}/opt/tools/bin:' + os.environ['PATH'])
    monkeypatch.setenv('SECRET_TOKEN', 'do-not-record')
    setup_env(tmp_path, monkeypatch, 'pc-a')
    return made


def test_launcher_is_in_the_state_folder_and_runs_the_skill(calls, tmp_path):
    path = shim.ensure()
    assert path == config.state_dir() / 'bin' / 'agent-fleet' and os.access(path, os.X_OK)
    assert (config.state_dir() / 'skill-location').read_text().strip() == str(SCRIPTS / 'agent-fleet')
    done = subprocess.run([str(path), '--version'], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and names.VERSION in done.stdout, done.stderr


def test_launcher_finds_the_newest_install_when_the_remembered_one_is_gone(calls, tmp_path):
    """Two fake installs in the places the installers use; the launcher picks the higher version and remembers it."""
    home = tmp_path / 'fake-home'
    for place, version in (('.claude/skills/dispatch-tasks', '0.9.0'), ('.claude/plugins/cache/market/agent-fleet/1.2.0/skills/dispatch-tasks', '1.10.0'),
                           ('.agents/skills/dispatch-tasks', '1.9.3')):
        scripts = home / place / 'scripts'
        (scripts / 'agent_fleet').mkdir(parents=True)
        (scripts / 'agent_fleet' / 'VERSION').write_text(version + '\n')
        (scripts / 'agent-fleet').write_text(f'#!/bin/sh\necho "{version} $XDG_STATE_HOME $*"\n')
        (scripts / 'agent-fleet').chmod(0o755)
    launcher = shim.ensure()
    record = config.state_dir() / 'skill-location'
    record.write_text(str(tmp_path / 'removed' / 'scripts' / 'agent-fleet') + '\n')
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'XDG_STATE_HOME': '/somewhere/else'}
    done = subprocess.run([str(launcher), 'tend', '--x'], capture_output=True, text=True, env=env, timeout=30)
    assert done.stdout.strip() == f'1.10.0 {config.state_dir().parent} tend --x', done.stderr   # the launcher's own state folder is used
    assert record.read_text().strip() == str(home / '.claude/plugins/cache/market/agent-fleet/1.2.0/skills/dispatch-tasks/scripts/agent-fleet')
    # AGENT_FLEET_HOME names a skill folder that is in none of the known places
    record.write_text('gone\n')
    other = tmp_path / 'custom' / 'agent-fleet'
    (other / 'scripts' / 'agent_fleet').mkdir(parents=True)
    (other / 'scripts' / 'agent_fleet' / 'VERSION').write_text('2.0.0\n')
    (other / 'scripts' / 'agent-fleet').write_text('#!/bin/sh\necho custom\n')
    (other / 'scripts' / 'agent-fleet').chmod(0o755)
    done = subprocess.run([str(launcher)], capture_output=True, text=True, env=env | {'AGENT_FLEET_HOME': str(other)}, timeout=30)
    assert done.stdout.strip() == 'custom'
    # nothing installed: the launcher says what to do
    record.write_text('gone\n')
    done = subprocess.run([str(launcher)], capture_output=True, text=True, env={'HOME': str(tmp_path / 'empty'), 'PATH': '/usr/bin:/bin'}, timeout=30)
    assert done.returncode == 127 and 'AGENT_FLEET_HOME' in done.stderr


def test_launcher_carries_the_settings_file_it_was_made_with(calls, tmp_path, monkeypatch):
    """A command started through the launcher reads the settings of the machine that made it, whatever the caller's environment says."""
    home = tmp_path / 'fake-home'
    scripts = home / '.claude/skills/dispatch-tasks/scripts'
    (scripts / 'agent_fleet').mkdir(parents=True)
    (scripts / 'agent_fleet' / 'VERSION').write_text('1.0.0\n')
    (scripts / 'agent-fleet').write_text('#!/bin/sh\necho "config=${AGENT_FLEET_CONFIG-unset}"\n')
    (scripts / 'agent-fleet').chmod(0o755)

    def run(**extra):
        shim.record_path().write_text(str(scripts / 'agent-fleet') + '\n')
        env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', **extra}
        return subprocess.run([str(shim.launcher_path())], capture_output=True, text=True, env=env, timeout=30).stdout.strip()

    odd = tmp_path / 'my "settings" $HOME' / 'config.yaml'
    monkeypatch.setenv('AGENT_FLEET_CONFIG', str(odd))
    shim.ensure()
    assert run() == f'config={odd}' and run(AGENT_FLEET_CONFIG='/somewhere/else.yaml') == f'config={odd}'
    monkeypatch.delenv('AGENT_FLEET_CONFIG')                                       # made without one: the caller's value is left as it is
    shim.ensure()
    assert 'AGENT_FLEET_CONFIG' not in shim.launcher_path().read_text()
    assert run() == 'config=unset' and run(AGENT_FLEET_CONFIG='/somewhere/else.yaml') == 'config=/somewhere/else.yaml'


def test_shim_command_puts_a_command_on_a_folder_of_path(calls, tmp_path, capsys):
    folder = tmp_path / 'bin'
    folder.mkdir()
    assert dispatcher.main(['shim', '--dir', str(folder)]) == 0
    out = __import__('json').loads(capsys.readouterr().out)
    assert out['launcher'] == str(shim.launcher_path()) and out['command'] == str(folder / 'agent-fleet') and out['version'] == names.VERSION
    assert str(shim.launcher_path()) in (folder / 'agent-fleet').read_text() and os.access(folder / 'agent-fleet', os.X_OK)
    assert dispatcher.main(['shim', '--dir', str(folder)]) == 0                    # its own file may be written again
    (folder / 'agent-fleet').write_text('#!/bin/sh\necho something else\n')
    assert dispatcher.main(['shim', '--dir', str(folder)]) == 1                    # another program's file is left alone
    assert 'something else' in (folder / 'agent-fleet').read_text()


def test_launchd_agent_runs_the_launcher_every_two_minutes(calls, tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    files = timer.files()
    path = tmp_path / 'home' / 'Library' / 'LaunchAgents' / 'local.agent-fleet.tend.plist'
    assert set(files) == {str(shim.launcher_path()), str(path)}
    plist = plistlib.loads(files[str(path)].encode())
    assert plist['Label'] == 'local.agent-fleet.tend' and plist['StartInterval'] == 120
    assert plist['ProgramArguments'] == [str(shim.launcher_path()), 'tend']
    assert set(plist['EnvironmentVariables']) == {'PATH', 'HOME', 'AGENT_FLEET_CONFIG'}        # nothing else of the shell's environment
    assert plist['EnvironmentVariables']['AGENT_FLEET_CONFIG'] == str(config.config_path())
    assert f'{tmp_path}/opt/tools/bin' in plist['EnvironmentVariables']['PATH'] and 'do-not-record' not in files[str(path)]
    assert not path.exists() and not shim.launcher_path().exists()                  # showing writes nothing


def test_systemd_units_run_the_launcher_every_two_minutes(calls, tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'systemd')
    files = timer.files()
    folder = tmp_path / 'home' / '.config' / 'systemd' / 'user'
    assert set(files) == {str(shim.launcher_path()), str(folder / 'agent-fleet-tend.service'), str(folder / 'agent-fleet-tend.timer')}
    service, clock = files[str(folder / 'agent-fleet-tend.service')], files[str(folder / 'agent-fleet-tend.timer')]
    assert f'ExecStart="{shim.launcher_path()}" tend' in service and 'OnCalendar=*:0/2' in clock
    env = [line for line in service.splitlines() if line.startswith('Environment=')]
    assert [line.split('=')[1].strip('"') for line in env] == ['PATH', 'HOME', 'AGENT_FLEET_CONFIG'] and 'do-not-record' not in service


def test_timer_show_prints_every_file_before_anything_is_written(calls, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    assert dispatcher.main(['timer', 'show']) == 0
    out = capsys.readouterr().out
    assert 'kind: launchd' in out and 'state: not-installed' in out and '<key>StartInterval</key>' in out and '#!/bin/sh' in out
    assert f'AGENT_FLEET_CONFIG={config.config_path()}' in out
    assert not (tmp_path / 'home' / 'Library').exists() and not config.state_dir().exists()
    assert [c for c in calls if c[1] not in ('print', 'is-active')] == []


def test_install_writes_the_files_and_asks_the_service_to_load_them(calls, tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    out = timer.install()
    path = tmp_path / 'home' / 'Library' / 'LaunchAgents' / 'local.agent-fleet.tend.plist'
    assert out['installed'] and out['kind'] == 'launchd' and path.exists() and shim.launcher_path().exists()
    domain = f'gui/{os.getuid()}'
    assert calls[-2:] == [('launchctl', 'bootout', f'{domain}/local.agent-fleet.tend'), ('launchctl', 'bootstrap', domain, str(path))]
    removed = timer.remove()
    assert not path.exists() and calls[-1] == ('launchctl', 'bootout', f'{domain}/local.agent-fleet.tend')
    assert removed['removed'] == [str(path), str(shim.launcher_path()), str(shim.record_path())] and removed['kept'] == []
    assert not shim.launcher_path().exists() and not shim.record_path().exists() and not shim.launcher_path().parent.exists()
    assert removed['stop']['stopped'] == 'all' and localstop.stopped()            # removing the timer also stops this machine
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'systemd')
    localstop.resume(everything=True)
    assert timer.install()['installed']
    folder = tmp_path / 'home' / '.config' / 'systemd' / 'user'
    assert (folder / 'agent-fleet-tend.timer').exists() and calls[-1] == ('systemctl', 'enable', '--now', 'agent-fleet-tend.timer')
    removed = timer.remove()
    assert not list(folder.glob('*')) and ('systemctl', 'disable', '--now', 'agent-fleet-tend.timer') in calls
    assert str(shim.launcher_path()) in removed['removed'] and not shim.launcher_path().exists()


@pytest.mark.parametrize('which', ['launchd', 'systemd', 'loop'])
def test_a_stopped_machine_gets_no_timer_until_it_is_resumed(calls, monkeypatch, which):
    """After timer remove the machine is stopped: install says so, in the same way for every kind of timer."""
    monkeypatch.setenv('AGENT_FLEET_TIMER', which)
    monkeypatch.setattr(timer, 'start_loop', lambda: None)
    assert timer.install()['installed']
    timer.remove()
    before = len(calls)
    out = timer.install()
    assert out['installed'] is False and out['kind'] == which and 'agent-fleet resume --all' in out['reason'] and 'written' not in out
    assert [c for c in calls[before:] if c[1] not in ('print', 'is-active')] == [] and not shim.launcher_path().exists()
    localstop.resume(everything=True)
    assert timer.install()['installed']


def test_without_a_timer_service_the_loop_is_used(calls, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'loop')
    started = []
    monkeypatch.setattr(timer, 'start_loop', lambda: started.append(1))
    assert set(timer.files()) == {str(shim.launcher_path())}
    out = timer.install()
    assert out['installed'] and 'tend --loop' in out['note'] and started == [1]
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'off')
    assert timer.install()['installed'] is False and timer.state() == 'off'


def test_removing_the_loop_timer_removes_the_launcher_too(calls, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'loop')
    monkeypatch.setattr(timer, 'start_loop', lambda: None)
    assert str(shim.launcher_path()) in timer.install()['written']
    removed = timer.remove()
    assert removed['removed'] == [str(shim.launcher_path()), str(shim.record_path())] and removed['kept'] == []
    assert not shim.launcher_path().exists()
    again = timer.remove()                                                         # nothing is left to remove
    assert again['removed'] == [] and again['kept'] == []
    assert shim.command() == [str(shim.launcher_path())] and shim.launcher_path().exists()   # made again when something needs it


def test_the_launcher_stays_while_a_command_made_by_shim_runs_it(calls, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    folder, other = tmp_path / 'bin', tmp_path / 'other'
    folder.mkdir()
    other.mkdir()
    shim.install(str(folder))
    shim.install(str(other))
    (other / 'agent-fleet').write_text('#!/bin/sh\necho something else\n')      # no longer the command shim made
    timer.install()
    assert dispatcher.main(['timer', 'remove']) == 0
    out = __import__('json').loads(capsys.readouterr().out)
    plist = tmp_path / 'home' / 'Library' / 'LaunchAgents' / 'local.agent-fleet.tend.plist'
    assert out['removed'] == [str(plist)] and shim.launcher_path().exists() and shim.record_path().exists()
    assert [item['path'] for item in out['kept']] == [str(shim.launcher_path()), str(shim.record_path())]
    assert all(str(folder / 'agent-fleet') in item['reason'] and str(other) not in item['reason'] for item in out['kept'])
    assert (folder / 'agent-fleet').exists()                                       # the command the user placed is not touched
    (folder / 'agent-fleet').unlink()
    removed = timer.remove()
    assert removed['removed'] == [str(shim.launcher_path()), str(shim.record_path()), str(shim.commands_path())] and removed['kept'] == []
    assert not shim.launcher_path().exists() and not shim.commands()


def test_recorded_path_keeps_only_folders_that_last(calls, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    kept_a, kept_b = tmp_path / 'tools a/bin', home / '.local/bin'
    session, temporary, linked = home / '.claude/session-1/bin', tmp_path / 'temp/run-7/bin', tmp_path / 'linked'
    for folder in (kept_a, kept_b, session, temporary):
        folder.mkdir(parents=True)
    linked.symlink_to(temporary)                                                  # a link into a temporary folder does not last either
    (tmp_path / 'a-file').write_text('')
    monkeypatch.setattr(timer, 'passing_folders', lambda: [home / '.claude', tmp_path / 'temp'])
    entries = [kept_b, session, tmp_path / 'missing/bin', kept_a, temporary, linked, tmp_path / 'a-file', 'relative/bin', '', kept_b, home / '.claude', tmp_path / 'temp']
    monkeypatch.setenv('PATH', os.pathsep.join(map(str, entries)))
    assert timer.environment()['PATH'] == f'{kept_b}{os.pathsep}{kept_a}'           # in the order of PATH, each once
    monkeypatch.setenv('PATH', str(session))
    assert timer.environment()['PATH'] == '/usr/local/bin:/usr/bin:/bin'           # nothing lasting: the plain default


def test_session_and_temporary_folders_do_not_last(tmp_path):
    import tempfile
    from pathlib import Path
    assert tmp_path / 'home' / '.claude' in timer.passing_folders() and Path(tempfile.gettempdir()) in timer.passing_folders()
    (tmp_path / 'bin').mkdir()
    assert timer.lasting(str(tmp_path / 'bin')) is False                            # pytest's folders are below the system's temporary folder
    assert timer.lasting('/usr/bin') is True and timer.lasting('/no/such/folder') is False


@pytest.mark.parametrize('which', ['launchd', 'systemd'])
def test_the_period_is_a_setting_and_a_timer_installed_with_another_is_reported(calls, monkeypatch, capsys, which):
    from agent_fleet import doctor
    monkeypatch.setenv('AGENT_FLEET_TIMER', which)
    assert timer.installed_seconds() is None and timer.mismatch() == ''
    assert timer.install()['installed'] and timer.installed_seconds() == 120
    for seconds in (30, 300, 420, 3600):
        config.set_value('timer_seconds', seconds)
        assert f'every {timer.installed_seconds()} seconds' in timer.mismatch() and timer.show()['mismatch'] in timer.show_text()
        assert [w for w in doctor.run()['warnings'] if w['check'] == 'timer.period']
        timer.install()
        assert timer.installed_seconds() == seconds and timer.mismatch() == ''
        assert 'mismatch' not in timer.show()


def test_systemd_uses_an_elapsed_time_for_periods_the_clock_cannot_express(calls, monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'systemd')
    for seconds, line in ((600, 'OnCalendar=*:0/10'), (90, 'OnUnitActiveSec=90s'), (420, 'OnUnitActiveSec=420s')):
        config.set_value('timer_seconds', seconds)
        assert line in list(timer.systemd_files().values())[1]


@pytest.mark.parametrize('key,value', [('timer_seconds', 29), ('timer_seconds', 3601), ('timer_seconds', 'soon'), ('timer_seconds', True),
                                       ('notify.timeout', 0), ('notify.timeout', 3601), ('notify', {'command': 'x', 'timeout': 'long'})])
def test_unusable_waits_are_refused(calls, key, value):
    with pytest.raises(config.ConfigError):
        config.set_value(key, value)


def test_the_notify_command_has_the_time_the_setting_gives_it(calls, monkeypatch):
    from agent_fleet import events, notifier
    seen = []
    monkeypatch.setattr(events, 'run_command', lambda command, text, timeout: seen.append(timeout) or (0, ''))
    notifier.send_command('take', 'x')
    config.set_value('notify.timeout', 200)
    notifier.send_command('take', 'x')
    assert seen == [events.COMMAND_SECONDS, 200]


def test_the_loop_waits_the_period_of_the_setting(calls, monkeypatch):
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 1:
            config.set_value('timer_seconds', 45)
        else:
            raise KeyboardInterrupt

    config.set_value('timer_seconds', 40)
    monkeypatch.setattr(dispatcher.time, 'sleep', sleep)
    monkeypatch.setattr(dispatcher.osdeps, 'identity', lambda pid: {'pid': pid})
    monkeypatch.setattr(dispatcher.subprocess, 'run', lambda *a, **k: None)
    with pytest.raises(KeyboardInterrupt):
        dispatcher.tend_loop()
    assert waits == [40, 45]
