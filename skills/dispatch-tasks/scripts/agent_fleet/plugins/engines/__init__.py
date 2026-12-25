"""Engines: the programs that carry out a task (an agent's command line, or a shell command).

An engine is an object of a class derived from `Engine`. The built-in ones are in this package (claude, codex, sidecar,
opencode, shell). Others come from the plugin folders: a `*.py` file that defines `ENGINES = [MyEngine(), ...]`, or an
`engines/*.yaml` declaration (declared.py). A worker names its engine in `engine:`; the names known on a machine and
whether each can run there are published per machine in the ledger (see `describe`).
"""
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ...i18n import msg
from ... import places, usagelib

DONE, AUTH, LIMIT, INTERRUPTED, FATAL, QUICK, FAILED = 'done', 'auth', 'limit', 'interrupted', 'fatal', 'quick', 'failed'
AUTH_TEXT = re.compile(r'(?<![\w.-])401(?![\w.-])|Unauthorized|not logged in|refresh token', re.I)   # 401 as a number of its own, not inside an id
LIMIT_TEXT = re.compile(r'usage limit|rate.limit(?!_event|_info)|(?<![\w.-])429(?![\w.-])|Too Many Requests|spend cap', re.I)


def which(name):
    """The path of a command on PATH, or None. Engines look for their programs only through this function."""
    return shutil.which(name)


@dataclass
class Context:
    """What an engine needs to build the command of one run.

    prompt        the text to carry out (for a re-run, with a preamble about the run before)
    prompt_path   a file that holds the same text, or None before the run's folder exists
    session       the session id of the run before, or '' for a fresh run
    workdir       the working directory: a folder of this machine only, below `work_dir` (never a synced folder)
    writable      the folders the run may write to: the folder the task writes to, the run's folder on this machine,
                  and what the job adds with permissions.write
    materials     folders the run reads: the input folder, and the output folder when the task follows other tasks
    runner        the worker's settings (name, host, engine, model, effort, account, and the engine's own fields)
    permissions   the job's `permissions` mapping (allow: extra rules for engines that take them; write: see writable)
    values        the values that fill `{...}` in the job's templates (task_id, in_dir, out_dir, output_dir, local_dir,
                  q, the task's vars); `q` is the command a run calls to record its progress
    command_template  for engines that run a template: the job's or the worker's `engine_command`
    task          the task's row (id, attempt, vars, ...)
    """
    prompt: str = ''
    prompt_path: Path | None = None
    session: str = ''
    workdir: str = ''
    writable: list = field(default_factory=list)
    materials: list = field(default_factory=list)
    runner: dict = field(default_factory=dict)
    permissions: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    command_template: str = ''
    task: dict = field(default_factory=dict)

    @property
    def model(self):
        """The worker's `model`, or ''."""
        return self.runner.get('model') or ''

    @property
    def effort(self):
        """The worker's `effort`, or ''."""
        return self.runner.get('effort') or ''


def text_field(key, label, required=False):
    return {'key': key, 'label': label, 'type': 'text', 'required': required}


MODEL = text_field('model', msg('msg.engine.field.model'))
EFFORT = text_field('effort', msg('msg.engine.field.effort'))


SECRET = re.compile(r"""(?ix)
    (?P<keep>\b(?:bearer|basic)\s+ | \b[\w-]*(?:api[_-]?key|token|password|passwd|secret)["']?\s*[=:]\s*["']? | ://)
        (?P<value>(?<=://)[^\s/@]+(?=@) | (?<!://)[^\s"',;]+)
    | \b(?:sk|pk|gh[a-z]|github_pat|glpat|xox[a-z]|akia|eyj)[-_a-z0-9]{8,}[-_.a-z0-9]*
    | \b(?=[a-z_]*\d)(?=[\d_]*[a-z])\w{32,}""")
FOLDERS = re.compile(r"""(?<![\w:/.~>])(?:[A-Za-z]:\\|/)(?:[^\s/\\:"'`]+[/\\])+(?=[^\s/\\:"'`])""")
REASON_LIMIT = 200


def shareable(text):
    """One short line of an engine's message for the ledger, which other people read: without control codes, secrets and
    the folders of this machine."""
    text = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', text)
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())[:5000]
    text = SECRET.sub(lambda found: (found['keep'] or '') + '***', places.scrub(text))
    text = FOLDERS.sub('.../', text)
    return text if len(text) <= REASON_LIMIT else text[:REASON_LIMIT - 1] + '…'


def records(output):
    """The pieces of a run's output, in order: each JSON object as its text (also one spread over several lines), and
    every other non-empty line."""
    decoder = json.JSONDecoder()
    done = offset = 0
    for line in output.splitlines(keepends=True):
        begin = offset + len(line) - len(line.lstrip())
        offset += len(line)
        if begin < done or not line.strip():
            continue
        if line.lstrip().startswith('{'):
            try:
                _, end = decoder.raw_decode(output, begin)
                done = end
                yield output[begin:end]
                continue
            except ValueError:
                pass
        yield line.strip()


class Engine:
    """Base class of engines. A subclass sets `name`, implements `command` and overrides what differs; the defaults suit a
    command that prints JSON lines.

    Attributes:
        name                 what a worker writes in `engine:`; letters, digits, ".", "_" and "-"
        label                shown on the page: a string or a message object
        icon                 the name of a lucide icon for the page (https://lucide.dev), or None
        executable           the command looked up on PATH for `available`
        fields               the extra fields of the add-worker form:
                             [{key, label, type: text|number|select, options?, required}]
        isolation            what the engine can and cannot restrict, as a string or a message object
        default_concurrency  runs at a time for a worker that does not say
        default_account      the account shown for a worker that names none ('login' for an engine that uses the
                             machine's login)
        reads_usage          False for engines that have no usage to read (no account behind them)
        measures_cost        True when `parse` finds the cost of a run
        runs_in_output       True: the working directory is the folder the task writes to (a shell command's relative
                             paths)
        quick_failures       True: a failure soon after the start is waited out and tried again (classify returns QUICK)
        source               where the engine was defined: 'built-in' or a file path (set when it is loaded)
    """
    name = ''
    label = ''
    icon = None
    executable = ''
    fields = ()
    isolation = ''
    default_concurrency = 1
    default_account = ''
    reads_usage = True
    measures_cost = False
    runs_in_output = False
    quick_failures = False
    source = 'built-in'

    # ---- can it run here ----

    def find(self):
        """The path of `executable` on PATH, or None (also when `executable` is empty)."""
        return which(self.executable) if self.executable else None

    def available(self, runner=None):
        """(ok, reason). reason is a string or a message object and is empty when ok."""
        if not self.executable or self.find():
            return True, ''
        return False, msg('msg.engine.not_found', command=self.executable)

    def check(self, runner, job):
        """A reason why this worker cannot be defined with this engine (a string or a message object), or ''."""
        return ''

    # ---- the command ----

    def command(self, ctx):
        """The argv of a fresh run."""
        raise NotImplementedError

    def resume(self, ctx, session):
        """The argv of a run that continues the session of the run before. By default a fresh run."""
        return self.command(ctx)

    def argv(self, ctx):
        """The argv of a run: `resume` when ctx.session is set, else `command`."""
        return self.resume(ctx, ctx.session) if ctx.session else self.command(ctx)

    def env(self, ctx):
        """Environment variables to add for the run."""
        return {}

    # ---- the output ----

    def parse(self, line, state):
        """Take what one piece of the output tells into state: 'session', 'cost_usd', 'tokens', 'result'.
        line is one JSON object as text, or one other line (see `records`)."""
        if line.startswith('{'):
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if isinstance(record, dict):
                session = record.get('session_id') or record.get('thread_id')
                if session:
                    state['session'] = session
                for key in ('cost_usd', 'total_cost_usd'):
                    if isinstance(record.get(key), (float, int)) and not isinstance(record.get(key), bool):
                        state['cost_usd'] = record[key]
                if record.get('usage') is not None:
                    state['tokens'] = record['usage']
                return
        found = re.search(r'Session ID: ([\w-]+)', line)
        if found:
            state['session'] = found[1]

    def collect(self, output):
        """Everything `parse` finds in a run's whole output."""
        state = {}
        for piece in records(output):
            self.parse(piece, state)
        return state

    def classify(self, rc, output, elapsed, quick_seconds=180):
        """How a run ended: DONE, AUTH (the login must be renewed), LIMIT (wait for the usage limit), INTERRUPTED
        (stopped from outside; continue later), FATAL (do not try again), QUICK (failed soon after the start), FAILED."""
        if rc == 0:
            return DONE
        if AUTH_TEXT.search(output):
            return AUTH
        if LIMIT_TEXT.search(output):
            return LIMIT
        if rc == 2:
            return FATAL
        if self.quick_failures and elapsed < quick_seconds:
            return QUICK
        return FAILED

    def failure(self, stdout, stderr):
        """Why a run failed, in the engine's own words, or ''. By default the last error record of the output, else the
        last line of the error output. The caller shortens it and removes secrets (shareable)."""
        for piece in reversed(list(records(stdout))):
            try:
                record = json.loads(piece)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            error = record.get('error')
            if not (record.get('is_error') is True or error or re.search(r'error|fail', str(record.get('type') or ''))):
                continue
            data = error.get('data') if isinstance(error, dict) else None
            found = [record.get('result'), record.get('message'), error if isinstance(error, str) else None]
            found += [part.get('message') for part in (error, data) if isinstance(part, dict)]
            found += [*record['errors']] if isinstance(record.get('errors'), list) else []
            text = next((item for item in [*found, record.get('subtype')] if isinstance(item, str) and item.strip()), '')
            status = str(record.get('api_error_status') or '')
            if text or status:
                return text if status in text else f'{status} {text}'.strip()
        lines = [line for line in stderr.splitlines() if line.strip()]
        return lines[-1] if lines else ''

    # ---- stopping ----

    def stop(self, session):
        """Ask a running run to end in the engine's own way, so that its session can be continued. True when it was
        asked; it then has a few seconds to end before its processes are stopped. By default they are stopped at once."""
        return False

    # ---- usage ----

    def usage(self, runner, local_paths=()):
        """The usage reading from records on this machine (see usagelib), or None."""
        return None

    def probe(self, runner, run, now, folder):
        """Read the usage of an idle worker with one short call. `run` is subprocess.run (or a stand-in), `folder` a
        folder of this machine to run in. Returns (reading or None, reason it could not be read)."""
        return None, ''

    def cap_key(self, runner):
        """The key of the account whose runs are counted together on this machine, or None when runs are not counted."""
        return f'{self.name}:{runner.get("account") or "login"}'

    # ---- what other machines and the page learn ----

    def describe(self):
        """What the ledger publishes about the engine: {name, label, fields, isolation, available, reason,
        default_concurrency, reads_usage, measures_cost, icon}."""
        ok, reason = self.available(None)
        return {'name': self.name, 'label': self.label or self.name, 'fields': [dict(item) for item in self.fields],
                'isolation': self.isolation, 'available': bool(ok), 'reason': '' if ok else reason,
                'default_concurrency': self.default_concurrency, 'reads_usage': bool(self.reads_usage), 'measures_cost': bool(self.measures_cost),
                'icon': self.icon if isinstance(self.icon, str) and self.icon else None}


from . import registry as _registry  # noqa: E402  (the registry imports the built-in engines, which import Engine)

all_engines = _registry.all_engines
get = _registry.get
known = _registry.known
sources = _registry.sources
