"""What differs between operating systems: telling processes apart, stopping them, and which timer there is.

A process is identified by its pid and its start time, because a pid alone can be reused by another process.
  Linux   /proc/<pid>/stat (field 22, the start time in clock ticks since boot)
  others  `ps -o lstart= -o stat= -p <pid>`, run with LC_ALL=C and TZ=UTC0 so that every caller reads the same text
A zombie (state Z) counts as gone.
"""
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import names

PS = '/bin/ps'
PS_ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C', 'TZ': 'UTC0'}


def _proc_identity(pid):
    try:
        text = Path(f'/proc/{pid}/stat').read_text()
        fields = text[text.rfind(')') + 2:].split()
        if fields[0] == 'Z':
            return None
        return {'pid': pid, 'start': fields[19]}
    except (OSError, ValueError, IndexError):
        return None


def _ps_identity(pid):
    try:
        done = subprocess.run([PS if os.path.exists(PS) else 'ps', '-o', 'lstart=', '-o', 'stat=', '-p', str(pid)],
                              capture_output=True, text=True, timeout=20, env=PS_ENV, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    words = done.stdout.split()
    # lstart is five words (Wed Dec 23 06:46:46 2026); the state follows
    if done.returncode or len(words) < 6 or words[5].startswith('Z'):
        return None
    return {'pid': pid, 'start': ' '.join(words[:5])}


def use_proc():
    return sys.platform.startswith('linux') and os.path.isdir('/proc/self')


def identity(pid):
    """{'pid', 'start'} of a live process, or None when there is no such process (or it is a zombie)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    return _proc_identity(pid) if use_proc() else _ps_identity(pid)


def same(record):
    """Is the process recorded as {'pid', 'start'} still the one running under that pid?"""
    return isinstance(record, dict) and bool(record.get('pid')) and identity(record['pid']) == record


def stop_group(record, grace=5):
    """Stop the process group led by the recorded process, only when pid and start time both match.
    Returns True when the group was signalled or was already gone, False when the record names another process."""
    if not same(record):
        return False
    pid = record['pid']
    try:
        if os.getpgid(pid) != pid:
            return False
        os.killpg(pid, signal.SIGTERM)
        end = time.monotonic() + grace
        while same(record) and time.monotonic() < end:
            time.sleep(.05)
        if same(record):
            os.killpg(pid, signal.SIGKILL)
        return True
    except ProcessLookupError:
        return True
    except PermissionError:
        return not same(record)   # macOS answers EPERM for a group whose only member is a zombie


def stop_one(record, grace=10):
    """Stop the single recorded process (not its group): SIGTERM, then SIGKILL after the grace time."""
    if not same(record):
        return False
    pid = record['pid']
    try:
        os.kill(pid, signal.SIGTERM)
        end = time.monotonic() + grace
        while same(record) and time.monotonic() < end:
            time.sleep(.05)
        if same(record):
            os.kill(pid, signal.SIGKILL)
            end = time.monotonic() + 2
            while same(record) and time.monotonic() < end:
                time.sleep(.05)
    except (ProcessLookupError, PermissionError):
        pass
    return not same(record)


class HookStopped(subprocess.SubprocessError):
    """A hook command was stopped because this machine was told to stop."""


def run_hook(command, cwd, timeout, records, stop=None, check=False, env=None):
    """Run a job's shell command (setup, finish, done.command) in its own process group and return its exit code.
    `env` is added to the environment.

    While it runs, a record of the process lies in the folder `records`, so that `stop` on this machine finds and stops
    it even when the process that started it is gone. `stop` is asked several times a second: when it answers true the
    group is stopped and HookStopped is raised. The time limit and `check` behave like subprocess.run."""
    process = subprocess.Popen(command, shell=True, cwd=cwd, env={**os.environ, **(env or {})}, start_new_session=True)
    record, path = identity(process.pid), Path(records) / f'{process.pid}.json'
    try:
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record))
        end = time.monotonic() + timeout
        while True:
            try:
                code = process.wait(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                pass
            if stop is not None and stop():
                stop_group(record, grace=2)
                process.wait()
                raise HookStopped(f'stopped: {command}')
            if time.monotonic() >= end:
                stop_group(record, grace=2)
                process.wait()
                raise subprocess.TimeoutExpired(command, timeout)
    finally:
        if process.poll() is None:      # an interrupt: leave nothing behind
            stop_group(record, grace=2)
        with contextlib.suppress(OSError):
            path.unlink()
    if check and code:
        raise subprocess.CalledProcessError(code, command)
    return code


def timer_kind():
    """How the periodic step runs on this machine: 'systemd', 'launchd', 'loop' or 'off'.
    AGENT_FLEET_TIMER sets it for tests and for machines where the detected kind is not wanted."""
    forced = os.environ.get(names.env('TIMER'), '')
    if forced in ('systemd', 'launchd', 'loop', 'off'):
        return forced
    if sys.platform.startswith('linux') and shutil.which('systemctl'):
        return 'systemd'
    if sys.platform == 'darwin' and shutil.which('launchctl'):
        return 'launchd'
    return 'loop'
