"""Reading and checking a job definition (job.yaml), and making the frozen definition that goes into the ledger."""
from collections import deque
import datetime as dt
import json
import math
import os
import re
import subprocess
from pathlib import Path

import yaml

from . import config, names, places, shellvalues
from .i18n import render, t

SCHEMA = names.JOB_SCHEMA
ID = re.compile(names.ID_PATTERN)
PUBLISH = {'on_done', 'direct'}




def default_concurrency(engine):
    """Runs at a time for a worker that does not say: the engine's own default. An engine that this machine does not
    know (it exists on the worker's machine) counts as 1 here."""
    from .plugins import engines
    found = engines.get(engine)
    return found.default_concurrency if found else 1
ASSIGNMENT_KEYS = {'claim_settle_seconds', 'claim_lease_seconds', 'planner_host'}
PIN_KEYS = ('pin_runner', 'pin_host')


class ValidationError(ValueError):
    pass


def usable_id(value):
    """A name that goes into paths and commands: a task id, a worker name, a host name."""
    return isinstance(value, str) and len(value) <= 120 and bool(ID.fullmatch(value))


def safe_name(value):
    return isinstance(value, str) and bool(value) and value not in {'.', '..'} and not any(c in value for c in '/\\\x00\n\r:*?<>|\"')


def positive(value, zero=False):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and (value >= 0 if zero else value > 0)


def check_pin(task, runners, require):
    """Check the pin to a worker (pin_runner) and to a machine (pin_host). A pin to a released worker passes and is reported in the status."""
    pin_runner, pin_host = task.get('pin_runner', ''), task.get('pin_host', '')
    require(isinstance(pin_runner, str) and isinstance(pin_host, str), t('cli.job.pin_strings', task=str(task.get('id'))))
    require(not (pin_runner and pin_host), t('cli.job.pin_both', task=str(task.get('id'))))
    require(not pin_runner or pin_runner in {r['name'] for r in runners}, t('cli.job.pin_runner_unknown', worker=pin_runner))
    require(not pin_host or pin_host in {r['host'] for r in runners}, t('cli.job.pin_host_unknown', host=pin_host))


def check_labels(runners, require):
    """Display names (label) are unique among runners and differ from the names of the other workers."""
    labels = [r['label'] for r in runners if r.get('label')]
    require(len(labels) == len(set(labels)), t('cli.job.label_duplicate'))
    for r in runners:
        require(not r.get('label') or r['label'] not in {x['name'] for x in runners if x is not r}, t('cli.job.label_is_name', label=str(r.get('label'))))


def validate(job, definitions=None):
    def require(ok, text):
        if not ok:
            raise ValidationError(text)
    require(isinstance(job, dict), t('cli.job.not_mapping'))
    require(job.get('schema') == SCHEMA, t('cli.job.schema', schema=SCHEMA))
    for field in ('title', 'description'):
        require(isinstance(job.get(field, ''), str), t('cli.job.string_field', field=field))
    language = job.get('language')
    require(language is None or isinstance(language, str) and bool(config.LANGUAGE.fullmatch(language)), t('cli.job.language'))
    require(isinstance(job.get('name'), str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', job['name']), t('cli.job.name'))
    for key in ('tasks', 'prompt', 'order', 'parallel', 'assignment', 'setup', 'done', 'finish', 'limits', 'page', 'permissions', 'input', 'output'):
        require(isinstance(job.get(key, {}), dict), t('cli.job.mapping_field', field=key))
    tasks = job.get('tasks', {})
    require(sum(k in tasks for k in ('list', 'command', 'glob')) == 1, t('cli.job.tasks_source'))
    if 'list' in tasks:
        require(isinstance(tasks['list'], list), t('cli.job.tasks_list'))
    if 'command' in tasks:
        require(isinstance(tasks['command'], str) and bool(tasks['command'].strip()), t('cli.job.tasks_command'))
    if 'glob' in tasks:
        g = tasks['glob']
        require(isinstance(g, dict) and isinstance(g.get('pattern'), str) and isinstance(g.get('id', '{stem}'), str), t('cli.job.tasks_glob_strings'))
        require(not Path(g['pattern']).is_absolute() and '..' not in Path(g['pattern']).parts, t('cli.job.tasks_glob_relative'))
    source = job.get('input', {})
    require(set(source) <= {'dir'}, t('cli.job.input_keys'))
    require('dir' not in source or places.shared_form(source['dir']), t('cli.job.input_dir_form', forms=t('cli.job.place_forms')))
    output = job.get('output', {})
    require(set(output) <= {'dir', 'publish'}, t('cli.job.output_keys'))
    require(places.shared_form(output.get('dir')), t('cli.job.output_dir_form', forms=t('cli.job.place_forms')))
    require(output.get('publish', 'on_done') in PUBLISH, t('cli.job.output_publish'))
    try:
        pattern = re.compile(tasks.get('id_pattern', r'^[A-Za-z0-9][A-Za-z0-9_.-]*$'))
    except (re.error, TypeError) as e:
        raise ValidationError(t('cli.job.id_pattern', reason=str(e))) from e
    stages = job.get('stages', [])
    require(isinstance(stages, list) and all(isinstance(s, str) and s for s in stages) and len(stages) == len(set(stages)), t('cli.job.stages'))
    par = job.get('parallel', {})
    require(type(par.get('max_total', 1)) is int and par.get('max_total', 1) > 0, t('cli.job.parallel_max_total'))
    defaults = par.get('default', {})
    require(isinstance(defaults, dict) and all(usable_id(k) and type(v) is int and v > 0 for k, v in defaults.items()), t('msg.job.parallel_default'))
    runners = job.get('runners')
    require(isinstance(runners, list) and bool(runners), t('cli.job.runners'))
    seen = set()
    for r in runners:
        require(isinstance(r, dict), t('cli.job.runner_mapping'))
        require(usable_id(r.get('name')) and r['name'] not in seen, t('cli.job.runner_name', rule=t('cli.job.id_rule'), name=str(r.get('name'))))
        seen.add(r['name'])
        require(usable_id(r.get('host')), t('cli.job.runner_host', rule=t('cli.job.id_rule'), host=str(r.get('host'))))
        require(usable_id(r.get('engine')), t('msg.job.engine_name', engine=str(r.get('engine'))))
        concurrency = r.get('concurrency', defaults.get(r['engine'], default_concurrency(r['engine'])))
        require(type(concurrency) is int and concurrency > 0, t('cli.job.concurrency'))
        require(type(r.get('released', False)) is bool, t('cli.job.released'))
        require(positive(r.get('usage_margin', 3), True) and r.get('usage_margin', 3) <= 100, t('cli.job.usage_margin'))
        require('label' not in r or (isinstance(r['label'], str) and r['label'].strip() == r['label'] and bool(r['label'])), t('cli.job.runner_label'))
        aliases = r.get('account_aliases', [])
        require(isinstance(aliases, list) and all(isinstance(x, str) and x for x in aliases), t('cli.job.account_aliases'))
        for field in ('account', 'model', 'effort', 'engine_command'):
            require(field not in r or isinstance(r[field], str), t('cli.job.runner_field', field=field))
        cap = r.get('usage_cap', 'none')
        require((isinstance(cap, str) and (cap in {'none', 'weekly-spread'} or cap in {'90', '95'})) or (isinstance(cap, dict) and set(cap) <= {'five_hour', 'seven_day'} and bool(cap) and all(x == 'none' or (k == 'seven_day' and x == 'spread') or (positive(x, True) and x <= 100) for k, x in cap.items())), t('cli.job.usage_cap'))
        engine = engine_registry().get(r['engine'])
        if engine is not None and not r.get('released'):   # what the engine itself asks of a worker's settings
            reason = engine.check(r, job)
            require(not reason, f'{r["name"]}: {render(reason)}')
    check_labels(runners, require)
    assignment = job.get('assignment', {})
    unknown = sorted(set(assignment) - ASSIGNMENT_KEYS)
    require(not unknown, t('cli.job.assignment_unknown', unknown=', '.join(map(str, unknown)), known=', '.join(sorted(ASSIGNMENT_KEYS))))
    require('planner_host' not in assignment or usable_id(assignment['planner_host']), t('cli.job.planner_host', rule=t('cli.job.id_rule')))
    require(positive(assignment.get('claim_settle_seconds', 180), True), t('cli.job.claim_settle'))
    require(positive(assignment.get('claim_lease_seconds', 1800)) and assignment.get('claim_lease_seconds', 1800) > assignment.get('claim_settle_seconds', 180), t('cli.job.claim_lease'))
    local = job.get('local_dir', job['name'])
    require(isinstance(local, str) and bool(local) and not Path(local).is_absolute() and '..' not in Path(local).parts, t('cli.job.local_dir'))
    for field in ('timeout_minutes', 'retries', 'quick_fail_seconds', 'quick_fail_limit', 'quick_fail_wait_seconds'):
        if field in job.get('limits', {}):
            require(positive(job['limits'][field], field in {'retries', 'quick_fail_seconds', 'quick_fail_wait_seconds'}), t('cli.job.limit_invalid', field=field))
            if field in {'retries', 'quick_fail_limit'}:
                require(type(job['limits'][field]) is int, t('cli.job.limit_integer', field=field))
    for section in ('setup', 'finish', 'done'):
        require(isinstance(job.get(section, {}).get('command', ''), str), t('cli.job.section_command', section=section))
    guard = job.get('finish', {}).get('dry_run_env', 'AGENT_FLEET_NO_FINISH')
    require(isinstance(guard, str) and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', guard), t('cli.job.dry_run_env'))
    permissions = job.get('permissions', {})
    require(set(permissions) <= {'allow', 'write'}, t('cli.job.permission_keys'))
    for field in ('allow', 'write'):
        require(isinstance(permissions.get(field, []), list) and all(isinstance(x, str) and x for x in permissions.get(field, [])), t('cli.job.permission_list', field=field))
    for item in permissions.get('write', []):
        require(places.shared_form(item), t('cli.job.permission_write_form', forms=t('cli.job.place_forms'), item=str(item)))
    columns = job.get('page', {}).get('columns', [])
    require(isinstance(columns, list) and all((isinstance(x, str) and x) or (isinstance(x, dict) and isinstance(x.get('key'), str) and x['key'] and isinstance(x.get('label', ''), str)) for x in columns),
            t('cli.job.page_columns', example='{key: <variable>, label: <display name>}'))
    require(type(job.get('page', {}).get('files', True)) is bool, t('cli.job.page_files'))
    require(type(job.get('done', {}).get('reported', False)) is bool, t('cli.job.done_reported'))
    require(isinstance(job.get('done', {}).get('files', []), list) and all(isinstance(x, str) for x in job.get('done', {}).get('files', [])), t('cli.job.done_files'))
    require(isinstance(job.get('prompt', {}).get('template', ''), str), t('cli.job.prompt_template'))
    template = Path(job.get('prompt', {}).get('template', 'prompt.md'))
    require(not template.is_absolute() and '..' not in template.parts, t('cli.job.prompt_template_relative'))
    require(set(job.get('order', {})) <= {'sort'}, t('cli.job.order_keys'))
    values = job.get('order', {}).get('sort', [])
    require(isinstance(values, list) and all(isinstance(x, str) and re.fullmatch(r'(priority|weight|id) (asc|desc)', x) for x in values), t('cli.job.order_sort'))
    rows = definitions if definitions is not None else tasks.get('list', [])
    require(isinstance(rows, list), t('cli.job.rows'))
    ids = set()
    for d in rows:
        require(isinstance(d, dict), t('cli.job.task_mapping'))
        require(usable_id(d.get('id')) and pattern.fullmatch(d['id']) and d['id'] not in ids, t('cli.job.task_id', rule=t('cli.job.id_rule'), task=str(d.get('id'))))
        ids.add(d['id'])
        require(isinstance(d.get('vars', {}), dict) and all(isinstance(k, str) for k in d.get('vars', {})), t('cli.job.task_vars'))
        require(all(not isinstance(x, (list, dict)) for v in (d.get('vars') or {}).values() if isinstance(v, list) for x in v), t('cli.job.task_vars_list'))
        require(positive(d.get('weight', 1)), t('cli.job.weight'))
        require(positive(abs(d.get('priority', 0)), True) if isinstance(d.get('priority', 0), (int, float)) and not isinstance(d.get('priority', 0), bool) else False, t('cli.job.priority'))
        require(isinstance(d.get('after', []), list) and all(isinstance(x, str) for x in d.get('after', [])), t('cli.job.after_list'))
        require(isinstance(d.get('skip', ''), str), t('cli.job.skip'))
        require(isinstance(d.get('stage', ''), str), t('cli.job.task_stage'))
        require(not stages or d.get('stage', stages[0]) in stages, t('cli.job.task_stage_unknown'))
        check_pin(d, runners, require)
    graph = {d['id']: d.get('after', []) for d in rows}
    dependents = {key: [] for key in graph}
    remaining = {key: len(set(before)) for key, before in graph.items()}
    for key, before in graph.items():
        for parent in set(before):
            require(parent in ids, t('cli.job.after_unknown', task=parent))
            dependents[parent].append(key)
    ready = deque(key for key, count in remaining.items() if count == 0)
    checked = 0
    while ready:
        key = ready.popleft()
        checked += 1
        for child in dependents[key]:
            remaining[child] -= 1
            if remaining[child] == 0:
                ready.append(child)
    require(checked == len(graph), t('cli.job.after_cycle'))
    if stages:
        positions = {d['id']: stages.index(d.get('stage', stages[0])) for d in rows}
        for d in rows:
            require(all(positions[a] <= positions[d['id']] for a in d.get('after', [])), t('cli.job.after_later_stage'))
    hosts = {r['host'] for r in runners if not r.get('released')}
    if len(hosts) > 1 and any(d.get('after') for d in rows):
        # Another machine reads the results of the task before, so the results must be in a folder that the machines sync
        require(not local_place(output.get('dir', '')), t('cli.job.after_needs_synced_output'))
    return True


def local_place(text):
    """Is this a place that only this machine has? A place below the home folder is taken as not synced;
    a place below a root is taken as synced between the machines."""
    return places.kind(text) != 'root'


def engine_registry():
    from .plugins import engines
    return engines.all_engines()


def check_engines(job, host):
    """Can the workers of this machine run? An engine that this machine does not know, or cannot run, stops the job
    with its name. For the workers of other machines the same finding is a warning: only their machine can tell.
    Returns the warnings, each a message object."""
    from .i18n import msg
    known, warnings = engine_registry(), []
    for r in job.get('runners') or []:
        if r.get('released'):
            continue
        engine = known.get(r['engine'])
        mine = r['host'] == host
        if engine is None:
            if mine:
                raise ValidationError(t('msg.engine.unknown_worker', worker=r['name'], engine=r['engine'], known=', '.join(known)))
            warnings.append(msg('msg.engine.other_host_unknown', worker=r['name'], host=r['host'], engine=r['engine']))
        elif mine:
            ok, reason = engine.available(r)
            if not ok:
                raise ValidationError(t('msg.engine.unavailable_worker', worker=r['name'], engine=r['engine'], reason=render(reason)))
    return warnings


def read(def_dir):
    root = Path(def_dir).resolve()
    try:
        job = yaml.safe_load((root / 'job.yaml').read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as e:
        raise ValidationError(t('cli.job.unreadable', reason=str(e))) from e
    validate(job)
    return root, job


def load(def_dir):
    """Read the job folder and expand the tasks. The expansion happens once, on the machine that starts the run, and goes into the frozen definition."""
    root, job = read(def_dir)
    in_dir = places.resolve(job['input']['dir']) if job.get('input', {}).get('dir') else root
    source = job['tasks']
    if 'list' in source:
        rows = source['list']
    elif 'command' in source:
        env = dict(os.environ, AGENT_FLEET_IN_DIR=str(in_dir))
        result = subprocess.run(source['command'], shell=True, cwd=root, env=env, text=True, capture_output=True, check=True, timeout=120)
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    else:
        g = source['glob']
        rows = []
        for item in sorted(in_dir.glob(g['pattern'])):
            if not item.is_file():
                continue
            values = {'stem': item.stem, 'name': item.name, 'path': str(item.relative_to(in_dir))}
            rows.append({'id': g.get('id', '{stem}').format(**values), 'vars': values})
    validate(job, rows)
    definitions = []
    for row in rows:
        d = {'vars': {}, 'weight': 1, 'priority': 0, 'after': [], 'stage': job.get('stages', [''])[0] if job.get('stages') else '', 'skip': ''}
        d.update(row)
        definitions.append(d)
    try:
        shellvalues.check(job, definitions)
    except shellvalues.UnsafeValue as exc:
        raise ValidationError(str(exc)) from exc
    return job, definitions


def run_id_for(def_dir, job):
    """The run id: the job's name and a hash of where the job folder is (its written form, places.run_seed)."""
    root = Path(def_dir).resolve()
    return places.derived_run_id(job['name'], def_dir, root)


def freeze(def_dir, host, warnings=None):
    """Make the frozen definition that goes into the ledger. Other machines read only this, not the job folder."""
    root = Path(def_dir).resolve()
    job, definitions = load(root)
    found = check_engines(job, host)
    if warnings is not None:
        warnings += found
    # Template of the request: prompt.template (default: prompt.md in the job folder; empty when there is none)
    template_name = job.get('prompt', {}).get('template')
    template = ''
    try:
        template = (root / (template_name or 'prompt.md')).read_text(encoding='utf-8')
    except OSError as e:
        if template_name:
            raise ValidationError(t('cli.job.template_unreadable', name=template_name)) from e
    try:
        place = places.written(places.absolute(def_dir))
    except ValueError:
        place = ''
    return {'run_id': run_id_for(def_dir, job), 'name': job['name'], 'job': job, 'tasks': definitions, 'template': template,
            'source': (root / 'job.yaml').read_text(encoding='utf-8'), 'def_dir': place,
            'made_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'host': host}


def same_content(a, b):
    keys = ('job', 'tasks', 'template')
    return a is not None and b is not None and all(json.dumps(a.get(k), sort_keys=True, ensure_ascii=False) == json.dumps(b.get(k), sort_keys=True, ensure_ascii=False) for k in keys)
