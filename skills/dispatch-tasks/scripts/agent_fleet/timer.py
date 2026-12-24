"""The periodic step of this machine: every `timer_seconds` (two minutes by default), `tend` looks at every run in the ledger.

  systemd   a user timer (Linux)                     ~/.config/systemd/user/<unit>.service and .timer
  launchd   a LaunchAgent (macOS)                    ~/Library/LaunchAgents/<label>.plist
  loop      `tend --loop` as a background process    where neither is there (or the user bus cannot be reached)

The unit or plist calls the launcher in the state folder (shim.py) and records three environment variables only:
PATH as it is at install time (so that the engines are found), HOME and AGENT_FLEET_CONFIG.
"""
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import config, localstop, names, osdeps, shim
from .i18n import t

UNIT = names.SYSTEMD_UNIT
LABEL = names.LAUNCHD_LABEL


def passing_folders():
    """Folders whose content lives only as long as a session or a restart: the tool folder of an agent session
    (~/.claude) and the temporary folders of the system."""
    return [config.home() / '.claude', Path(tempfile.gettempdir()), Path('/tmp'), Path('/var/tmp'), Path('/var/folders'), Path('/run/user')]


def lasting(entry):
    """Is a PATH entry worth recording for the timer? Not a folder that does not exist, and not one below a folder
    that does not last (passing_folders)."""
    path = Path(entry)
    if not path.is_absolute() or not path.is_dir():
        return False
    forms = {path, Path(os.path.realpath(path))}
    for base in passing_folders():
        for root in {base, Path(os.path.realpath(base))}:
            if any(form == root or root in form.parents for form in forms):
                return False
    return True


def environment():
    """What the timer's process gets. Nothing else of the installing shell's environment is recorded."""
    # The interpreter's own environment (made by `uv run` for this one command) is left out of PATH
    own = {os.path.join(sys.prefix, 'bin'), os.path.join(sys.exec_prefix, 'bin')}
    path = os.pathsep.join(dict.fromkeys(p for p in os.environ.get('PATH', '').split(os.pathsep) if p and p not in own and lasting(p)))
    return {'PATH': path or '/usr/local/bin:/usr/bin:/bin', 'HOME': str(config.home()),
            names.env('CONFIG'): str(config.config_path())}


# ---- systemd ----

def systemd_dir():
    base = os.environ.get('XDG_CONFIG_HOME')
    return (Path(base) if base else config.home() / '.config') / 'systemd' / 'user'


def _unit_value(text):
    return '"' + text.replace('%', '%%').replace('\\', '\\\\').replace('"', '\\"') + '"'


def systemd_files():
    env = ''.join(f'Environment={_unit_value(f"{key}={value}")}\n' for key, value in environment().items())
    service = (f'[Unit]\nDescription={names.TOOL}: the periodic step of this machine (calls no model)\n\n'
               f'[Service]\nType=oneshot\n{env}ExecStart={_unit_value(str(shim.launcher_path()))} tend\n'
               'TimeoutStartSec=10min\nNice=10\nMemoryMax=2G\nCPUWeight=50\n')
    seconds = config.timer_seconds()
    if seconds % 60 == 0 and seconds < 3600 and 3600 % seconds == 0:   # minutes that divide the hour: by the clock
        every, schedule = f'{seconds // 60} minutes', f'OnCalendar=*:0/{seconds // 60}'
    else:
        every, schedule = f'{seconds} seconds', f'OnActiveSec={seconds}s\nOnUnitActiveSec={seconds}s'
    timer = (f'[Unit]\nDescription={names.TOOL}: every {every}\n\n'
             f'[Timer]\n{schedule}\nRandomizedDelaySec=20\nAccuracySec=10\n\n[Install]\nWantedBy=timers.target\n')
    return {str(systemd_dir() / (UNIT + '.service')): service, str(systemd_dir() / (UNIT + '.timer')): timer}


def _systemctl(*args, timeout=60):
    return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=timeout)


def systemd_state():
    """(text of the timer's state, whether the user bus can be reached)."""
    try:
        result = _systemctl('is-active', UNIT + '.timer', timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return f'cannot ask systemd ({exc})', False
    return result.stdout.strip() or result.stderr.strip()[:200], bool(result.stdout.strip())


# ---- launchd ----

def launchd_path():
    return config.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')


def launchd_plist():
    log = str(config.state_dir() / 'tend-timer.log')
    return plistlib.dumps({
        'Label': LABEL, 'ProgramArguments': [str(shim.launcher_path()), 'tend'], 'StartInterval': config.timer_seconds(),
        'RunAtLoad': True, 'EnvironmentVariables': environment(), 'ProcessType': 'Background', 'Nice': 10,
        'StandardOutPath': log, 'StandardErrorPath': log}, sort_keys=False).decode('utf-8')


def _domain():
    return f'gui/{os.getuid()}'


def _launchctl(*args, timeout=60):
    return subprocess.run(['launchctl', *args], capture_output=True, text=True, timeout=timeout)


def launchd_loaded():
    try:
        return _launchctl('print', f'{_domain()}/{LABEL}', timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ---- the three kinds together ----

def kind():
    """The kind in use. systemd whose user bus cannot be reached from this session falls back to the loop."""
    found = osdeps.timer_kind()
    if found == 'systemd' and os.environ.get(names.env('TIMER')) != 'systemd' and not systemd_state()[1]:
        return 'loop'
    return found


def files(which=None):
    """{path: content} of what `timer install` writes for a kind, the launcher included."""
    which = which or kind()
    found = {str(shim.launcher_path()): shim.launcher_text()}
    if which == 'systemd':
        found |= systemd_files()
    elif which == 'launchd':
        found[str(launchd_path())] = launchd_plist()
    return found


def write_files(which=None):
    """Write the launcher and the unit or plist. Starting the timer is a separate step (install)."""
    which = which or kind()
    shim.ensure()
    written = [str(shim.launcher_path())]
    for path, text in files(which).items():
        if path == str(shim.launcher_path()):
            continue
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding='utf-8')
        written.append(path)
    return written


def beat_path():
    return config.state_dir() / 'tend.beat'


def state(which=None):
    """A short word for whether the periodic step runs: timer, loop, running, not-installed, off or stopped."""
    which = which or kind()
    if localstop.stopped():
        return 'stopped'
    if which == 'systemd' and systemd_state()[0] == 'active' or which == 'launchd' and launchd_loaded():
        return 'timer'
    if osdeps.same(localstop._record(localstop.loop_pidfile())):
        return 'loop'
    if which == 'off':
        return 'off'
    if which == 'loop':
        return 'not-installed'   # the loop is this machine's only way to run the step: a recent run does not replace it
    try:
        if time.time() - beat_path().stat().st_mtime < max(300, 2 * config.timer_seconds() + 60):
            return 'running'
    except OSError:
        pass
    return 'not-installed'


def installed_seconds(which=None):
    """The period written in the installed unit or plist, or None (not installed, unreadable, or the loop, which
    reads the setting each round)."""
    which = which or kind()
    try:
        if which == 'launchd':
            return int(plistlib.loads(launchd_path().read_bytes())['StartInterval'])
        if which == 'systemd':
            text = (systemd_dir() / (UNIT + '.timer')).read_text(encoding='utf-8')
            found = re.search(r'^(?:OnCalendar=\*:0/(\d+)|OnUnitActiveSec=(\d+)s)$', text, re.M)
            return int(found[1]) * 60 if found and found[1] else int(found[2]) if found else None
    except Exception:   # a file edited by hand can fail to parse in many ways
        return None
    return None


def mismatch(which=None):
    """What to tell the user when the installed timer has another period than the setting, or ''."""
    installed, wanted = installed_seconds(which), config.timer_seconds()
    if installed is None or installed == wanted:
        return ''
    return t('cli.timer.mismatch', installed=installed, wanted=wanted, tool=names.TOOL)


def show():
    """What `timer install` would write, shown before anything is written."""
    which = kind()
    found = {'kind': which, 'state': state(which), 'environment': environment(), 'files': files(which)}
    note = mismatch(which)
    return found | {'mismatch': note} if note else found


def show_text():
    """`timer show` for people: the kind, the state, and each file in full."""
    found = show()
    lines = [f'kind: {found["kind"]}', f'state: {found["state"]}']
    lines += [found['mismatch']] if 'mismatch' in found else []
    lines += ['environment recorded in the timer:']
    lines += [f'  {key}={value}' for key, value in found['environment'].items()]
    for path, text in found['files'].items():
        lines += ['', f'--- {path}', text.rstrip('\n')]
    return '\n'.join(lines)


def start_loop():
    command = shim.command() + ['tend', '--loop']
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
    return command


def install():
    which = kind()
    if which == 'off':
        return {'installed': False, 'kind': which, 'reason': f'{names.env("TIMER")}=off'}
    if localstop.stopped():   # on every kind: a timer that runs a stopped machine would do nothing, without saying why
        return {'installed': False, 'kind': which, 'reason': t('cli.timer.stopped', tool=names.TOOL)}
    written = write_files(which)
    result = {'kind': which, 'written': written}
    if which == 'systemd':
        _systemctl('daemon-reload')
        done = _systemctl('enable', '--now', UNIT + '.timer')
        return result | {'installed': done.returncode == 0, 'output': (done.stderr or done.stdout).strip()[-300:]}
    if which == 'launchd':
        _launchctl('bootout', f'{_domain()}/{LABEL}')
        for wait in (0, .3, .7, 1.5, 3):          # bootout returns before the old job is gone; bootstrap fails until then
            time.sleep(wait)
            done = _launchctl('bootstrap', _domain(), str(launchd_path()))
            if done.returncode == 0:
                break
        return result | {'installed': done.returncode == 0, 'output': (done.stderr or done.stdout).strip()[-300:]}
    if not osdeps.same(localstop._record(localstop.loop_pidfile())):
        start_loop()
    return result | {'installed': True, 'note': 'no timer service on this machine: `tend --loop` runs in the background and ends when the machine restarts'}


def remove():
    """Take the timer away and stop this machine's part of every run (stop --all)."""
    which = kind()
    result = {'kind': which, 'removed': []}
    if which == 'systemd':
        done = _systemctl('disable', '--now', UNIT + '.timer')
        result['output'] = (done.stderr or done.stdout).strip()[-300:]
        for path in systemd_files():
            if Path(path).exists():
                Path(path).unlink()
                result['removed'].append(path)
        _systemctl('daemon-reload')
    elif which == 'launchd':
        done = _launchctl('bootout', f'{_domain()}/{LABEL}')
        result['output'] = (done.stderr or done.stdout).strip()[-300:]
        if launchd_path().exists():
            launchd_path().unlink()
            result['removed'].append(str(launchd_path()))
    result['stop'] = localstop.stop(everything=True)
    # After the stop: the loop and the supervisors were started through the launcher
    launcher = shim.remove()
    result['removed'] += launcher['removed']
    reason = t('cli.timer.launcher_kept', commands=', '.join(launcher['commands']))
    result['kept'] = [{'path': path, 'reason': reason} for path in launcher['kept']]
    return result
