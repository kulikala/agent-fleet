"""This machine's settings and the folders that only this machine uses.

Settings file: $AGENT_FLEET_CONFIG, else ${XDG_CONFIG_HOME:-~/.config}/agent-fleet/config.yaml.
State folder:  ${XDG_STATE_HOME:-~/.local/state}/agent-fleet/.

Keys of the settings file:
  host         the name of this machine, the same spelling as `host` in job definitions
  language     the language of command output and the default language of the page
  ledger       where the shared ledger is: ~/... or <root>:<relative>
  events       where milestones are written (default <ledger>/events); a place, or {dir: <place>, command: <command>}
  roots        {<name>: <path on this machine>} for places written as <name>:<relative>
  plugin_dirs  folders with extra plugins: a path or {name, path} each (plugins/manifest.py)
  links        link providers
  ui_items     extra items shown on the page
  notify       {session: <session id>} or {command: <command>}: who is told about changes
  timer_seconds  how often the periodic step (tend) runs, in seconds (default 120, 30 to 3600)
  work_dir     where workers run on this machine (default ~/.local/share/agent-fleet/work)
  engines      settings per engine, such as {sidecar: {executable: <path>}}
"""
import contextlib
import fcntl
import os
import re
import uuid
from pathlib import Path

import yaml

from . import names

KEYS = ('host', 'language', 'ledger', 'events', 'roots', 'plugin_dirs', 'links', 'ui_items', 'notify', 'work_dir', 'engines', 'usage_cap', 'timer_seconds')
USAGE_CAP_FORM = ('usage_cap is the ceiling this machine puts on its workers: a cap (none, weekly-spread, 90, 95, or '
                  '{five_hour: <1-100 or none>, seven_day: <1-100, spread or none>}), or by scope: '
                  '{default: <cap>, engines: {<engine>: <cap>}, accounts: {<account>: <cap>}}')
TIMER_RANGE = (30, 3600)
NOTIFY_TIMEOUT_RANGE = (1, 3600)
ROOT_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]+')   # two characters or more, so that a drive letter is never a root
LANGUAGE = re.compile(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*')
_cache = {}


class ConfigError(ValueError):
    pass


def home():
    return Path(os.path.expanduser('~'))


def config_path():
    given = os.environ.get(names.env('CONFIG'))
    if given:
        return Path(os.path.expanduser(given))
    base = os.environ.get('XDG_CONFIG_HOME')
    return (Path(base) if base else home() / '.config') / names.TOOL / 'config.yaml'


def config_dir():
    """The folder of the settings file. User language packs, plugins and slots.json sit beside it."""
    return config_path().parent


def state_dir():
    base = os.environ.get('XDG_STATE_HOME')
    return (Path(base) if base else home() / '.local' / 'state') / names.TOOL


def load():
    """The settings as a mapping. A missing file is an empty mapping."""
    path = config_path()
    try:
        stat = path.stat()
    except OSError:
        return {}
    mark = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache.get('mark') != mark:
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f'cannot read the settings file {path}: {exc}') from exc
        if not isinstance(data, dict):
            raise ConfigError(f'the settings file {path} must be a mapping')
        _cache.update(mark=mark, data=data)
    return _cache['data']


def _split(key):
    parts = key.split('.') if isinstance(key, str) else []
    if not parts or not all(parts) or parts[0] not in KEYS:
        raise ConfigError(f'unknown settings key: {key} (keys: {", ".join(KEYS)})')
    return parts


def get(key, default=None):
    """The value of a dotted key such as roots.shared."""
    value = load()
    for part in _split(key):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


def expand(text):
    """A path of this machine written in the settings: ~/ is the home folder."""
    text = str(text)
    return home() / text[2:] if text.startswith('~/') else home() if text == '~' else Path(text)


def _check(parts, value):
    """Refuse a value that would leave the tool unable to start."""
    key = parts[0]
    from . import places
    if key == 'host' and not (isinstance(value, str) and re.fullmatch(names.ID_PATTERN, value)):
        raise ConfigError('host must start with a letter or a digit and use only letters, digits, ".", "_" and "-"')
    if key == 'language' and not (isinstance(value, str) and LANGUAGE.fullmatch(value)):
        raise ConfigError('language must be a language code such as en or ja')
    if key in ('ledger', 'events') and (len(parts) == 1 and isinstance(value, str) or parts[1:] == ['dir']):
        if not places.shared_form(value):
            raise ConfigError(f'{".".join(parts)} must be written as ~/... or <root>:<relative>, so that every machine can read the same record: {value}')
    if key == 'roots':
        pairs = value.items() if len(parts) == 1 and isinstance(value, dict) else [(parts[1], value)] if len(parts) == 2 else None
        if pairs is None:
            raise ConfigError('roots is a mapping of <name>: <path on this machine>')
        for name, path in pairs:
            if not isinstance(name, str) or not ROOT_NAME.fullmatch(name):
                raise ConfigError(f'a root name starts with a letter, has two or more characters, and uses letters, digits, "_" and "-": {name}')
            if not isinstance(path, str) or not (path.startswith(('/', '~/')) or path == '~'):
                raise ConfigError(f'roots.{name} must be an absolute path or start with ~/: {path}')
    if key == 'usage_cap':
        from . import usagelib
        scope = parts[1] if len(parts) > 1 else ''
        whole = len(parts) == 1 and usagelib.valid_setting(value)
        one = (len(parts) == 2 and scope == 'default' or len(parts) == 3 and scope in ('engines', 'accounts')) and usagelib.valid_cap(value)
        group = len(parts) == 2 and scope in ('engines', 'accounts') and usagelib.valid_setting({scope: value})
        if not (whole or one or group):
            raise ConfigError(USAGE_CAP_FORM)
    if key == 'timer_seconds' and not (len(parts) == 1 and _whole_within(value, TIMER_RANGE)):
        raise ConfigError(f'timer_seconds must be a whole number of seconds from {TIMER_RANGE[0]} to {TIMER_RANGE[1]}')
    if key == 'notify':
        given = value if parts[1:] == ['timeout'] else value.get('timeout') if len(parts) == 1 and isinstance(value, dict) else None
        if (parts[1:] == ['timeout'] or given is not None) and not _whole_within(given, NOTIFY_TIMEOUT_RANGE):
            raise ConfigError(f'notify.timeout must be a whole number of seconds from {NOTIFY_TIMEOUT_RANGE[0]} to {NOTIFY_TIMEOUT_RANGE[1]}')
    if key == 'work_dir' and not (isinstance(value, str) and value.startswith(('/', '~/'))):
        raise ConfigError('work_dir must be an absolute path or start with ~/')


def check(key, value):
    """Refuse a value of a top-level key that `config set` would refuse; the settings file can also be written by hand."""
    _check([key], value)
    if key == 'events' and isinstance(value, dict) and value.get('dir'):
        _check([key, 'dir'], value['dir'])


def _whole_within(value, bounds):
    return isinstance(value, int) and not isinstance(value, bool) and bounds[0] <= value <= bounds[1]


@contextlib.contextmanager
def _editing():
    """The settings mapping to change, under a lock; what it holds at the end is written."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        except OSError:
            data = {}
        except yaml.YAMLError as exc:
            raise ConfigError(f'cannot read the settings file {path}: {exc}') from exc
        if not isinstance(data, dict):
            raise ConfigError(f'the settings file {path} must be a mapping')
        yield data
        temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp')
        temp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding='utf-8')
        temp.replace(path)
        _cache.clear()


editing = _editing   # for the writers in other modules


def set_value(key, value):
    parts = _split(key)
    _check(parts, value)
    with _editing() as data:
        for part in parts[:-1]:
            if not isinstance(data.get(part), dict):
                if data.get(part) not in (None, ''):
                    raise ConfigError(f'{part} already has a value that is not a mapping; unset it first')
                data[part] = {}
            data = data[part]
        data[parts[-1]] = value
    return value


def unset(key):
    parts = _split(key)
    with _editing() as data:
        for part in parts[:-1]:
            data = data.get(part) if isinstance(data, dict) else None
        return isinstance(data, dict) and data.pop(parts[-1], None) is not None


# ---- values with defaults and environment overrides ----

def host():
    """The name of this machine. Shared records never carry the name the operating system gives the machine."""
    value = os.environ.get(names.env('HOST')) or get('host') or ''
    if not value:
        raise ConfigError(f'this machine has no name yet. Run: {names.TOOL} config set host <name>')
    if not isinstance(value, str) or not re.fullmatch(names.ID_PATTERN, value):
        raise ConfigError(f'the name of this machine is not usable: {value}. Run: {names.TOOL} config set host <name>')
    return value


def language():
    value = os.environ.get(names.env('LANG')) or get('language') or 'en'
    return value if isinstance(value, str) and LANGUAGE.fullmatch(value) else 'en'


def roots():
    """{name: path on this machine}."""
    value = get('roots') or {}
    if not isinstance(value, dict):
        raise ConfigError('roots is a mapping of <name>: <path on this machine>')
    return {str(name): expand(path) for name, path in value.items() if isinstance(path, str) and path}


def work_dir():
    """Where workers run and keep their logs on this machine. Never a synced folder."""
    return expand(get('work_dir') or '~/.local/share/' + names.TOOL + '/work')


def events_setting():
    """(place or '', command or '') from `events`, which is a place or {dir, command}. The command is a command, or a
    list or mapping of receiver entries (events.py)."""
    value = get('events')
    if isinstance(value, dict):
        return str(value.get('dir') or ''), value.get('command') or ''
    return (value if isinstance(value, str) else ''), ''


def notify_session():
    value = get('notify')
    value = value.get('session') if isinstance(value, dict) else value
    return value.strip() if isinstance(value, str) else ''


def notify_command():
    """notify.command: a command that receives the notices instead of a session, or ''."""
    value = get('notify')
    value = value.get('command') if isinstance(value, dict) else None
    return value.strip() if isinstance(value, str) else ''


def notify_timeout(default):
    """notify.timeout: the seconds notify.command may take, or `default`."""
    value = get('notify')
    value = value.get('timeout') if isinstance(value, dict) else None
    return value if _whole_within(value, NOTIFY_TIMEOUT_RANGE) else default


def timer_seconds():
    """The period of the periodic step on this machine."""
    value = get('timer_seconds')
    return value if _whole_within(value, TIMER_RANGE) else names.TIMER_SECONDS


def engine_setting(engine, key, default=None):
    value = get('engines') or {}
    value = value.get(engine) if isinstance(value, dict) else None
    return value.get(key, default) if isinstance(value, dict) else default


def machine_id():
    """A random id made once per state folder. It tells apart two machines that were given the same name."""
    given = os.environ.get(names.env('MACHINE_ID'))
    if given:
        return given
    path = state_dir() / 'machine-id'
    try:
        value = path.read_text(encoding='utf-8').strip()
    except OSError:
        value = ''
    if value:
        return value
    # Write the whole id first and give it its name with a link, so that two processes never see different ids.
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.machine-id.{uuid.uuid4().hex[:8]}.tmp')
    temp.write_text(uuid.uuid4().hex + '\n', encoding='utf-8')
    try:
        os.link(temp, path)
    except FileExistsError:
        pass
    except OSError:
        if not path.exists():
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    value = path.read_text(encoding='utf-8').strip()
    if not value:
        raise ConfigError(f'cannot create the machine id in {path}')
    return value


def shown():
    """The settings and the folders in use, for `config show`."""
    return {'file': str(config_path()), 'state': str(state_dir()), 'work_dir': str(work_dir()),
            'settings': load(),
            'env': {name: os.environ[name] for name in map(names.env, ('CONFIG', 'HOST', 'LEDGER', 'EVENTS', 'LANG')) if os.environ.get(name)}}
