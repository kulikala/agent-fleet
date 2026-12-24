"""The engines known on this machine: the built-in ones, then those of the plugin folders (a later one with the same
name replaces an earlier one, so a plugin can replace a built-in engine)."""
import re

from ... import names
from ...i18n import t
from .. import files, generation, mark, modules, warn

_cache = {}


def _builtin():
    from . import claude, codex, opencode, shell, sidecar
    return [claude.Claude(), codex.Codex(), sidecar.Sidecar(), opencode.OpenCode(), shell.Shell()]


def all_engines():
    """{name: engine} in the order they are listed."""
    from . import Engine, declared
    yaml_files = files('engines/*.yaml') + files('engines/*.yml')
    loaded = modules()
    now = (mark(yaml_files), generation())
    if _cache.get('mark') == now:
        return _cache['engines']
    found = {engine.name: engine for engine in _builtin()}
    replaced = {}

    def take(engine):
        before = found.get(engine.name)
        if before is not None and before.source != engine.source:
            replaced.setdefault(engine.name, []).append(before.source)
        found[engine.name] = engine
    for path, module in loaded:
        for engine in getattr(module, 'ENGINES', None) or []:
            if isinstance(engine, Engine) and re.fullmatch(names.ID_PATTERN, engine.name or ''):
                engine.source = str(path)
                take(engine)
            else:
                warn(path, t('cli.plugins.not_engine'))
    for path in yaml_files:
        try:
            take(declared.load(path))
        except (OSError, ValueError) as exc:
            warn(path, str(exc)[:200])
    _cache.update(mark=now, engines=found, replaced=replaced)
    return found


def replaced():
    """{name: [sources]} of the definitions that a later one of the same name replaced."""
    all_engines()
    return _cache['replaced']


def get(name):
    """The engine of this name, or None when this machine does not know it."""
    return all_engines().get(name)


def known(name):
    return name in all_engines()


def sources():
    return {name: engine.source for name, engine in all_engines().items()}
