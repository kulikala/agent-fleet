"""How places are written, and how a written place becomes a path on this machine.

A place is one of
  ~/<relative>          below the home folder
  <root>:<relative>     below a named root; each machine sets the root's path in its settings (roots.<root>)
  /<absolute>           a path of this machine only

Shared records (the ledger and the status) carry only the first two forms. An absolute path is accepted only for
places that one machine uses alone: the folder of a job definition and the work folder.
"""
import hashlib
import json
import math
import os
import re
from pathlib import Path

from . import config, names

ROOT_FORM = re.compile(r'([A-Za-z][A-Za-z0-9_-]+):(.*)', re.S)
_scrub_cache = {}


def home():
    return config.home()


def absolute(path):
    """An absolute path that keeps symbolic links as written."""
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def short_hash(text, size=8):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()[:size]


def _clean(relative):
    parts = Path(relative).parts if relative else ()
    return not relative.startswith('/') and '..' not in parts and '\x00' not in relative


def kind(text):
    """'home', 'root' or 'absolute' for a well-formed place, else ''."""
    if not isinstance(text, str) or not text:
        return ''
    if text == '~' or text.startswith('~/'):
        return 'home' if _clean(text[2:]) else ''
    if text.startswith('/'):
        return 'absolute' if '..' not in Path(text).parts and '\x00' not in text else ''
    found = ROOT_FORM.fullmatch(text)
    return 'root' if found and _clean(found[2]) else ''


def check(text):
    """Is this a well-formed place in any of the three forms?"""
    return bool(kind(text))


def shared_form(text):
    """Is this a place that every machine can read: ~/... or <root>:<relative>?"""
    return kind(text) in ('home', 'root')


def root_of(text):
    """The root name of a <root>:<relative> place, else ''."""
    return ROOT_FORM.fullmatch(text)[1] if kind(text) == 'root' else ''


def resolve(text):
    """The path on this machine for a written place."""
    form = kind(text)
    if form == 'home':
        return home() / text[2:]
    if form == 'absolute':
        return Path(text)
    if form == 'root':
        name, relative = ROOT_FORM.fullmatch(text).groups()
        roots = config.roots()
        if name not in roots:
            raise ValueError(f'the root "{name}" of the place {text} is not set on this machine. '
                             f'Run: {names.TOOL} config set roots.{name} <path of that folder on this machine>')
        return roots[name] / relative if relative else roots[name]
    raise ValueError(f'not a place: {text!r}. Write ~/<relative>, <root>:<relative> or an absolute path')


def _under(path, base):
    for a, b in ((path, base), (Path(os.path.realpath(path)), Path(os.path.realpath(base)))):
        try:
            return a.relative_to(b)
        except ValueError:
            continue
    return None


def written(path):
    """The written form of a path for shared records: <root>:<relative> when it is below a root (the deepest one),
    else ~/<relative> when it is below the home folder. Other paths differ per machine and are refused."""
    path = absolute(path)
    for name, base in sorted(config.roots().items(), key=lambda item: -len(str(item[1]))):
        relative = _under(path, absolute(base))
        if relative is not None:
            return f'{name}:' + ('' if str(relative) == '.' else relative.as_posix())
    relative = _under(path, home())
    if relative is not None:
        return '~/' + ('' if str(relative) == '.' else relative.as_posix())
    raise ValueError(f'the place is outside every root and the home folder: {path}. '
                     f'Add a root that contains it: {names.TOOL} config set roots.<name> <path>')


def display(path):
    """A path for messages on this machine: the written form when there is one, else the path itself."""
    try:
        return written(path)
    except ValueError:
        return str(path)


# ---- text that leaves this machine ----

def _scrubber():
    roots = config.roots()
    mark = (config.config_path(), tuple(sorted((n, str(p)) for n, p in roots.items())), str(home()))
    if _scrub_cache.get('mark') != mark:
        pairs = []
        for name, base in roots.items():
            for path in {str(absolute(base)), os.path.realpath(base)}:
                pairs.append((path, name + ':', True))
        for path in {str(home()), os.path.realpath(home())}:
            pairs.append((path, '~', False))
        pairs = [(p.rstrip('/'), new, root) for p, new, root in pairs if len(p.rstrip('/')) > 1]
        pairs.sort(key=lambda item: -len(item[0]))
        table = {path: (new, root) for path, new, root in reversed(pairs)}
        pattern = re.compile('(' + '|'.join(re.escape(p) for p, _, _ in pairs) + r')(?:(/)|(?![A-Za-z0-9_-]))') if pairs else None
        _scrub_cache.update(mark=mark, table=table, pattern=pattern)
    return _scrub_cache['pattern'], _scrub_cache['table']


_BEFORE = re.compile(r'[^\s"\'`<>()\[\]{},;=:|\\]*\Z')   # what is written right before, without a break


def scrub(text):
    """Replace the paths of this machine in a text: a root's path becomes <root>: and the home folder becomes ~.
    Used for every text that goes to the ledger, the status or a notification."""
    if not isinstance(text, str) or '/' not in text:
        return text
    pattern, table = _scrubber()
    if pattern is None:
        return text

    def swap(found):
        # Only a path that starts here is this machine's: inside a longer path or a URL (https://host/data/x,
        # /mnt/data/x) the same characters name something else
        before = _BEFORE.search(text, max(0, found.start() - 300), found.start())[0]
        if '/' in before and before.strip('/'):
            return found[0]
        new, root = table[found[1]]
        return new if root else new + (found[2] or '')
    return pattern.sub(swap, text)


def json_text(value, indent=None):
    """A value as JSON text that every JSON reader accepts: NaN and Infinity, which Python would write as bare words,
    become null. Used for every text that goes to the page."""
    separators = None if indent else (',', ':')
    try:
        return json.dumps(value, ensure_ascii=False, indent=indent, separators=separators, default=str, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(value), ensure_ascii=False, indent=indent, separators=separators, default=str)


def _finite(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def scrub_data(value):
    """scrub for every string inside a JSON-like value (keys are left as they are)."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {key: scrub_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_data(item) for item in value]
    return value


# ---- the ledger and the identity of a run ----

def below_home(text):
    """Is this place written as ~/...? Such a place is a different folder on every machine."""
    return isinstance(text, str) and (text == '~' or text.startswith('~/'))


def ledger_place():
    """The ledger's place as written in the settings (or in the environment override)."""
    value = os.environ.get(names.env('LEDGER'))
    if value:
        return value
    text = config.get('ledger')
    if not text:
        raise ValueError(f'where the ledger is has not been set. Run: {names.TOOL} config set ledger "<root>:<relative>" '
                         f'(after {names.TOOL} config set roots.<root> <path>), or a place that starts with ~/')
    if not shared_form(text):
        raise ValueError(f'the ledger must be written as ~/... or <root>:<relative>: {text}')
    return text


def ledger_root():
    """The ledger's folder on this machine. One fixed place for every run, in a folder that all machines sync."""
    text = ledger_place()
    return resolve(text) if check(text) else absolute(text)


def run_seed(given, resolved):
    """The text a run id is derived from. The written form of the job folder is the same on every machine, so it comes
    first. A folder outside every root and the home folder gives an id that only this machine derives."""
    for path in (absolute(given), Path(resolved)):
        try:
            return 'place:' + written(path)
        except ValueError:
            continue
    return 'path:' + str(resolved)


def derived_run_id(name, given, resolved):
    return f'{name}-{short_hash(run_seed(given, resolved))}'
