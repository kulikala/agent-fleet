"""Plugins: engines that run tasks, and link providers that turn a place into a URL.

Built-in plugins are the modules of `plugins/engines` and `plugins/links`. A user adds plugins in the plugin folders
(the setting `plugin_dirs`, by default <config folder>/plugins; entries and plugin.yaml: plugins/manifest.py):

    <plugin folder>/*.py            a module that defines ENGINES = [Engine(), ...] and/or LINK_PROVIDERS = [Provider(), ...]
    <plugin folder>/engines/*.yaml  a declared engine for a simple command-line agent (plugins/engines/declared.py)
    <plugin folder>/ui/*.yaml       items shown on the page (uiitems.py)
    <plugin folder>/openers/*.yaml  file openers (openers.py); a *.py file can also list OPENERS = [Opener(), ...]
    <plugin folder>/lang/*.json, events/*.yaml   only discovered here (`extras`)
    <plugin folder>/templates/<name>/  a job folder to copy (scaffold.py); the built-in ones are the folders of `examples/`

A plugin file runs with the rights of the person who runs the tool, so only the settings of this machine name the
folders; a job definition or the ledger cannot.
"""
import fnmatch
import importlib.util
import os
import re
import sys
from pathlib import Path

from .. import names
from . import manifest

BUILTIN_TEMPLATES = Path(__file__).resolve().parent.parent / 'examples'
_cache = {}
_told = set()


def folders():
    """The plugin folders of this machine, in the order of the settings, whether or not they are loaded."""
    return [folder.path for folder in manifest.configured()]


def active():
    """The folders that are loaded (manifest.Folder, with `runs`). One that its manifest rules out is said once."""
    found = []
    for folder in manifest.configured():
        if folder.loaded:
            found.append(folder)
        elif folder.skipped and (folder.path, folder.skipped) not in _told:
            _told.add((folder.path, folder.skipped))
            warn(folder.path, folder.skipped)
    return found


def applies(folder, job_name):
    """Whether what a folder (manifest.Folder) adds to a run applies to the job of this name: its `runs`, or every job.
    Engines, link providers, language packs and templates are machine-wide and do not ask this."""
    return not folder.runs or any(fnmatch.fnmatchcase(job_name, pattern) for pattern in folder.runs)


def for_run(job_name=None):
    """The loaded folders that apply to the job of this name; without a name, every loaded folder."""
    return [folder for folder in active() if job_name is None or applies(folder, job_name)]


def _matches(folder, pattern):
    try:
        return sorted(p for p in folder.glob(pattern) if not p.name.startswith(('.', '_')))
    except OSError:
        return []


def local_word(word, folder):
    """The first word of a command in a file of a plugin folder: ./... is a file of that folder, so that a folder can
    bring its own scripts wherever it is installed. Commands of this machine's settings are not passed through here."""
    return os.path.join(os.path.abspath(folder), word[2:]) if word.startswith('./') else word


def files(pattern, job_name=None):
    """Plugin files that match a pattern relative to each plugin folder, in a stable order. With a job name, only those
    of the folders that apply to it."""
    return [p for folder in for_run(job_name) for p in _matches(folder.path, pattern) if p.is_file()]


def extras():
    """The files of the kinds that are only listed: {kind: [{name, path, folder, runs}]}, and under `replaced` of a
    template the folders whose template of the same name it replaces. Templates include the built-in ones (folder
    'built-in'), which a plugin folder's template of the same name replaces."""
    found = {'lang': [], 'openers': [], 'events': [], 'templates': []}
    templates = {}

    def template(path, owner, runs):
        if re.fullmatch(names.ID_PATTERN, path.name) and (path / 'job.yaml').is_file():
            before = templates.get(path.name)
            templates[path.name] = {'name': path.name, 'path': str(path), 'folder': owner, 'runs': runs,
                                    'replaced': before['replaced'] + [before['path']] if before else []}

    for path in _matches(BUILTIN_TEMPLATES, '*'):
        template(path, 'built-in', [])
    for folder in active():
        def row(path, name):
            return {'name': name, 'path': str(path), 'folder': str(folder.path), 'runs': folder.runs}
        for kind, patterns in (('lang', ('lang/*.json',)), ('openers', ('openers/*.yaml', 'openers/*.yml')),
                               ('events', ('events/*.yaml', 'events/*.yml'))):
            found[kind] += [row(p, p.stem) for pattern in patterns for p in _matches(folder.path, pattern) if p.is_file()]
        for path in _matches(folder.path, 'templates/*'):
            template(path, str(folder.path), folder.runs)
    found['templates'] = list(templates.values())
    return found


def mark(paths):
    """What tells that plugin files changed: their names, times and sizes."""
    found = []
    for path in paths:
        try:
            info = path.stat()
            found.append((str(path), info.st_mtime_ns, info.st_size))
        except OSError:
            continue
    return tuple(found)


def warn(path, why):
    from ..i18n import t
    print(f'{names.TOOL}: ' + t('cli.plugins.ignored', path=str(path), why=why), file=sys.stderr)


def modules():
    """[(path, module)] of the *.py plugin files. A file that fails to load is skipped with a warning."""
    paths = files('*.py')
    now = mark(paths)
    if _cache.get('mark') == now:
        return _cache['modules']
    found = []
    for index, path in enumerate(paths):
        try:
            spec = importlib.util.spec_from_file_location(f'{names.PACKAGE}_plugin_{index}_{path.stem}', path)
            module = importlib.util.module_from_spec(spec)
            sys.dont_write_bytecode, before = True, sys.dont_write_bytecode   # no __pycache__ in the settings folder
            sys.modules[spec.name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(spec.name, None)
                raise
            finally:
                sys.dont_write_bytecode = before
            found.append((path, module))
        except Exception as exc:   # a broken plugin must not stop the tool
            warn(path, f'{type(exc).__name__}: {exc}'[:200])
    _cache.update(mark=now, modules=found, generation=_cache.get('generation', 0) + 1)
    return found


def generation():
    """A number that changes whenever the plugin files were loaded anew."""
    modules()
    return _cache.get('generation', 0)
