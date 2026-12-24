"""The stable launcher: a small script in the state folder that timers and workers call.

The skill's folder changes when the skill is updated (a plugin cache keeps one folder per version), so nothing that
outlives one command points at it. The launcher remembers where the skill's command is (<state>/skill-location).
Each time it runs it checks that the remembered file still exists; when it does not, it looks in the known install
locations and in $AGENT_FLEET_HOME for the newest version and remembers that one.
"""
import os
import re
import shlex
from pathlib import Path

from . import config, names

# Where a skill folder can be, below the home folder: `npx skills`, `gh skill`, and the Claude Code plugin cache
INSTALL_GLOBS = ('.claude/skills/{skill}', '.agents/skills/{skill}', '.copilot/skills/{skill}',
                 '.claude/plugins/cache/*/*/*/skills/{skill}', '.claude/plugins/marketplaces/*/skills/{skill}')

LAUNCHER = r'''#!/bin/sh
# __TOOL__ launcher, made by `__TOOL__ shim`. Timers and workers call this file, so do not move it.
# It runs the command of the installed skill. When the remembered location is gone (the skill was updated or
# moved), it looks in the known install locations for the newest version and remembers it.
state=__STATE__
__XDG____CONFIG__record="$state/skill-location"
entry=''
[ -r "$record" ] && IFS= read -r entry < "$record"
if [ -z "$entry" ] || [ ! -x "$entry" ]; then
  entry=''
  best=0
  for skill in \
      "${__HOME_ENV__:-}" \
      "${__HOME_ENV__:+$__HOME_ENV__/skills/__SKILL__}" \
__CANDIDATES__ ; do
    found="$skill/scripts/__TOOL__"
    [ -n "$skill" ] && [ -x "$found" ] || continue
    version=$(cat "$skill/scripts/__PACKAGE__/VERSION" 2>/dev/null)
    key=$(printf '%s\n' "${version:-0}" | awk -F. '{ printf "%d%05d%05d", $1 + 1, $2, $3 }')
    if [ -z "$entry" ] || [ "$key" -gt "$best" ]; then
      entry=$found
      best=$key
    fi
  done
  if [ -z "$entry" ]; then
    echo "__TOOL__: the skill is not in any place the launcher knows. Install it again, or set __HOME_ENV__ to the skill folder, and run its scripts/__TOOL__ shim" >&2
    exit 127
  fi
  printf '%s\n' "$entry" > "$record.$$" && mv -f "$record.$$" "$record"
fi
exec "$entry" "$@"
'''


def script_entry():
    """The command inside the skill folder this code runs from."""
    return Path(__file__).resolve().parents[1] / names.TOOL


def launcher_path():
    return config.state_dir() / 'bin' / names.TOOL


def record_path():
    return config.state_dir() / 'skill-location'


def commands_path():
    return config.state_dir() / 'shim-commands'


def _ours(target):
    try:
        return names.TOOL + ' launcher' in Path(target).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False


def commands():
    """The commands `shim --dir` placed that still run the launcher."""
    try:
        lines = commands_path().read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    return [line for line in dict.fromkeys(lines) if line and _ours(line)]


def remove():
    """Remove the launcher and what it remembers. They stay while a command placed by `shim --dir` runs the launcher."""
    used = commands()
    own = [launcher_path(), record_path()] if used else [launcher_path(), record_path(), commands_path()]
    found = [path for path in own if path.exists() or path.is_symlink()]
    if used:
        return {'removed': [], 'kept': [str(path) for path in found], 'commands': used}
    for path in found:
        path.unlink()
    try:
        launcher_path().parent.rmdir()   # only when nothing else is in it
    except OSError:
        pass
    return {'removed': [str(path) for path in found], 'kept': [], 'commands': []}


def launcher_text():
    state = config.state_dir()
    default = config.home() / '.local' / 'state' / names.TOOL
    # The command the launcher starts uses the state folder the launcher is in, whatever the caller's environment says
    quote = lambda value: re.sub(r'(["$`\\])', r'\\\1', str(value))
    xdg = 'unset XDG_STATE_HOME\n' if state == default else f'XDG_STATE_HOME="{quote(state.parent)}"\nexport XDG_STATE_HOME\n'
    # ... and the settings file this machine was given when the launcher was made, as the timer files do
    name = names.env('CONFIG')
    settings = f'{name}="{quote(config.config_path())}"\nexport {name}\n' if os.environ.get(name) else ''
    candidates = ' \\\n'.join('      "$HOME"/' + pattern.format(skill=names.SKILL) for pattern in INSTALL_GLOBS)
    return (LAUNCHER.replace('__CANDIDATES__', candidates).replace('__STATE__', shlex.quote(str(state))).replace('__XDG__', xdg).replace('__CONFIG__', settings)
            .replace('__HOME_ENV__', names.env('HOME')).replace('__TOOL__', names.TOOL).replace('__SKILL__', names.SKILL).replace('__PACKAGE__', names.PACKAGE))


def _write(path, text, mode=0o755):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.read_text(encoding='utf-8') == text and path.stat().st_mode & 0o777 == mode:
            return False
    except OSError:
        pass
    temp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    temp.write_text(text, encoding='utf-8')
    temp.chmod(mode)
    temp.replace(path)
    return True


def ensure():
    """Make sure the launcher exists and remembers the skill this code runs from. Returns the launcher's path."""
    path = launcher_path()
    _write(path, launcher_text())
    _write(record_path(), str(script_entry()) + '\n', 0o644)
    return path


def child_env(**extra):
    """The environment of a command the user added (page item, tab, opener, receiver, link): this one with `extra`, and
    the launcher's folder first on PATH, so that the command finds the tool also under the timer."""
    path = os.environ.get('PATH') or os.defpath
    return {**os.environ, 'PATH': os.pathsep.join([str(launcher_path().parent), path]), **extra}


def command():
    """The command line (as a list) that outlives this process: the launcher."""
    return [str(ensure())]


def wrapper_text():
    return f'#!/bin/sh\n# Runs the {names.TOOL} launcher. Made by `{names.TOOL} shim --dir`.\nexec {shlex.quote(str(launcher_path()))} "$@"\n'


def install(folder=None):
    """Make the launcher. With a folder, also put a command there that runs it (for a folder on PATH)."""
    path = ensure()
    result = {'launcher': str(path), 'skill': str(script_entry()), 'version': names.VERSION}
    if folder:
        target = config.expand(folder) / names.TOOL
        if target.is_dir():
            raise ValueError(f'{target} is a folder')
        if target.exists() or target.is_symlink():
            if not _ours(target):
                raise ValueError(f'{target} exists and was not made by {names.TOOL} shim; remove it first')
        _write(target, wrapper_text())
        _write(commands_path(), ''.join(line + '\n' for line in dict.fromkeys([*commands(), str(target)])), 0o644)
        result['command'] = str(target)
        result['on_path'] = str(target.parent) in os.environ.get('PATH', '').split(os.pathsep)
    return result
