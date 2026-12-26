"""Checks of this machine's setup, above all of the folder that holds the ledger.

The ledger works only in a folder where a new file can be made under a name exactly once, and where the files are
really on this machine (a synced folder may keep only placeholders and fetch the content on demand).
"""
import json
import os
import stat
import uuid
from pathlib import Path

from . import config, events, jobcheck, ledger, names, places, timer
from .i18n import t

SAMPLE = 200   # how many existing ledger files are looked at for placeholders


INLINE = 4096   # file systems such as NTFS and Btrfs keep the content of a small file in its record, so it uses no blocks


def _placeholder(info):
    """A file whose content is not on this machine: it has a size but no blocks, or the macOS dataless flag."""
    dataless = getattr(info, 'st_flags', 0) & getattr(stat, 'SF_DATALESS', 0x40000000)
    return bool(dataless) or (info.st_size > INLINE and getattr(info, 'st_blocks', 1) == 0)


def _folder_checks(base, label):
    found = []
    add = lambda key, ok, detail='': found.append({'check': f'{label}.{key}', 'ok': bool(ok), 'detail': str(detail)})
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        add('writable', False, t('cli.doctor.cannot_create', reason=exc.strerror or str(exc)))
        return found
    folder = base / '.doctor'
    name = f'{uuid.uuid4().hex[:12]}.json'
    text = 'x' * 4096
    try:
        ledger.create(folder / name, {'check': text}, scrub=False)
        add('writable', True)
    except OSError as exc:
        add('writable', False, exc.strerror or str(exc))
        return found
    try:
        try:
            info = (folder / name).stat()
            size = len((folder / name).read_bytes())
            add('local', size == info.st_size and size > len(text) and not _placeholder(info),
                '' if size == info.st_size and not _placeholder(info) else t('cli.doctor.not_local'))
        except OSError as exc:
            add('local', False, exc.strerror or str(exc))
        try:
            ledger.create(folder / name, {'check': 'again'}, scrub=False)
            add('exclusive_link', False, t('cli.doctor.not_exclusive'))
        except FileExistsError:
            add('exclusive_link', True)
        except OSError as exc:
            add('exclusive_link', False, exc.strerror or str(exc))
        try:
            fd = os.open(folder / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            add('exclusive_create', False, t('cli.doctor.not_exclusive'))
        except FileExistsError:
            add('exclusive_create', True)
        except OSError as exc:
            add('exclusive_create', False, exc.strerror or str(exc))
    finally:
        (folder / name).unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
    # Files that other machines wrote must be readable without a download
    seen = remote = 0
    for root, dirs, names_ in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for item in names_:
            if item.startswith('.') or seen >= SAMPLE:
                continue
            try:
                remote += _placeholder(os.stat(os.path.join(root, item)))
                seen += 1
            except OSError:
                continue
        if seen >= SAMPLE:
            break
    add('files_local', remote == 0, t('cli.doctor.placeholders', count=remote, seen=seen) if remote else t('cli.doctor.sampled', seen=seen))
    return found


def _plugin_warnings():
    """Plugin folders that are not loaded, and names that a later definition took over."""
    from .plugins import extras, links, manifest
    from .plugins import engines as engine_plugins
    found = []
    given = config.get('plugin_dirs')
    for folder in manifest.configured():
        if folder.missing and given and folder.path != manifest.default_folder():
            found.append({'check': 'plugins.folder', 'detail': t('cli.doctor.plugin_missing', path=str(folder.path))})
        elif folder.skipped:
            found.append({'check': 'plugins.folder', 'detail': t('cli.plugins.ignored', path=str(folder.path), why=folder.skipped)})
    replaced = [(name, old) for table in (engine_plugins.registry.replaced(), links.replaced()) for name, old in table.items()]
    replaced += [(row['name'], row['replaced']) for row in extras()['templates'] if row['replaced']]
    for name, old in replaced:
        found.append({'check': 'plugins.replaced', 'detail': t('cli.doctor.plugin_replaced', name=name, sources=', '.join(old))})
    return found


def run():
    """Every check with its result. `ok` of the whole is False when one check fails."""
    found, warnings = [], []
    add = lambda key, ok, detail='': found.append({'check': key, 'ok': bool(ok), 'detail': str(detail)})
    add('config.file', True, str(config.config_path()) + ('' if config.config_path().exists() else ' ' + t('cli.doctor.no_file')))
    try:
        add('config.host', True, config.host())
    except ValueError as exc:
        add('config.host', False, exc)
    # The checks of this machine's own folders write nothing: the id and the work folder are made on first use
    try:
        made = os.environ.get(names.env('MACHINE_ID')) or (config.state_dir() / 'machine-id').read_text(encoding='utf-8').strip()
    except OSError:
        made = ''
    for key, value in config.load().items():
        if key not in config.KEYS:
            meant = jobcheck.near(str(key), config.KEYS)
            warnings.append({'check': 'config.key', 'detail': t('cli.doctor.key_near', item=str(key), near=meant) if meant else t('cli.doctor.key', item=str(key))})
        elif key not in ('host', 'usage_cap') and value is not None:      # these two have a check of their own
            try:
                config.check(key, value)
            except config.ConfigError as exc:
                add(f'config.{key}', False, exc)
    add('config.machine_id', True, made[:8] + '...' if made else t('cli.doctor.on_first_use'))
    for name, path in config.roots().items():
        add(f'roots.{name}', path.is_dir(), str(path) if path.is_dir() else t('cli.doctor.no_folder', path=str(path)))
    base = None
    try:
        base = places.ledger_root()
        add('ledger.place', True, places.ledger_place())
        if places.below_home(places.ledger_place()):   # fine for one machine; said aloud because nobody else can join
            warnings.append({'check': 'ledger.place', 'detail': t('cli.doctor.ledger_home', place=places.ledger_place())})
    except ValueError as exc:
        add('ledger.place', False, exc)
    if base is not None:
        found += _folder_checks(base, 'ledger')
        try:
            ledger.check_format(base)
            add('ledger.format', True, str(names.LEDGER_FORMAT))
        except ValueError as exc:
            add('ledger.format', False, exc)
        try:
            where = events.events_dir()
            if where != base / 'events':
                found += _folder_checks(where, 'events')
        except ValueError as exc:
            add('events.place', False, exc)
    work = config.work_dir()
    exists = next(folder for folder in (work, *work.parents) if folder.exists())
    add('work_dir', exists.is_dir() and os.access(exists, os.W_OK | os.X_OK), str(work))
    from . import usagelib
    ceiling = config.get('usage_cap')
    add('usage_cap', ceiling in (None, '') or usagelib.valid_setting(ceiling), 'none' if ceiling in (None, '') else json.dumps(ceiling, ensure_ascii=False))
    warnings += _plugin_warnings()
    which = timer.kind()
    add('timer', True, f'{which}: {timer.state(which)}')
    if note := timer.mismatch(which):
        warnings.append({'check': 'timer.period', 'detail': note})
    return {'ok': all(item['ok'] for item in found), 'checks': found, 'warnings': warnings}
