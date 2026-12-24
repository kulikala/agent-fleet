"""The output of the list commands for people. With --json, a command prints its data instead."""
import datetime as dt
import unicodedata

from . import places
from .i18n import t


def text_width(text):
    """The columns a text takes in a terminal: East Asian wide characters take two."""
    return sum(2 if unicodedata.east_asian_width(char) in 'WF' else 1 for char in text)


def table(rows, indent=''):
    """Rows of texts as lines with aligned columns. Line breaks and control characters, which a record of another machine
    can hold, become spaces."""
    rows = [[' '.join(''.join(char if char.isprintable() else ' ' for char in str(cell)).split()) for cell in row] for row in rows]
    widths = [max(map(text_width, column)) for column in zip(*rows)]
    return [(indent + '  '.join(cell + ' ' * (width - text_width(cell)) for cell, width in zip(row, widths))).rstrip() for row in rows]


def lines(rows):
    return '\n'.join(table(rows)) if rows else t('cli.list.empty')


def plugins(found):
    """`plugins list` for people: a table per kind, leaving out the kinds that have nothing."""
    def place(row):
        source = row.get('source') or row['path']
        source = t('cli.plugins.list.built_in') if 'built-in' in (source, row.get('folder')) else places.display(source)
        replaced = row.get('replaced')
        return source + (' ' + t('cli.plugins.list.replaces', paths=', '.join(p if p == 'built-in' else places.display(p) for p in replaced)) if replaced else '')

    def folder_state(row):
        if row['loaded']:
            return t('cli.plugins.list.loaded')
        return t('cli.plugins.list.missing') if row['missing'] else t('cli.plugins.list.not_loaded', why=row['skipped'])

    kinds = [
        (t('cli.plugins.list.engines'), [(r['name'], r['label'], t('cli.plugins.list.available') if r['available'] else t('cli.plugins.list.unavailable', why=r['reason']), place(r))
                                         for r in found['engines']]),
        (t('cli.plugins.list.links'), [(r['name'], r['label'], place(r)) for r in found['links']]),
        *((heading, [(r['name'], place(r)) for r in found[kind]]) for kind, heading in (
            ('lang', t('cli.plugins.list.lang')), ('openers', t('cli.plugins.list.openers')),
            ('events', t('cli.plugins.list.events')), ('templates', t('cli.plugins.list.templates')))),
        (t('cli.plugins.list.folders'), [(r['name'] or '-', folder_state(r), places.display(r['path'])) for r in found['plugin_dirs']])]
    return '\n\n'.join('\n'.join([heading, *table(rows, '  ')]) for heading, rows in kinds if rows)


def items(found):
    """`ui list`: the id, where the page shows it, what fills it and where it is defined."""
    return lines([(r['id'], r['where'], r['kind'], places.display(r['source'])) for r in found])


def languages(found):
    """`lang list`: the code, the name, how much is translated and where the texts come from, with what to do about a pack that lacks texts."""
    origins = {'shipped': t('cli.plugins.list.built_in'), 'plugin': t('cli.list.from_plugin'), 'user': t('cli.list.from_user')}
    rows = table([(r['code'], r['name'], t('cli.list.untranslated', count=r['missing']) if r['missing'] else t('cli.list.translated'),
                   ', '.join(origins.get(part, part) for part in r['source'].split('+'))) for r in found])
    return '\n'.join(line for row, text in zip(found, rows) for line in (text, *(['  ' + row['next']] if 'next' in row else [])))


def templates(found):
    """`new --list`: the name, the title and where it comes from."""
    return lines([(r['name'], r.get('title', ''), t('cli.plugins.list.built_in') if r['source'] == 'built-in' else places.display(r['source'])) for r in found])


def milestones(found):
    """`events list`: the time on this machine's clock, the kind, the run and the title."""
    def clock(value):
        try:
            return dt.datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M')
        except (TypeError, ValueError):
            return str(value or '-')
    return lines([(clock(r.get('time')), r.get('kind', ''), r.get('run_id') or '-', r.get('title', '')) for r in found])


def runs(found):
    """`runs`: one run id per line."""
    return lines([(r,) for r in found])
