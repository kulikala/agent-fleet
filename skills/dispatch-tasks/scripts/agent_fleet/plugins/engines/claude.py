"""Claude Code (`claude -p`), with the login of the person who runs the worker."""
import json
import subprocess

from ... import shellvalues, usagelib
from ...i18n import msg
from ...templates import fill
from . import AUTH, EFFORT, LIMIT, MODEL, Engine

PROBE_PROMPT = 'Answer with the single word ok'
PROBE_SECONDS = 60


def reason(text, fallback):
    """The last line of what a command printed, as the reason a reading failed; `fallback` (a message object) when it
    printed nothing."""
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    return lines[-1][:200] if lines else fallback


class Claude(Engine):
    name = 'claude'
    label = 'Claude Code'
    icon = 'Sparkles'
    executable = 'claude'
    fields = (MODEL, EFFORT)
    measures_cost = True
    isolation = msg('msg.engine.claude.isolation')
    default_concurrency = 2
    default_account = 'login'

    def check(self, runner, job):
        if (runner.get('account') or 'login') != 'login':
            return msg('msg.engine.claude.account')
        return ''

    def rules(self, ctx):
        """The tools the run may use without asking: read anywhere, write only in the writable places, and in the
        shell only the command that records progress. The job adds rules with permissions.allow."""
        rules = ['Read', 'Glob', 'Grep']
        for place in ctx.writable:
            for tool in ('Edit', 'Write'):
                rules.append(f'{tool}(/{place}/**)')   # a rule that starts with "//" is an absolute path
        rules.append(f'Bash({ctx.values["q"]} *)')
        given = ctx.permissions or {}
        for text in [*given.get('allow', []), *given.get('write', [])]:
            shellvalues.guard(text, ctx.values)    # a name with `*` or `)` would widen the rule
        rules += [fill(x, ctx.values) for x in given.get('allow', [])]
        return rules

    def _command(self, ctx, session):
        cmd = ['claude', '-p', ctx.prompt, '--output-format', 'stream-json', '--verbose']
        if session:
            cmd += ['--resume', session]
        if ctx.model:
            cmd += ['--model', ctx.model]
        if ctx.effort:
            cmd += ['--effort', ctx.effort]
        # What the rules do not allow is refused without asking (dontAsk).
        # --add-dir and --allowedTools take several values, so they come last
        return cmd + ['--permission-mode', 'dontAsk', '--add-dir', *ctx.writable, '--allowedTools', *self.rules(ctx)]

    def command(self, ctx):
        return self._command(ctx, '')

    def resume(self, ctx, session):
        return self._command(ctx, session)

    def classify(self, rc, output, elapsed, quick_seconds=180):
        """The result record of the run names the error; the text of the whole output is only read without one (the
        output holds ids and the agent's own words, where a number such as 401 means nothing)."""
        if rc:
            for line in reversed(output.splitlines()):
                if not line.startswith('{') or '"result"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get('type') == 'result':
                    status, error = record.get('api_error_status'), str(record.get('api_error') or record.get('api_error_type') or '')
                    if status == 429 or 'limit' in error:
                        return LIMIT
                    if status == 401 or 'authentication' in error:
                        return AUTH
                    return super().classify(rc, str(record.get('result') or ''), elapsed, quick_seconds)
        return super().classify(rc, output, elapsed, quick_seconds)

    def usage(self, runner, local_paths=()):
        return usagelib.usage_stream(local_paths) if local_paths else None

    def probe(self, runner, run, now, folder):
        cmd = ['claude', '-p', PROBE_PROMPT, '--output-format', 'stream-json', '--verbose', '--model', 'haiku']
        done = run(cmd, cwd=folder, capture_output=True, text=True, timeout=PROBE_SECONDS, stdin=subprocess.DEVNULL)
        found, message = [], ''
        for line in done.stdout.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get('type') == 'rate_limit_event':
                windows, extra = usagelib._unified(record.get('rate_limit_info'), now)
                found.append((now, windows, extra))
            elif record.get('type') == 'result' and record.get('is_error'):
                message = str(record.get('result') or '')
        usage = usagelib._combine(found, now)
        return usage, ('' if usage else reason(message or done.stderr, msg('msg.usage.none_returned')))
