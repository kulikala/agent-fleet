"""sidecar-agent: runs Claude Code with one of several account tokens. The worker's `account` names the token."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from ... import config, usagelib
from ...i18n import msg, t
from . import AUTH, EFFORT, INTERRUPTED, LIMIT, MODEL, Engine, records, text_field
from .claude import PROBE_PROMPT, PROBE_SECONDS, reason


def home():
    """The folder where sidecar-agent keeps its records."""
    return Path(os.environ.get('SIDECAR_AGENT_HOME') or Path.home() / '.sidecar-agent').expanduser()


def recorded(session):
    """Can sidecar-agent continue this session? It finds a session only in its usage records, which it writes when a run
    ends: a run that was killed, or cut off by a restart of the machine, is not there."""
    for line in usagelib._lines(home() / 'usage.jsonl'):
        if session in line:
            try:
                if json.loads(line).get('session_id') == session:
                    return True
            except (ValueError, AttributeError):
                continue
    return False


def _ledger(path, names, now):
    """Read usage.jsonl of sidecar-agent (the runs and windows per token). A window that only an older run returned is
    found here as well."""
    records = []
    for line in usagelib._lines(Path(path)):
        try:
            r = json.loads(line)
            if r.get('token') not in names:
                continue
            limits = r.get('limits') or {}
            observed = usagelib._epoch(limits.get('observed_at'))
            windows = {kind: usagelib._window(w.get('used_percent'), w.get('resets_at'), w.get('status'), observed)
                       for kind, w in (limits.get('windows') or {}).items() if isinstance(w, dict) and isinstance(w.get('used_percent'), (int, float))}
            extra = limits.get('using_extra_usage')
            records.append((observed, windows, extra if isinstance(extra, bool) else None))
        except (ValueError, TypeError, AttributeError):
            continue
    return records


def usage(account, runs=None, aliases=(), now=None, ledger=None):
    """The newest value of every window of one account, from the rate_limit_event records of its runs and usage.jsonl."""
    now = time.time() if now is None else now
    roots = [home() / 'runs'] if runs is None else [Path(x) for x in runs]
    if ledger is None and runs is None:
        ledger = home() / 'usage.jsonl'
    names = {account, *aliases}
    records = _ledger(ledger, names, now) if ledger else []
    for root in roots:
        for directory in root.glob('*'):
            if not directory.is_dir():
                continue
            token = None
            try:
                token = json.loads((directory / 'summary.json').read_text()).get('token')
            except (ValueError, OSError):
                match = re.search(r'Running with token (\S+?)\.', '\n'.join(usagelib._lines(directory.parent / (directory.name + '.stderr'))))
                if match:
                    token = match[1]
            if token not in names:
                continue
            for file in directory.glob('attempt-*.jsonl'):
                if file.stat().st_mtime < now - 5 * 3600:
                    continue
                for line in usagelib._lines(file):
                    try:
                        j = json.loads(line)
                        observed = usagelib._timestamp(j.get('written_at'), file.stat().st_mtime)
                        windows, extra = usagelib._unified(j['rate_limit_info'], observed)
                        records.append((observed, windows, extra))
                    except (ValueError, KeyError, TypeError):
                        continue
    return usagelib._combine(records, now)



class Sidecar(Engine):
    name = 'sidecar'
    label = 'sidecar-agent'
    icon = 'KeyRound'
    executable = 'sidecar-agent'
    fields = (text_field('account', msg('msg.engine.field.account'), required=True), MODEL, EFFORT)
    measures_cost = True
    isolation = msg('msg.engine.sidecar.isolation')
    default_concurrency = 2

    def find(self):
        """The setting engines.sidecar.executable, then PATH."""
        setting = config.engine_setting('sidecar', 'executable')
        if isinstance(setting, str) and setting:
            path = config.expand(setting)
            return str(path) if path.is_file() else None
        return super().find()

    def available(self, runner=None):
        if self.find():
            return True, ''
        return False, msg('msg.engine.sidecar.not_found')

    def check(self, runner, job):
        if (runner.get('account') or 'login') == 'login':
            return msg('msg.engine.sidecar.account')
        return ''

    def prefix(self):
        executable = self.find()
        if not executable:
            raise FileNotFoundError(t('msg.engine.sidecar.not_found'))
        return [sys.executable, executable] if Path(executable).suffix == '.py' else [executable]

    def _command(self, ctx, session):
        # sidecar-agent takes no list of allowed tools: edits are accepted and everything else that would ask is
        # refused. Edits inside the added folders pass, the folders of materials included.
        cmd = self.prefix() + ['run', '--json', '--account', ctx.runner.get('account'), '--cwd', ctx.workdir, '--permission-mode', 'acceptEdits']
        for place in list(ctx.writable) + list(ctx.materials):
            cmd += ['--add-dir', place]
        if session:
            cmd += ['--resume', session]
        cmd += ['--model', ctx.model or 'sonnet']
        if ctx.effort:
            cmd += ['--effort', ctx.effort]
        return cmd + ['-f', str(ctx.prompt_path)]

    def command(self, ctx):
        return self._command(ctx, '')

    def resume(self, ctx, session):
        # The prompt of a re-run holds the whole request, so a run whose session is lost starts over instead of failing
        return self._command(ctx, session if recorded(session) else '')

    def stop(self, session):
        # Ending the processes would end sidecar-agent before it records the run, and the session could not be continued
        try:
            return subprocess.run([*self.prefix(), 'stop', session], capture_output=True, stdin=subprocess.DEVNULL, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def failure(self, stdout, stderr):
        """The result of the run; without one, the error output of Claude Code, which is kept in the run's folder."""
        for piece in reversed(list(records(stdout))):
            try:
                final = json.loads(piece)
            except ValueError:
                continue
            if isinstance(final, dict) and final.get('run_dir'):
                if isinstance(final.get('result'), str) and final['result'].strip():
                    return final['result']
                lines = usagelib._lines(Path(final['run_dir']) / f'attempt-{final.get("attempt")}.stderr.log')
                return next((line for line in reversed(list(lines)) if line.strip()), '')
        return super().failure(stdout, stderr)

    def classify(self, rc, output, elapsed, quick_seconds=180):
        if rc == 5:
            return INTERRUPTED
        if rc == 4:
            return AUTH
        if rc == 3:
            return LIMIT
        return super().classify(rc, output, elapsed, quick_seconds)

    def usage(self, runner, local_paths=()):
        shared = usage(runner.get('account'), aliases=runner.get('account_aliases', []))
        return usagelib.merge_readings(shared, usagelib.usage_stream(local_paths))

    def probe(self, runner, run, now, folder):
        cmd = self.prefix() + ['run', '--json', '--account', runner.get('account'), '--cwd', str(folder), '--model', 'haiku', '--title', 'usage-probe']
        done = run(cmd, input=PROBE_PROMPT, capture_output=True, text=True, timeout=PROBE_SECONDS)
        try:
            data = json.loads(done.stdout)
        except ValueError:
            return None, reason(done.stderr or done.stdout, msg('msg.usage.unreadable'))
        limits = data.get('limits') if isinstance(data, dict) else None
        observed = usagelib._timestamp((limits or {}).get('observed_at'), now)
        windows = {kind: usagelib._window(w['used_percent'], w.get('resets_at'), w.get('status'), observed)
                   for kind, w in ((limits or {}).get('windows') or {}).items() if isinstance(w, dict) and isinstance(w.get('used_percent'), (int, float))}
        extra = (limits or {}).get('using_extra_usage')
        found = usagelib._combine([(observed, windows, extra if isinstance(extra, bool) else None)], now)
        if found:
            return found, ''
        return None, reason(str(data.get('result') or '') if isinstance(data, dict) else '', msg('msg.usage.none_returned'))
