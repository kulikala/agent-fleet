"""What every engine shares: the values and places of a run, the preamble of a re-run, and the calls into the engine
plugins (plugins/engines). Nothing here knows a particular engine."""
from pathlib import Path

from . import names, places, plugins
from .i18n import msg, render, t
from .plugins import engines as registry
from .templates import fill
from . import config as settings
from . import usagelib
from .usagelib import _epoch, _combine, caps, merge_readings, merge_windows, usage_stream  # noqa: F401  (used by the supervisor and the usage readers)


def of(runner):
    """The engine of a worker on this machine. ValueError when this machine does not know the engine."""
    engine = registry.get(runner.get('engine'))
    if engine is None:
        raise ValueError(t('msg.engine.unknown_here', engine=str(runner.get('engine'))))
    return engine


def values_for(q, task, local_dir=None):
    """The values that fill a prompt and a command: {in_dir} (the input folder), {out_dir} (where the task writes),
    {output_dir} (the root of the output), {local_dir} (the run's folder on this machine), {q} (the command a run calls
    to record its progress) and the task's vars."""
    return q.values(task)


def writable(q, values):
    """Where an agent may write: the folder the task writes to and this machine's work folder of the run.
    The job definition adds places with permissions.write (~/<relative> or <root>:<relative>)."""
    extra = [str(places.resolve(fill(item, values))) for item in (q.job.get('permissions') or {}).get('write', [])]
    return [values['out_dir'], values['local_dir']] + extra


def workdir(q, runner, task, local_dir=None):
    """The working directory of a run. An agent engine runs in a folder of this machine only (Queue.work_dir), and the
    folder the task writes to ({out_dir}) is one of its writable places: agent settings in a synced folder are then not
    read as the worker's own. An engine that sets runs_in_output (a shell command) runs in {out_dir}, as its relative
    paths expect."""
    path = Path(values_for(q, task)['out_dir']) if of(runner).runs_in_output else q.work_dir(task)
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def resume_note(q, task, values):
    """The preamble when the same task runs again: why the run before stopped and what counts as done. Without the reason,
    an engine may repeat the report of the earlier run and finish without writing the output files."""
    memo = quoted_memo(task.get('memo'))
    stopped = t('cli.prompt.resume.stopped_why', memo=memo) if memo else t('cli.prompt.resume.stopped')
    lines = [stopped + ' ' + t('cli.prompt.resume.how')]
    done = q.job.get('done') or {}
    files = [fill(name, values) for name in done.get('files', [])]
    if files:
        where = ', '.join(f'`{values["out_dir"]}/{name}`' for name in files)
        lines.append(t('cli.prompt.resume.files_checked', files=where) if done.get('command') else t('cli.prompt.resume.files', files=where))
    return '\n'.join(lines)


MEMO_LIMIT = 300


def quoted_memo(memo):
    """The memo of the run before, for the preamble of a re-run. The memo can hold text that another machine or an
    engine wrote, so it is cut to a fixed length, kept on one line and put in quotation marks that it cannot close;
    the preamble presents it as a record, not as an instruction."""
    text = ' '.join(render(memo or '').split())[:MEMO_LIMIT]
    return t('cli.prompt.quoted', memo=text.replace('"', "'")) if text else ''


def prompt_text(q, task, values):
    """The text a run carries out: the filled template, after the resume note on a later attempt. Context.prompt and
    the prompt file are both this text."""
    prompt = fill(q.template or '', values)
    if task.get('attempt', 1) > 1:
        prompt = resume_note(q, task, values) + '\n\n' + prompt
    return prompt


def context(q, runner, task, local_dir=None, prompt_path=None):
    """Everything an engine needs to build the command of this run (plugins.engines.Context)."""
    values = values_for(q, task, local_dir)
    prompt = prompt_text(q, task, values)
    materials = [values['in_dir']] if values.get('in_dir') else []
    if task.get('after') or q.job.get('stages'):
        materials.append(values['output_dir'])   # a task that follows others reads what they wrote
    return registry.Context(prompt=prompt, prompt_path=prompt_path, session=task.get('session') or '', workdir=workdir(q, runner, task, local_dir),
                            writable=writable(q, values), materials=materials, runner=dict(runner), permissions=dict(q.job.get('permissions') or {}),
                            values=values, command_template=runner.get('engine_command') or q.job.get('engine_command') or '', task=dict(task))


def command(q, runner, task, local_dir, prompt_path=None, resolve=False):
    """The argv of a run. With resolve, an engine that cannot run on this machine raises FileNotFoundError."""
    engine = of(runner)
    if resolve:
        ok, reason = engine.available(runner)
        if not ok:
            error = FileNotFoundError(render(reason))
            error.message = reason      # for the ledger: the reason in the reader's language
            raise error
    return engine.argv(context(q, runner, task, local_dir, prompt_path))


def environment(q, runner, task, local_dir, prompt_path=None):
    return dict(of(runner).env(context(q, runner, task, local_dir, prompt_path)))


def read_usage(runner, local_paths=()):
    """The usage reading of a worker from records on this machine, or None."""
    return of(runner).usage(runner, local_paths=local_paths)


def reads_usage(runner, q=None):
    """Does the worker's engine have a usage to read? An engine that only another machine knows is looked up in what
    that machine published; without that it counts as having one."""
    engine = registry.get(runner.get('engine'))
    if engine is not None:
        return bool(engine.reads_usage)
    for item in ((q.ledger.hosts().get(runner.get('host')) or {}).get('engines') or []) if q is not None else []:
        if isinstance(item, dict) and item.get('name') == runner.get('engine'):
            return bool(item.get('reads_usage', True))
    return True


# ---- the engines of every machine, shared through the ledger ----

_warned = set()


def local():
    """What this machine tells the others about its engines."""
    found = []
    for name, engine in registry.all_engines().items():
        try:
            found.append(engine.describe())
        except Exception as exc:   # a broken plugin must not stop the periodic step or the status
            why = f'{type(exc).__name__}: {exc}'[:200]
            if getattr(engine, 'source', '') and (name, why) not in _warned:
                _warned.add((name, why))
                plugins.warn(engine.source, why)
            found.append({'name': name, 'label': name, 'fields': [], 'isolation': '', 'available': False,
                          'reason': msg('msg.engine.plugin_error', error=why), 'default_concurrency': 1,
                          'reads_usage': False, 'measures_cost': False, 'icon': None})
    return found


def publish(q, only_first=False):
    """Append this machine's engines and version to the ledger when they changed (ledger.write_host). With only_first, only when
    this machine has no record yet."""
    current = dict(q.ledger.hosts().get(q.host) or {})
    if only_first and current.get('engines'):
        return False
    return q.ledger.write_host(current | {'engines': local(), 'version': names.VERSION})


def per_host(q):
    """{host: {engine name: description}}: this machine as it is now, the others as they published."""
    found = {}
    for host, data in q.ledger.hosts().items():
        items = data.get('engines') if isinstance(data, dict) else None
        found[host] = {item['name']: item for item in items or [] if isinstance(item, dict) and isinstance(item.get('name'), str)}
    found[q.host] = {item['name']: item for item in places.scrub_data(local())}
    return found


def union(q):
    """The `engines` list of a status: every engine some machine knows, with per-machine availability.
    The label, the fields and the isolation text come from this machine when it knows the engine."""
    hosts = per_host(q)
    order = [q.host] + sorted(h for h in hosts if h != q.host)
    names_ = list(dict.fromkeys(name for host in order for name in hosts[host]))
    out = []
    for name in names_:
        first = next(hosts[host][name] for host in order if name in hosts[host])
        out.append({'name': name, 'label': first.get('label') or name, 'reads_usage': bool(first.get('reads_usage', True)),
                    'measures_cost': bool(first.get('measures_cost', True)),
                    'icon': first['icon'] if isinstance(first.get('icon'), str) and first['icon'] else None, 'fields': first.get('fields') or [], 'isolation': first.get('isolation') or '',
                    'hosts': {host: {'available': bool(hosts[host][name].get('available')), 'reason': hosts[host][name].get('reason') or ''}
                              for host in sorted(hosts) if name in hosts[host]}})
    return out


def machine_cap(runner):
    """The usage cap the owner of this machine set for this worker (settings key usage_cap), 'none' when there is none.
    A setting that cannot be read as a cap stops the worker rather than letting it run without the ceiling."""
    setting = settings.get('usage_cap')
    if setting not in (None, '') and not usagelib.valid_setting(setting):
        raise ValueError(t('cli.config.usage_cap'))
    return usagelib.local_cap(setting, runner)


def effective_caps(runner, now=None, reset=0):
    """(five-hour cap, seven-day cap) of a worker on this machine: the stricter of what the run asks and what this
    machine allows. A request in the ledger changes only the first, so it cannot raise the result above the second."""
    return usagelib.stricter([runner.get('usage_cap', 'none'), machine_cap(runner)], now, reset)


def cap_active(runner):
    return any(policy not in (None, 'none') for policy in (runner.get('usage_cap', 'none'), machine_cap(runner)))


def default_concurrency(q, runner):
    """Runs at a time for a worker that does not say: the engine's own default. For an engine that only the worker's
    machine knows, what that machine published; 1 until it has."""
    engine = registry.get(runner.get('engine'))
    if engine is not None:
        return engine.default_concurrency
    for item in (q.ledger.hosts().get(runner.get('host')) or {}).get('engines') or []:
        if isinstance(item, dict) and item.get('name') == runner.get('engine') and type(item.get('default_concurrency')) is int and item['default_concurrency'] > 0:
            return item['default_concurrency']
    return 1


def cannot_run(runner):
    """Why a worker's engine cannot run on this machine, as a text, or ''."""
    engine = registry.get(runner.get('engine'))
    if engine is None:
        return t('msg.engine.unknown_here', engine=str(runner.get('engine')))
    ok, reason = engine.available(runner)
    return '' if ok else render(reason)
