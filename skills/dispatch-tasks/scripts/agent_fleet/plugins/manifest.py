"""The entries of `plugin_dirs`, the manifest of a plugin folder (plugin.yaml) and `plugins add | remove`.

An entry of `plugin_dirs` is a path, or {name, path}: a name lets a folder that moved be registered again.

<plugin folder>/plugin.yaml (optional):

    name: summarize-docs        # letters, digits and "-"
    requires: '>=0.2'           # versions of this tool: comparisons joined with ","
    runs: ['summarize-*']       # glob patterns on the job name that the folder is meant for (default: every run)

A folder that is missing, whose manifest is unusable or whose `requires` this version does not meet is not loaded.
"""
import operator
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .. import config, names
from ..i18n import t

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*')
CLAUSE = re.compile(r'\s*(>=|<=|==|!=|>|<|=)?\s*(\d+(?:\.\d+)*)\s*')
COMPARE = {'>=': operator.ge, '<=': operator.le, '==': operator.eq, '=': operator.eq, '!=': operator.ne, '>': operator.gt, '<': operator.lt}
_cache = {}


@dataclass
class Folder:
    path: Path
    entry: str = ''                             # the name in the settings entry
    name: str = ''                              # the manifest's name
    requires: str = ''
    runs: list = field(default_factory=list)    # empty: every run
    missing: bool = False
    skipped: str = ''                           # why nothing of an existing folder is loaded

    @property
    def loaded(self):
        return not self.missing and not self.skipped


def default_folder():
    return config.config_dir() / 'plugins'


def _rows():
    """The usable entries as the settings write them."""
    given = config.get('plugin_dirs')
    if isinstance(given, (str, dict)):
        given = [given]
    return [row for row in given if _path(row)] if isinstance(given, list) else []


def _path(row):
    value = row.get('path') if isinstance(row, dict) else row
    return value if isinstance(value, str) and value else ''


def _entry_name(row):
    return str(row.get('name') or '') if isinstance(row, dict) else ''


def satisfies(requires, version):
    """Does a version meet every comparison of `requires`? ValueError for a range that cannot be read."""
    numbers = lambda text: tuple(int(n) for n in re.findall(r'\d+', text))
    have, met = numbers(version.split('-')[0].split('+')[0]), True
    for clause in str(requires).split(','):
        match = CLAUSE.fullmatch(clause)
        if not match:
            raise ValueError(t('cli.plugins.manifest.requires', requires=str(requires)))
        want = numbers(match[2])
        width = max(len(have), len(want))
        met &= COMPARE[match[1] or '=='](have + (0,) * (width - len(have)), want + (0,) * (width - len(want)))
    return met


def _read(path):
    """The checked fields of a manifest. ValueError names what is wrong."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(t('cli.plugins.manifest.unreadable', why=str(exc)[:200])) from None
    if not isinstance(data, dict):
        raise ValueError(t('cli.plugins.yaml.not_mapping'))
    name, requires, runs = data.get('name'), data.get('requires'), data.get('runs')
    if name is not None and not (isinstance(name, str) and NAME.fullmatch(name)):
        raise ValueError(t('cli.plugins.manifest.name'))
    if requires is not None and not isinstance(requires, str):
        raise ValueError(t('cli.plugins.manifest.requires', requires=str(requires)))
    runs = [runs] if isinstance(runs, str) else runs
    if runs is not None and not (isinstance(runs, list) and runs and all(isinstance(p, str) and p for p in runs)):
        raise ValueError(t('cli.plugins.manifest.runs'))
    return {'name': name or '', 'requires': requires or '', 'runs': list(runs or [])}


def folder(path, entry=''):
    """What is known of the plugin folder at a path."""
    found = Folder(path, entry)
    try:
        if not path.is_dir():
            found.missing = True
            return found
        manifest = path / 'plugin.yaml'
        if not manifest.exists():
            return found
        info = manifest.stat()
        mark = (info.st_mtime_ns, info.st_size)
        if _cache.get(manifest, (None,))[0] != mark:
            try:
                _cache[manifest] = (mark, _read(manifest), '')
            except ValueError as exc:
                _cache[manifest] = (mark, {}, str(exc))
        _, data, why = _cache[manifest]
        for key, value in data.items():
            setattr(found, key, value)
        if why:
            found.skipped = why
        elif found.requires and not satisfies(found.requires, names.VERSION):
            found.skipped = t('cli.plugins.manifest.unmet', requires=found.requires, version=names.VERSION)
    except (OSError, ValueError) as exc:
        found.skipped = str(exc)[:200]
    return found


def configured():
    """Every plugin folder of the settings, in their order, loaded or not."""
    rows = _rows()
    if not rows:
        return [folder(default_folder())]
    return [folder(config.expand(_path(row)), _entry_name(row)) for row in rows]


# ---- `plugins add | remove` ----

def _absolute(text):
    return os.path.abspath(config.expand(str(text)))


def _written(path):
    """A path as the settings keep it: ~/... below the home folder."""
    try:
        return '~/' + Path(path).relative_to(config.home()).as_posix()
    except ValueError:
        return str(path)


def _same(row, path):
    return _absolute(_path(row)) == path


def _save(data, rows):
    if rows:
        data['plugin_dirs'] = rows
    else:
        data.pop('plugin_dirs', None)


def _current(data):
    given = data.get('plugin_dirs')
    given = [given] if isinstance(given, (str, dict)) else given
    return list(given) if isinstance(given, list) else []


def add(path, name=''):
    """Register a folder in this machine's settings. The entry of the same name (or of the same folder) is replaced
    where it stands, so registering again is harmless and repairs a folder that moved."""
    target = _absolute(path)
    if not os.path.isdir(target):
        raise ValueError(t('cli.plugins.add.no_folder', path=target))
    found = folder(Path(target))
    name = name or found.name
    if name and not NAME.fullmatch(name):
        raise ValueError(t('cli.plugins.manifest.name'))
    row = {'name': name, 'path': _written(target)} if name else _written(target)
    with config.editing() as data:
        rows = _current(data) or [_written(default_folder())]   # naming a folder must not drop the default one
        mine = [i for i, old in enumerate(rows) if _path(old) and (_same(old, target) or name and _entry_name(old) == name)]
        previous = [_absolute(_path(rows[i])) for i in mine]
        if not name and mine:
            row = rows[mine[0]]                                  # a plain add keeps the name an entry already has
        at = mine[0] if mine else len(rows)
        rows = [old for i, old in enumerate(rows) if i not in mine]
        rows.insert(at, row)
        _save(data, rows)
    result = {'name': _entry_name(row), 'path': target, 'replaced': [p for p in previous if p != target], 'new': not mine}
    if found.skipped:
        result['skipped'] = found.skipped
    return result


def remove(which):
    """Take a folder out of this machine's settings, by its name or its path. The folder itself is not touched."""
    with config.editing() as data:
        rows = _current(data)
        mine = [i for i, row in enumerate(rows) if _path(row) and _entry_name(row) == which]
        mine = mine or [i for i, row in enumerate(rows) if _path(row) and _same(row, _absolute(which))]
        if not mine:
            raise ValueError(t('cli.plugins.remove.unknown', which=which))
        gone = [_absolute(_path(rows[i])) for i in mine]
        _save(data, [row for i, row in enumerate(rows) if i not in mine])
    return {'removed': gone}
