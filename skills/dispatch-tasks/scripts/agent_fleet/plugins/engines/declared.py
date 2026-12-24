"""Engines declared in a YAML file, for a simple command-line agent: <plugin folder>/engines/<name>.yaml

    name: myagent                  # what a worker writes in `engine:`
    label: My Agent                # shown on the page (default: the name)
    icon: Bot                      # optional: the name of a lucide icon for the page
    executable: myagent            # looked up on PATH to tell whether the engine can run on this machine
    command: myagent run --cwd {workdir} {session_args} {sandbox_args} --model {model} {prompt}
    session_flag: --session        # optional: how a run continues the session of the run before
    sandbox_args: --allow-write {writable}   # optional: the words that limit where the run may write
    fields:                        # optional: extra fields of the add-worker form
      - {key: model, label: Model, type: text, required: false}
    default_concurrency: 1         # optional

`command` is split into words the way a shell would, and `{...}` in each word is filled; no shell runs it. Besides
the values of `engine_command` (task_id, in_dir, out_dir, output_dir, local_dir, q and the task's vars) it can use:

    {prompt}        the text to carry out            {prompt_file}   a file that holds it
    {workdir}       the working directory            {model} {effort} {account}   the worker's settings
    {session}       the session id of the run before, or empty
    {session_args}  the words `<session_flag> <session id>` when a run continues, nothing for a fresh run
    {sandbox_args}  the filled words of `sandbox_args`, nothing when it is not given
    {writable}      the folders the run may write to (each its own word)
    {materials}     the folders the run reads (each its own word)

What a declared engine does not say is decided like this:
  - the result is the last line the run printed; no cost is recorded;
  - a session id is taken from a JSON line with `session_id`, `thread_id` or `sessionID`, or a line `Session ID: <id>`;
  - exit code 0 means done, any other code means failed (no waiting for logins or usage limits);
  - usage is not read;
  - the tool itself restricts nothing: the run starts in the working directory, and only `sandbox_args` (options of
    the agent's own command) can keep it from writing elsewhere.
"""
import json
import re
import shlex

import yaml

from ... import names
from ...i18n import t
from . import DONE, FAILED, Engine

WORD = re.compile(r'\{([A-Za-z_][A-Za-z_0-9]*)\}')
FIELD_TYPES = ('text', 'number', 'select')


def _words(template, values):
    """Split a template into words and fill each. A word that is exactly `{name}` of a list value becomes one word per
    item (none for an empty list); an empty text in such a word leaves no word. When such a word leaves nothing, the
    option before it goes too (`--model {model}` without a model gives no word at all), and so does a word of the form
    `--model={model}`: an option never takes the next word as its value."""
    found, flag = [], False       # flag: the last word added is an option written in the template, waiting for its value
    for word in shlex.split(template):
        whole = WORD.fullmatch(word)
        if whole and whole[1] in values:
            value = values[whole[1]]
            items = [str(item) for item in value] if isinstance(value, list) else [str(value)] if value not in ('', None) else []
            if not items and flag and not whole[1].endswith('_args'):   # *_args are whole words, never an option's value
                found.pop()
            found += items
            flag = False
            continue
        inline = re.fullmatch(r'(-[^\s={}]*=)\{([A-Za-z_][A-Za-z_0-9]*)\}', word)
        if inline and inline[2] in values and values[inline[2]] in ('', None, []):
            flag = False
            continue
        found.append(WORD.sub(lambda m: ' '.join(map(str, values[m[1]])) if isinstance(values.get(m[1]), list)
                              else str(values[m[1]]) if m[1] in values and values[m[1]] is not None else m[0] if m[1] not in values else '', word))
        flag = word.startswith('-') and not WORD.search(word) and '=' not in word
    return found


class Declared(Engine):
    reads_usage = False

    def __init__(self, data, source):
        self.name = data['name']
        self.label = data.get('label') or data['name']
        self.icon = data.get('icon') or None
        self.executable = data.get('executable') or ''
        self.template = data['command']
        self.session_flag = data.get('session_flag') or ''
        self.sandbox_args = data.get('sandbox_args') or ''
        self.fields = tuple(data.get('fields') or ())
        self.isolation = data.get('isolation') or ''
        self.default_concurrency = data.get('default_concurrency') or 1
        self.source = str(source)

    def _values(self, ctx, session):
        values = dict(ctx.values)
        values.update(prompt=ctx.prompt, prompt_file=str(ctx.prompt_path or ''), workdir=ctx.workdir, session=session or '',
                      model=ctx.model, effort=ctx.effort, account=ctx.runner.get('account') or '',
                      writable=list(ctx.writable), materials=list(ctx.materials))
        values.update({key: ctx.runner[key] for key in (f.get('key') for f in self.fields) if key and ctx.runner.get(key) is not None})
        values['session_args'] = shlex.split(self.session_flag) + [session] if session and self.session_flag else []
        values['sandbox_args'] = _words(self.sandbox_args, values) if self.sandbox_args else []
        return values

    def command(self, ctx):
        return _words(self.template, self._values(ctx, ''))

    def resume(self, ctx, session):
        return _words(self.template, self._values(ctx, session if self.session_flag else ''))

    def parse(self, line, state):
        if line.startswith('{'):
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if isinstance(record, dict):
                session = record.get('session_id') or record.get('thread_id') or record.get('sessionID')
                if isinstance(session, str) and session:
                    state['session'] = session
        else:
            found = re.fullmatch(r'Session ID: ([\w-]+)', line)
            if found:
                state['session'] = found[1]
        state['result'] = line[:500]

    def classify(self, rc, output, elapsed, quick_seconds=180):
        return DONE if rc == 0 else FAILED


def load(path):
    """The engine a YAML file declares. ValueError names what is wrong with the file."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        raise ValueError(t('cli.plugins.yaml.not_yaml', why=str(exc)[:200])) from None
    if not isinstance(data, dict):
        raise ValueError(t('cli.plugins.yaml.not_mapping'))
    if not isinstance(data.get('name'), str) or not re.fullmatch(names.ID_PATTERN, data['name']):
        raise ValueError(t('cli.plugins.yaml.name'))
    if not isinstance(data.get('command'), str) or not data['command'].strip():
        raise ValueError(t('cli.plugins.yaml.command'))
    try:
        shlex.split(data['command'])
        shlex.split(data.get('sandbox_args') or '')
        shlex.split(data.get('session_flag') or '')
    except ValueError as exc:
        raise ValueError(t('cli.plugins.yaml.words', why=str(exc))) from None
    for key in ('label', 'icon', 'executable', 'session_flag', 'sandbox_args', 'isolation'):
        if data.get(key) is not None and not isinstance(data[key], str):
            raise ValueError(t('cli.plugins.yaml.text', name=key))
    fields = data.get('fields') or []
    if not isinstance(fields, list) or not all(
            isinstance(f, dict) and isinstance(f.get('key'), str) and re.fullmatch(r'[a-z][a-z0-9_]*', f['key'])
            and f.get('type', 'text') in FIELD_TYPES and (f.get('type') != 'select' or isinstance(f.get('options'), list)) for f in fields):
        raise ValueError(t('cli.plugins.yaml.fields'))
    data['fields'] = [{'key': f['key'], 'label': f.get('label') or f['key'], 'type': f.get('type', 'text'), 'required': bool(f.get('required'))}
                      | ({'options': [str(o) for o in f['options']]} if f.get('type') == 'select' else {}) for f in fields]
    if data.get('default_concurrency') is not None and not (type(data['default_concurrency']) is int and data['default_concurrency'] > 0):
        raise ValueError(t('cli.plugins.yaml.concurrency'))
    return Declared(data, path)
