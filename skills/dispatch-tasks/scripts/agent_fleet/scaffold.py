"""`new`: make a job folder by copying a job template, built in or from a plugin folder (plugins.extras)."""
import os
import shutil
from pathlib import Path

import yaml

from . import names
from .i18n import t
from .plugins import extras


def _templates():
    return {row['name']: row for row in extras()['templates']}


def _about(path):
    """Title and description of a template's job.yaml, to choose by. A template that cannot be read is listed bare."""
    try:
        job = yaml.safe_load((Path(path) / 'job.yaml').read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError):
        job = None
    job = job if isinstance(job, dict) else {}
    return {key: str(job[key]) for key in ('title', 'description') if job.get(key)}


def listing():
    return [{'name': name, 'source': row['folder'], 'path': row['path']} | _about(row['path'])
            for name, row in sorted(_templates().items())]


def new(template, folder):
    """Copy a template to a folder that does not exist yet."""
    found = _templates()
    row = found.get(template)
    if not row:
        raise ValueError(t('cli.new.unknown', name=template, names=', '.join(sorted(found))))
    target = Path(os.path.abspath(os.path.expanduser(folder)))
    if os.path.lexists(target):
        raise ValueError(t('cli.new.exists', path=str(target)))
    shutil.copytree(row['path'], target, ignore=shutil.ignore_patterns('__pycache__', '.DS_Store'))
    return {'folder': str(target), 'template': template, 'source': row['folder'],
            'files': sorted(p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()),
            'next': t('cli.new.next_prompt' if (target / 'prompt.md').is_file() else 'cli.new.next',
                      folder=str(target), tool=names.TOOL)}
