"""Process identity and stopping, on the operating system the tests run on."""
import os
import subprocess
import sys
import time

import pytest

from helpers import SCRIPTS
from agent_fleet import osdeps, slots, supervisor


@pytest.fixture
def child():
    """A real child process in its own process group."""
    process = subprocess.Popen(['sleep', '60'], start_new_session=True)
    yield process
    if process.poll() is None:
        process.kill()
    process.wait(10)


def identity_elsewhere(pid, **env):
    """The identity as a process with another locale and time zone computes it."""
    program = f'import sys, json; sys.path.insert(0, {str(SCRIPTS)!r}); from agent_fleet import osdeps; print(json.dumps(osdeps.identity({pid})))'
    done = subprocess.run([sys.executable, '-B', '-c', program], capture_output=True, text=True, timeout=60, env=dict(os.environ, **env))
    assert done.returncode == 0, done.stderr
    return __import__('json').loads(done.stdout)


def test_identity_is_the_same_for_callers_with_another_locale_and_time_zone(child, monkeypatch):
    here = osdeps.identity(child.pid)
    assert here and here['pid'] == child.pid and here['start']
    assert identity_elsewhere(child.pid, LC_ALL='ja_JP.UTF-8', LANG='ja_JP.UTF-8', TZ='Asia/Tokyo') == here
    assert identity_elsewhere(child.pid, LC_ALL='de_DE.UTF-8', LC_TIME='de_DE.UTF-8', TZ='America/New_York') == here
    monkeypatch.setenv('TZ', 'Pacific/Auckland')
    monkeypatch.setenv('LC_ALL', 'fr_FR.UTF-8')
    time.tzset()
    try:
        assert osdeps.identity(child.pid) == here and osdeps.same(here)
    finally:
        monkeypatch.delenv('TZ')
        time.tzset()


def test_a_pid_reused_by_another_process_is_not_the_same(child):
    here = osdeps.identity(child.pid)
    assert not osdeps.same(dict(here, start='another start time'))
    assert not osdeps.stop_group(dict(here, start='another start time')) and child.poll() is None
    assert not osdeps.same(None) and not osdeps.same({}) and osdeps.identity('x') is None and osdeps.identity(0) is None


def test_an_ended_process_that_was_not_reaped_counts_as_gone(child):
    here = osdeps.identity(child.pid)
    child.kill()
    end = time.time() + 10
    while time.time() < end and osdeps.identity(child.pid) is not None:    # a zombie until wait() is called
        time.sleep(.05)
    assert osdeps.identity(child.pid) is None and not osdeps.same(here)
    child.wait(10)
    assert osdeps.identity(child.pid) is None


def test_stop_group_ends_the_whole_group_of_the_recorded_process():
    process = subprocess.Popen(['sh', '-c', 'sleep 60 & sleep 60 & wait'], start_new_session=True)
    try:
        time.sleep(.3)
        members = subprocess.run(['pgrep', '-g', str(process.pid)], capture_output=True, text=True).stdout.split()
        assert len(members) == 3
        assert osdeps.stop_group(osdeps.identity(process.pid), grace=5)
        process.wait(10)
        end = time.time() + 10
        while time.time() < end and subprocess.run(['pgrep', '-g', str(process.pid)], capture_output=True, text=True).stdout.split():
            time.sleep(.05)
        assert subprocess.run(['pgrep', '-g', str(process.pid)], capture_output=True, text=True).stdout.split() == []
    finally:
        if process.poll() is None:
            os.killpg(process.pid, 9)


def test_stop_one_leaves_the_rest_of_the_group(child):
    assert osdeps.stop_one(osdeps.identity(child.pid), grace=5)
    assert child.wait(10) != 0
    assert osdeps.stop_one({'pid': child.pid, 'start': 'x'}) is False


def test_supervisor_and_slots_use_only_this_identity(child):
    assert supervisor.identity is osdeps.identity and supervisor.stop_process is osdeps.stop_group
    live, reused = {'identity': osdeps.identity(child.pid)}, {'identity': {'pid': child.pid, 'start': 'x'}}
    assert slots._alive([live, reused, 'broken']) == [live]


@pytest.mark.parametrize('forced', ['systemd', 'launchd', 'loop', 'off'])
def test_timer_kind_can_be_forced(monkeypatch, forced):
    monkeypatch.setenv('AGENT_FLEET_TIMER', forced)
    assert osdeps.timer_kind() == forced


def test_timer_kind_is_detected_on_this_system(monkeypatch):
    monkeypatch.delenv('AGENT_FLEET_TIMER')
    assert osdeps.timer_kind() in ('systemd', 'launchd', 'loop')
    if sys.platform == 'darwin':
        assert osdeps.timer_kind() == 'launchd' and not osdeps.use_proc()
