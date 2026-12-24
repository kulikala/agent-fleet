"""UI items: extra values a person adds to the page (the `ui_items` object of a status).

An item is defined on the machine that builds the status, in the settings (`ui_items:`, a list) or in a file of a
plugin folder (<plugin folder>/ui/*.yaml: one item, or a list of items). The items of a folder with `runs`
(plugins/manifest.py) are shown only on runs whose job name matches:

    id: reviewer                # letters, digits, ".", "_" and "-"
    where: task                 # overview | task | worker
    label: Reviewer             # a text, a message key of a language pack, or {<language code>: <text>}
    format: text                # text | number | percent | link | badge
    value: "{reviewer}"         # a template, or instead of it:
    command: my-values --json   # a command that prints the values

`value` is a template filled once per task, worker or run. It can use
    task      the task's vars, then id, state, stage, runner, host, attempt, priority, weight, result, cost_usd, and
              the fields of the worker that holds the task as runner_<field>
    worker    name, host, engine, label, model, effort, account, concurrency, the engine's own fields, and alive,
              stopped, released, done, cost_usd
    overview  run_id, name, title, host and the counts all, pending, running, paused, blocked, failed, done, skipped, cost_usd
An item whose template names something that has no value is left out for that row. `text:` (a template too) gives a
`link` item its text.

`command` belongs to the settings and plugin folders of this machine: a job definition and the ledger cannot name one.
In a file of a plugin folder, a first word that starts with ./ is a file of that folder. It runs
during the periodic step, at most once per `every` seconds (default 60), with a time limit (`timeout`, default 10
seconds) and AGENT_FLEET_RUN_ID and AGENT_FLEET_UI_ITEM in its environment, and prints JSON:

    {"overview": <value>, "task": {<task id>: <value>}, "worker": {<worker name>: <value>}}

Only the part for the item's `where` is used. When the command fails, the last values stay and a warning is printed.

A value is a text, a number, or for `link` {"url": <https URL>, "text": <text>}. The periodic step (`tend`) computes
the values and keeps them in the state folder of this machine; whatever builds a status reads them from there.

A tab of the page is defined in the same places, and only there, with `where: tab`:

    id: quality                 # the page's address of the tab is x-<id>; items and tabs share one set of ids
    where: tab
    label: {en: Quality, ja: ...}
    icon: BadgeCheck            # a lucide icon name (optional)
    blocks:
      - {kind: values, items: [avg_score]}                      # ids of `where: overview` items
      - {kind: table, rows: task, columns: [id, state, score]}  # rows: task | worker; fields and item ids
      - {kind: table, rows: command, id: by_author}             # rows that the tab's command prints
      - {kind: markdown, id: summary}                           # text that the tab's command prints
      - {kind: action, label: Re-check, text: "Re-run the check"}  # a button that sends the text as a request
    command: quality-report --json   # needed by `rows: command` and markdown blocks; `every`, `timeout` as for items

The command prints {"tab": {<block id>: <value>}}: for a table {"columns": [{"label", "format"}], "rows": [[cell, ...]]},
for markdown a string. A job has at most TABS tabs, a tab BLOCKS blocks, a block ROWS rows and BLOCK_BYTES bytes; what is
beyond is cut, and `cut: true` on the tab or the block's value says so.
"""
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time

import yaml

from . import config, i18n, names, plugins, shim
from .i18n import t
from .queue import read_json, write_json

WHERE = ('overview', 'task', 'worker')
FORMATS = ('text', 'number', 'percent', 'link', 'badge')
WORD = re.compile(r'\{([A-Za-z_][A-Za-z_0-9]*)\}')
TIMEOUT, EVERY = 10, 60
TABS, BLOCKS, ROWS, BLOCK_BYTES = 8, 12, 500, 64 * 1024
ACTION_TEXT = 4000          # the longest text of a request (ops.py)
BLOCK_KEYS = {'values': {'items'}, 'table': {'rows', 'columns', 'id'}, 'markdown': {'id'}, 'action': {'label', 'text'}}
TASK_FIELDS = ('id', 'state', 'stage', 'runner', 'host', 'attempt', 'priority', 'weight', 'result', 'cost_usd')
WORKER_FIELDS = ('name', 'host', 'engine', 'label', 'model', 'effort', 'account', 'concurrency', 'alive', 'stopped', 'released', 'done', 'cost_usd')


# ---- definitions ----

def _is_label(label):
    return (isinstance(label, str) and bool(label)) or (isinstance(label, dict) and bool(label) and all(isinstance(k, str) and isinstance(v, str) for k, v in label.items()))


def _is_command(command):
    return (isinstance(command, str) and bool(command.strip())) or (isinstance(command, list) and bool(command) and all(isinstance(w, str) for w in command))


def _is_id(value):
    return isinstance(value, str) and bool(re.fullmatch(names.ID_PATTERN, value))


def _seconds(ident, item):
    for key in ('timeout', 'every'):
        if item.get(key) is not None and not (isinstance(item[key], (int, float)) and not isinstance(item[key], bool) and item[key] > 0):
            raise ValueError(t('cli.ui.item.seconds', id=ident, name=key))


def _block(ident, number, block):
    """One block of a tab as it is used, or ValueError."""
    def bad(why):
        return ValueError(t('cli.ui.tab.block', id=ident, number=number, why=why))
    if not isinstance(block, dict):
        raise bad(t('cli.ui.item.not_mapping'))
    kind = block.get('kind')
    if kind not in BLOCK_KEYS:
        raise bad(t('cli.ui.tab.kind', choices=', '.join(BLOCK_KEYS)))
    unknown = sorted(set(map(str, block)) - BLOCK_KEYS[kind] - {'kind'})
    if unknown:
        raise bad(t('cli.ui.item.unknown_keys', keys=', '.join(unknown)))

    def ids(key):
        given = block.get(key)
        if not (isinstance(given, list) and given and all(_is_id(x) for x in given)):
            raise bad(t('cli.ui.tab.ids', name=key))
        return list(given)

    def own_id():
        if not _is_id(block.get('id')):
            raise bad(t('cli.ui.item.id'))
        return block['id']

    if kind == 'values':
        return {'kind': kind, 'items': ids('items')}
    if kind == 'markdown':
        return {'kind': kind, 'id': own_id()}
    if kind == 'action':
        label, text = block.get('label'), block.get('text')
        if not _is_label(label):
            raise bad(t('cli.ui.tab.label'))
        if not (isinstance(text, str) and text.strip() and len(text) <= ACTION_TEXT):
            raise bad(t('cli.ui.tab.text', limit=ACTION_TEXT))
        return {'kind': kind, 'label': label, 'text': text}
    rows = block.get('rows')
    if rows not in ('task', 'worker', 'command'):
        raise bad(t('cli.ui.tab.rows'))
    if set(block) & ({'columns'} if rows == 'command' else {'id'}):
        raise bad(t('cli.ui.tab.rows'))
    return {'kind': kind, 'rows': rows, 'id': own_id()} if rows == 'command' else {'kind': kind, 'rows': rows, 'columns': ids('columns')}


def _check_tab(ident, item):
    unknown = sorted(set(map(str, item)) - {'id', 'where', 'label', 'icon', 'blocks', 'command', 'timeout', 'every'})
    if unknown:
        raise ValueError(t('cli.ui.item.unknown_keys', keys=', '.join(unknown)))
    label, icon, blocks, command = item.get('label', ident), item.get('icon'), item.get('blocks'), item.get('command')
    if not _is_label(label):
        raise ValueError(t('cli.ui.item.label', id=ident))
    if icon is not None and not (isinstance(icon, str) and re.fullmatch(r'[A-Za-z0-9-]{1,64}', icon)):
        raise ValueError(t('cli.ui.tab.icon', id=ident))
    if not isinstance(blocks, list) or not blocks:
        raise ValueError(t('cli.ui.tab.blocks', id=ident))
    checked = [_block(ident, number, block) for number, block in enumerate(blocks, 1)]
    own = [block['id'] for block in checked if 'id' in block]
    if len(own) != len(set(own)):
        raise ValueError(t('cli.ui.tab.twice', id=ident))
    if command is not None and not _is_command(command):
        raise ValueError(t('cli.ui.item.command', id=ident))
    if bool(own) != (command is not None):
        raise ValueError(t('cli.ui.tab.command', id=ident))
    _seconds(ident, item)
    return {'id': ident, 'where': 'tab', 'label': label, 'icon': icon, 'blocks': checked,
            **{key: item[key] for key in ('command', 'timeout', 'every') if item.get(key) is not None}}


def check(item):
    """An item or a tab as it is used, or ValueError that names what is wrong."""
    if not isinstance(item, dict):
        raise ValueError(t('cli.ui.item.not_mapping'))
    if item.get('where') == 'tab':
        if not _is_id(item.get('id')):
            raise ValueError(t('cli.ui.item.id'))
        return _check_tab(item['id'], item)
    unknown = sorted(set(map(str, item)) - {'id', 'where', 'label', 'format', 'value', 'command', 'text', 'timeout', 'every'})
    if unknown:
        raise ValueError(t('cli.ui.item.unknown_keys', keys=', '.join(unknown)))
    ident = item.get('id')
    if not _is_id(ident):
        raise ValueError(t('cli.ui.item.id'))
    if item.get('where') not in WHERE:
        raise ValueError(t('cli.ui.item.where', id=ident, choices=', '.join((*WHERE, 'tab'))))
    form = item.get('format', 'text')
    if form not in FORMATS:
        raise ValueError(t('cli.ui.item.format', id=ident, choices=', '.join(FORMATS)))
    label = item.get('label', ident)
    if not _is_label(label):
        raise ValueError(t('cli.ui.item.label', id=ident))
    value, command = item.get('value'), item.get('command')
    if (value is None) == (command is None):
        raise ValueError(t('cli.ui.item.either', id=ident))
    if value is not None and not isinstance(value, (str, int, float)):
        raise ValueError(t('cli.ui.item.value', id=ident))
    if command is not None and not _is_command(command):
        raise ValueError(t('cli.ui.item.command', id=ident))
    _seconds(ident, item)
    if item.get('text') is not None and not isinstance(item['text'], str):
        raise ValueError(t('cli.ui.item.text', id=ident))
    return {'id': ident, 'where': item['where'], 'label': label, 'format': form,
            **{key: item[key] for key in ('value', 'command', 'text', 'timeout', 'every') if item.get(key) is not None}}


def read_file(path):
    """The items of one YAML file (a mapping is one item, a list several). ValueError names what is wrong."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(t('cli.ui.item.unreadable', file=path.name, why=str(exc)[:200])) from None
    rows = data if isinstance(data, list) else [data]
    return [check(row) for row in rows]


def _from_folder(command, folder):
    """The command of an item of a plugin folder, with ./... resolved against that folder."""
    words = shlex.split(command) if isinstance(command, str) else list(command)
    if not words or not words[0].startswith('./'):
        return command
    return [plugins.local_word(words[0], folder), *words[1:]]


def definitions(warn=True, job_name=None):
    """Every item of this machine with its source, the settings first: [(item, source)]. A later item with an id that
    is taken, and anything unusable, is skipped with a warning.

    With a job name, only what applies to that job: the settings and the folders whose `runs` match it. Without one,
    every item of every folder; folders with different `runs` may then use the same id."""
    found, seen = [], set()      # seen: (id, runs); empty runs: taken for every job

    def take(row, source, runs=(), folder=None):
        try:
            item = check(row)
            if folder and 'command' in item:
                item['command'] = _from_folder(item['command'], folder)
            mine = () if job_name is not None else tuple(runs)
            if (item['id'], ()) in seen or (item['id'], mine) in seen:
                raise ValueError(t('cli.ui.item.twice', id=item['id']))
        except ValueError as exc:
            if warn:
                print(f'{names.TOOL}: ' + t('cli.ui.item.ignored', source=source, why=str(exc)), file=sys.stderr)
            return
        seen.add((item['id'], mine))
        found.append((item, source))

    given = config.get('ui_items') or []
    for row in given if isinstance(given, list) else []:
        take(row, 'settings')
    runs = {folder.path: folder.runs for folder in plugins.for_run(job_name)}
    for path in plugins.files('ui/*.yaml', job_name) + plugins.files('ui/*.yml', job_name):
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, yaml.YAMLError) as exc:   # ValueError: not UTF-8
            if warn:
                print(f'{names.TOOL}: ' + t('cli.ui.item.ignored_file', source=str(path), why=str(exc)[:200]), file=sys.stderr)
            continue
        for row in data if isinstance(data, list) else [data]:
            take(row, str(path), runs.get(path.parent.parent, ()), path.parent.parent)
    return found


def _label(label):
    """A label for the status: a text that is a key of a language pack becomes a message object."""
    if isinstance(label, str) and re.fullmatch(r'(ui|msg|x)\.[A-Za-z0-9_.-]+', label) and any(label in pack['messages'] for pack in i18n.packs().values()):
        return i18n.msg(label)
    return label


def _of_job(job_name, warn=False):
    """(items, tabs) of one job. Tabs beyond TABS are left out."""
    found = [item for item, _ in definitions(warn=warn, job_name=job_name)]
    tabs = [item for item in found if item['where'] == 'tab']
    if warn:
        for tab in tabs[TABS:]:
            print(f'{names.TOOL}: ' + t('cli.ui.tab.too_many', id=tab['id'], limit=TABS), file=sys.stderr)
    return [item for item in found if item['where'] != 'tab'], tabs[:TABS]


def public_defs(items):
    return [{'id': item['id'], 'where': item['where'], 'label': _label(item['label']), 'format': item['format']} for item in items]


def public_tabs(tabs):
    found = []
    for tab in tabs:
        blocks = [dict(block, label=_label(block['label'])) if 'label' in block else block for block in tab['blocks'][:BLOCKS]]
        found.append({'id': tab['id'], 'label': _label(tab['label']), 'icon': tab['icon'], 'blocks': blocks,
                      **({'cut': True} if len(tab['blocks']) > BLOCKS else {})})
    return found


# ---- values ----

def store(run_id):
    return config.state_dir() / 'ui' / f'{run_id}.json'


def _kept(path):
    try:
        kept = read_json(path)
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _fill(template, values):
    """The filled template, or None when it names something that has no value."""
    missing = []

    def one(match):
        value = values.get(match[1])
        if value is None or value == '' or isinstance(value, (dict, list)):
            missing.append(match[1])
            return ''
        return str(value)
    text = WORD.sub(one, str(template))
    return None if missing else text


def shape(item, value, text=None):
    """A value in the form of the item's format, or None when it does not fit."""
    form = item['format']
    if value is None or value == '':
        return None
    if form in ('number', 'percent'):
        if isinstance(value, bool):
            return None
        try:
            number = value if isinstance(value, (int, float)) else float(str(value).strip().rstrip('%'))
        except ValueError:
            return None
        if isinstance(number, float) and not math.isfinite(number):
            return None            # NaN and Infinity are not JSON: the page could not read the status
        return int(number) if isinstance(number, float) and number.is_integer() and not isinstance(value, float) else number
    if form == 'link':
        if isinstance(value, dict):
            value, text = value.get('url'), value.get('text') or text
        if not isinstance(value, str) or not re.fullmatch(r'https://\S+', value):
            return None
        return {'url': value, 'text': str(text)[:200] if text else value}
    if isinstance(value, (dict, list)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)[:500]


def _rows(data):
    """What templates can use, per place: {'overview': {'': values}, 'task': {id: values}, 'worker': {name: values}}."""
    job = data.get('job') or {}
    workers = {r['name']: r for r in data.get('runners') or []}
    overview = {k: v for k, v in (data.get('totals') or {}).items() if not isinstance(v, (dict, list))}
    overview |= {'run_id': job.get('run_id'), 'name': job.get('name'), 'title': job.get('title'), 'host': data.get('host')}
    tasks = {}
    for task in data.get('tasks') or []:
        values = {k: v for k, v in (task.get('vars') or {}).items()}
        worker = workers.get(task.get('runner')) or {}
        values |= {f'runner_{k}': v for k, v in worker.items() if not isinstance(v, (dict, list))}
        values |= {k: task.get(k) for k in TASK_FIELDS}
        tasks[task['id']] = values
    # a worker's own fields (whatever its engine added) and what the status tells about it
    return {'overview': {'': overview}, 'task': tasks,
            'worker': {name: {k: v for k, v in r.items() if not isinstance(v, (dict, list))} for name, r in workers.items()}}


def _output(item, run_id):
    """The JSON object that the command of an item or a tab printed."""
    command = item['command']
    words = shlex.split(command) if isinstance(command, str) else list(command)
    done = subprocess.run(words, capture_output=True, text=True, timeout=item.get('timeout', TIMEOUT), stdin=subprocess.DEVNULL,
                          cwd=config.state_dir(), env=shim.child_env(**{names.env('RUN_ID'): run_id, names.env('UI_ITEM'): item['id']}))
    if done.returncode != 0:
        raise ValueError(t('cli.ui.item.exit', code=done.returncode))
    try:
        data = json.loads(done.stdout)
    except ValueError:
        raise ValueError(t('cli.ui.item.not_json')) from None
    if not isinstance(data, dict):
        raise ValueError(t('cli.ui.item.not_object'))
    return data


def _run_command(item, run_id):
    """What the item's command printed, as {key: value} for the item's place ({'': value} for the overview)."""
    part = _output(item, run_id).get(item['where'])
    if item['where'] == 'overview':
        if isinstance(part, dict) and 'url' not in part:   # {"<item id>": value} is accepted as well
            part = part.get(item['id'])
        found = {'': part}
    else:
        found = {str(k): v for k, v in part.items()} if isinstance(part, dict) else {}
    return {k: shaped for k, v in found.items() if (shaped := shape(item, v)) is not None}


def _size(value):
    return len(json.dumps(value, ensure_ascii=False).encode('utf-8', 'replace'))


def _table(value):
    """A table of a command within the limits; ValueError when it is not one."""
    columns, rows = (value.get('columns'), value.get('rows')) if isinstance(value, dict) else (None, None)
    if not (isinstance(columns, list) and columns and isinstance(rows, list) and all(isinstance(row, list) for row in rows)):
        raise ValueError(t('cli.ui.tab.not_table'))
    heads = []
    for column in columns:
        if not (isinstance(column, dict) and _is_label(column.get('label')) and column.get('format', 'text') in FORMATS):
            raise ValueError(t('cli.ui.tab.not_table'))
        heads.append({'label': _label(column['label']), 'format': column.get('format', 'text')})
    found = {'columns': heads, 'rows': []}
    size = _size(found) + len(', "cut": true')
    if size > BLOCK_BYTES:
        raise ValueError(t('cli.ui.tab.not_table'))
    for row in rows[:ROWS]:
        cells = [shape(head, row[i]) if i < len(row) else None for i, head in enumerate(heads)]
        size += _size(cells) + 2
        if size > BLOCK_BYTES:
            break
        found['rows'].append(cells)
    if len(found['rows']) < len(rows):
        found['cut'] = True
    return found


def _markdown(value):
    if not isinstance(value, str):
        raise ValueError(t('cli.ui.tab.not_text'))
    text = value[:BLOCK_BYTES]
    while (size := _size({'text': text, 'cut': True})) > BLOCK_BYTES:
        text = text[:min(len(text) - 1, len(text) * BLOCK_BYTES // size)]
    return {'text': text} if len(text) == len(value) else {'text': text, 'cut': True}


def _run_tab(tab, run_id):
    """The values of the command blocks of a tab: {block id: value}. A block the command does not mention has none."""
    part = _output(tab, run_id).get('tab')
    if not isinstance(part, dict):
        raise ValueError(t('cli.ui.tab.no_part'))
    return {block['id']: (_table if block['kind'] == 'table' else _markdown)(part[block['id']])
            for block in tab['blocks'][:BLOCKS] if 'id' in block and part.get(block['id']) is not None}


def _from_command(item, kept, run_id, now, run, **more):
    """The entry that is kept for a command: run again after `every` seconds, or when what is asked of it changed. The
    last values stay when it fails."""
    last = (kept.get('commands') or {}).get(item['id']) or {}
    found = last.get('values') if isinstance(last.get('values'), dict) else {}
    at = last.get('at', 0)
    if now - at >= item.get('every', EVERY) or last.get('command') != item['command'] or any(last.get(k) != v for k, v in more.items()):
        at = now
        if any(last.get(k) != v for k, v in more.items()):
            found = {}                  # the last values may not fit what is asked now
        try:
            found = run(item, run_id)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            why = t('cli.ui.item.timeout', seconds=f'{item.get("timeout", TIMEOUT):g}') if isinstance(exc, subprocess.TimeoutExpired) else str(exc)[:200] or type(exc).__name__
            print(f'{names.TOOL}: ' + t('cli.ui.item.command_failed', id=item['id'], why=why), file=sys.stderr)
    return {'at': at, 'command': item['command'], 'values': found, **more}


def compute(q, data, now=None):
    """Compute the values of every item for one run and keep them in the state folder. True when they changed."""
    now = time.time() if now is None else now
    items, tabs = _of_job(q.job['name'], warn=True)
    path = store(q.run_id)
    kept = _kept(path)
    if not items and not tabs and not kept:
        return False
    rows = _rows(data)
    values = {'overview': {}, 'task': {}, 'worker': {}}
    commands = {}
    for item in items:
        where, ident = item['where'], item['id']
        if 'command' in item:
            commands[ident] = entry = _from_command(item, kept, q.run_id, now, _run_command)
            found = {k: v for k, v in entry['values'].items() if k in rows[where]}   # only for what the run has now
        else:
            found = {}
            for key, row in rows[where].items():
                value = _fill(item['value'], row)
                text = _fill(item['text'], row) if 'text' in item else None
                shaped = shape(item, value, text)
                if shaped is not None:
                    found[key] = shaped
        for key, value in found.items():
            if where == 'overview':
                values['overview'][ident] = value
            else:
                values[where].setdefault(key, {})[ident] = value
    if tabs:
        values['tab'] = {}
    for tab in tabs:
        if 'command' in tab:
            asked = [[block['id'], block['kind']] for block in tab['blocks'][:BLOCKS] if 'id' in block]
            commands[tab['id']] = entry = _from_command(tab, kept, q.run_id, now, _run_tab, blocks=asked)
            if entry['values']:
                values['tab'][tab['id']] = entry['values']
    new = {'values': values, 'commands': commands}
    if {k: kept.get(k) for k in new} == json.loads(json.dumps(new)):
        return False
    write_json(path, new | {'at': now})
    return True


def status(q):
    """The `ui_items` object of a status: the definitions of this machine and the values the periodic step kept."""
    items, tabs = _of_job(q.job['name'])
    defs = public_defs(items)
    values = _kept(store(q.run_id)).get('values') if defs or tabs else None
    known = {where: {d['id'] for d in defs if d['where'] == where} for where in WHERE}
    out = {'overview': {}, 'task': {}, 'worker': {}}
    if isinstance(values, dict):   # only the items that are still defined
        out['overview'] = {k: v for k, v in (values.get('overview') or {}).items() if k in known['overview']}
        for where in ('task', 'worker'):
            for key, row in (values.get(where) or {}).items():
                row = {k: v for k, v in row.items() if k in known[where]}
                if row:
                    out[where][key] = row
    if not tabs:
        return {'defs': defs, 'values': out}
    out['tab'] = {}
    kept = values.get('tab') if isinstance(values, dict) else None
    for tab in tabs:                        # only the blocks that are still defined, of the same kind
        asked = {block['id']: 'rows' if block['kind'] == 'table' else 'text' for block in tab['blocks'][:BLOCKS] if 'id' in block}
        row = {k: v for k, v in ((kept or {}).get(tab['id']) or {}).items() if k in asked and asked[k] in v}
        if row:
            out['tab'][tab['id']] = row
    return {'defs': defs, 'values': out, 'tabs': public_tabs(tabs)}


# ---- the commands `ui list | add | remove` ----

def listing():
    return [{'id': item['id'], 'where': item['where'], **({'format': item['format']} if 'format' in item else {}),
             'kind': 'command' if 'command' in item else 'blocks' if item['where'] == 'tab' else 'value', 'source': source}
            for item, source in definitions()]


def folder():
    """Where `ui add` puts files: the ui folder of the first plugin folder."""
    return plugins.folders()[0] / 'ui'


def add(path):
    """Check a YAML file of items and copy it into the plugin folder. A file of the same name is replaced."""
    path = config.expand(str(path))
    items = read_file(path)
    target = folder() / (path.stem + '.yaml')
    taken = {item['id']: source for item, source in definitions(warn=False) if source != str(target)}
    ids = [item['id'] for item in items]
    for ident in ids:
        if ident in taken or ids.count(ident) > 1:
            raise ValueError(i18n.t('cli.ui.taken', id=ident, source=taken.get(ident, path.name)))
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f'.{target.name}.{os.getpid()}')
    temp.write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
    os.replace(temp, target)
    return {'added': ids, 'file': str(target)}


def remove(ident):
    """Remove one item from the files of the plugin folders. An item of the settings is removed with `config`."""
    for item, source in definitions(warn=False):
        if item['id'] != ident:
            continue
        if source == 'settings':
            raise ValueError(i18n.t('cli.ui.in_settings', id=ident))
        path = config.expand(source)
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
        rest = [row for row in (data if isinstance(data, list) else [data]) if not (isinstance(row, dict) and row.get('id') == ident)]
        if rest:
            temp = path.with_name(f'.{path.name}.{os.getpid()}')
            temp.write_text(yaml.safe_dump(rest, allow_unicode=True, sort_keys=False), encoding='utf-8')
            os.replace(temp, path)
        else:
            path.unlink()
        return {'removed': ident, 'file': str(path)}
    raise ValueError(i18n.t('cli.ui.unknown', id=ident))
