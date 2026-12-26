"""Warnings about a job definition that can start but probably does not do what its author meant: a misspelled key or
`{name}`, a value that some tasks lack, a command that the shell cannot read. `validate` and `start` print them."""
import difflib
import re
import subprocess

import yaml

from . import shellvalues
from .i18n import t

COMMAND = {'command'}
KEYS = {'': {'schema', 'name', 'title', 'description', 'language', 'input', 'output', 'tasks', 'stages', 'prompt', 'order', 'parallel', 'assignment',
             'setup', 'done', 'finish', 'limits', 'engine_command', 'local_dir', 'permissions', 'page', 'runners'},
        'tasks': {'list', 'glob', 'command', 'id_pattern'}, 'prompt': {'template'}, 'parallel': {'max_total', 'default'}, 'setup': COMMAND,
        'done': {'files', 'command', 'reported'}, 'finish': COMMAND | {'dry_run_env'}, 'page': {'columns', 'files'},
        'limits': {'timeout_minutes', 'retries', 'quick_fail_seconds', 'quick_fail_limit', 'quick_fail_wait_seconds'}}
GLOB = {'pattern', 'id'}
TASK = {'id', 'vars', 'weight', 'priority', 'after', 'stage', 'skip', 'pin_runner', 'pin_host'}
WORKER = {'name', 'host', 'engine', 'model', 'effort', 'concurrency', 'account', 'account_aliases', 'engine_command', 'label', 'released',
          'usage_margin', 'usage_cap'}
SHOWN = 5       # how many tasks a warning names


def near(word, known):
    """The known word that `word` was probably meant to be, or ''."""
    longer = sorted(x for x in known if x.startswith(word + '_'))
    return next(iter(difflib.get_close_matches(word, sorted(known), 1, .7) or longer), '')


def _tasks(ids):
    return ', '.join(ids[:SHOWN]) + (', …' if len(ids) > SHOWN else '')


def _keys(place, given, known):
    for key in given:
        if key not in known and not str(key).startswith(('x-', '_')):
            meant = near(str(key), known)
            yield t('cli.check.key_near', place=place, item=str(key), near=meant) if meant else t('cli.check.key', place=place, item=str(key))


def _all_keys(job, definitions):
    from .plugins import engines
    yield from _keys('job.yaml', job, KEYS[''])
    for section, known in KEYS.items():
        if section:
            yield from _keys(section, job.get(section) or {}, known)
    yield from _keys('tasks.glob', (job.get('tasks') or {}).get('glob') or {}, GLOB)
    for runner in job.get('runners') or []:
        engine = engines.get(runner.get('engine'))
        if engine is not None:      # an engine of another machine may have fields that are not known here
            yield from _keys(f'runners: {runner["name"]}', runner, WORKER | {item['key'] for item in engine.fields})
    seen = {}
    for task in definitions:
        for key in task:
            if key not in TASK:
                seen.setdefault(key, task['id'])
    for key, task_id in seen.items():
        yield from _keys(f'tasks: {task_id}', [key], TASK)


def _repeated(source):
    """Keys that stand twice in one mapping of job.yaml; YAML keeps only the last."""
    waiting = [yaml.compose(source, Loader=yaml.SafeLoader)]
    while waiting:
        node = waiting.pop()
        if isinstance(node, yaml.SequenceNode):
            waiting += node.value
        elif isinstance(node, yaml.MappingNode):
            seen = set()
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    if key.value in seen and key.value != '<<':
                        yield t('cli.check.key_twice', item=key.value, line=key.start_mark.line + 1)
                    seen.add(key.value)
                waiting.append(value)


def _plain(command):
    """A command without the parts where braces belong to another program: what stands in single quotes or in a document."""
    return re.sub(r"'[^']*'", "''", command.split('<<', 1)[0])


def _texts(job, template):
    """(where, text, strict) for every text with `{name}`. strict: no other braces with a word are expected in it."""
    shell = any(r['engine'] == 'shell' and not r.get('released') for r in job['runners'])
    yield 'prompt', template, False
    for section in ('setup', 'done', 'finish'):
        yield f'{section}.command', (job.get(section) or {}).get('command') or '', True
    if shell:
        yield 'engine_command', job.get('engine_command') or '', True
    for runner in job['runners']:
        if runner['engine'] == 'shell' and not runner.get('released') and runner.get('engine_command'):
            yield f'runners: {runner["name"]}: engine_command', runner['engine_command'], True
    for name in (job.get('done') or {}).get('files') or []:
        yield 'done.files', name, True
    for field in ('allow', 'write'):
        for text in (job.get('permissions') or {}).get(field) or []:
            yield f'permissions.{field}', text, True


def _placeholders(job, definitions, template):
    own = shellvalues.OWN
    given = {name for task in definitions for name in task['vars']}
    known = own | {name for name in given if shellvalues.NAME.fullmatch('{' + name + '}')}
    texts = list(_texts(job, template))
    for name in sorted(given & own):
        yield t('cli.check.reserved', name=name)
    for name in sorted(given - known):
        if any('{' + name + '}' in text for _, text, _ in texts):
            yield t('cli.check.value_name', name=name)
    if not (job.get('input') or {}).get('dir'):
        if any('{in_dir}' in text for _, text, _ in texts) or 'glob' not in job['tasks'] and any('{in_dir}' in str(value) for task in definitions for value in task['vars'].values()):
            yield t('cli.check.no_input_dir', name='in_dir')
    if not definitions:
        return
    said = set()
    for place, text, strict in texts:
        plain = _plain(text) if place.endswith('command') else text
        for found in shellvalues.NAME.finditer(text):
            name = found[1]
            if (place, name) in said:
                continue
            if name in known:
                lacking = [] if name in own else [task['id'] for task in definitions if name not in task['vars']]
                if lacking:
                    said.add((place, name))
                    yield t('cli.check.value_lacking', place=place, name=name, tasks=_tasks(lacking), count=len(lacking))
                continue
            meant = near(name, known)
            if text[found.start() - 1:found.start()] == '$' or not meant and not (strict and found[0] in plain and name != 'print'):
                continue        # ${name} of the shell, or braces that can belong to JSON or another program
            said.add((place, name))
            yield t('cli.check.value_near', place=place, name=name, near=meant) if meant else t('cli.check.value', place=place, name=name)
    if 'glob' not in job['tasks']:
        for name in sorted({found for task in definitions for value in task['vars'].values() for found in shellvalues.NAME.findall(str(value))
                            if found not in own and found in task['vars']}):
            yield t('cli.check.value_in_vars', name=name)


def _syntax(job, definitions):
    """Commands that /bin/sh of this machine cannot read. `-n` runs nothing."""
    if not definitions:
        return
    values = definitions[0]['vars'] | {name: name for name in shellvalues.OWN}
    for place, text, _ in _texts(job, ''):
        if not place.endswith('command') or not text:
            continue
        try:
            done = subprocess.run(['/bin/sh', '-n', '-c', shellvalues.command(text, values)[0]], capture_output=True, text=True, timeout=10,
                                  stdin=subprocess.DEVNULL)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if done.returncode:
            yield t('cli.check.syntax', place=place, reason=' '.join(done.stderr.split())[:200])


def warnings(job, definitions, template='', source=''):
    found = [*_repeated(source), *_all_keys(job, definitions), *_placeholders(job, definitions, template), *_syntax(job, definitions)]
    if not definitions:
        found.append(t('cli.check.no_tasks'))
    same = {}
    for task in definitions:
        same.setdefault(task['id'].casefold(), []).append(task['id'])
    found += [t('cli.check.same_folder', tasks=_tasks(ids)) for ids in same.values() if len(ids) > 1]
    active = [r for r in job['runners'] if not r.get('released')]
    if 'max_total' not in (job.get('parallel') or {}) and len(active) > 1:
        found.append(t('cli.check.one_at_a_time', count=len(active)))
    return list(dict.fromkeys(found))
