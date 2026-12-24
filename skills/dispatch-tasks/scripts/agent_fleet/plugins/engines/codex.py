"""Codex (`codex exec`)."""
import json
import subprocess
import time
from pathlib import Path

from ... import usagelib
from ...i18n import msg
from . import EFFORT, MODEL, Engine
from .claude import PROBE_PROMPT, PROBE_SECONDS, reason


DAY_MINUTES = 1440


def usage(sessions=None, now=None):
    """Read rate_limits from the newest rollout files. A window that says its length (`window_minutes`) is the
    five_hour one when it lasts a day or less and the seven_day one (the long window) otherwise: some plans have a
    single window of a month. Without a length, `primary` is the five_hour window and `secondary` the seven_day one."""
    now = time.time() if now is None else now
    root = Path(sessions) if sessions is not None else Path.home() / '.codex/sessions'
    files = sorted(root.glob('*/*/*/rollout-*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=True)
    records = []
    for file in files[:30]:
        if file.stat().st_mtime < now - 7 * 86400:
            break
        for line in usagelib._lines(file):
            if '"rate_limits"' not in line:
                continue
            try:
                j = json.loads(line)
                limits = j.get('payload', {}).get('rate_limits') or j.get('rate_limits') or {}
                observed = usagelib._timestamp(j.get('timestamp'), file.stat().st_mtime)
                windows = {}
                for name, kind in (('primary', 'five_hour'), ('secondary', 'seven_day')):
                    w = limits.get(name)
                    if isinstance(w, dict) and w.get('used_percent') is not None:
                        minutes = w.get('window_minutes')
                        if isinstance(minutes, (int, float)) and not isinstance(minutes, bool):
                            kind = 'five_hour' if minutes <= DAY_MINUTES else 'seven_day'
                        windows.setdefault(kind, usagelib._window(w['used_percent'], w.get('resets_at'), None, observed))
                if not windows:
                    continue
                records.append((observed, windows, None))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return usagelib._combine(records, now)



class Codex(Engine):
    name = 'codex'
    label = 'Codex'
    icon = 'CodeXml'
    executable = 'codex'
    fields = (MODEL, EFFORT)
    isolation = msg('msg.engine.codex.isolation')
    default_concurrency = 1
    quick_failures = True

    def _tail(self, ctx):
        cmd = ['--skip-git-repo-check', '--json']
        if ctx.model:
            cmd += ['-m', ctx.model]
        if ctx.effort:
            cmd += ['-c', 'model_reasoning_effort=' + ctx.effort]
        return cmd + [ctx.prompt]

    def command(self, ctx):
        # The sandbox (workspace-write) lets the run write in its working directory and the added places only
        return (['codex', 'exec', '-C', ctx.workdir, '--sandbox', 'workspace-write']
                + [x for place in ctx.writable for x in ('--add-dir', place)] + self._tail(ctx))

    def resume(self, ctx, session):
        # `resume` takes neither -C nor --sandbox nor --add-dir, so the same is said with settings (-c)
        sandbox = ['-c', 'sandbox_mode="workspace-write"',
                   '-c', 'sandbox_workspace_write.writable_roots=' + json.dumps(ctx.writable, ensure_ascii=False)]
        return ['codex', 'exec', 'resume', session] + sandbox + self._tail(ctx)

    def usage(self, runner, local_paths=()):
        return usage()

    def probe(self, runner, run, now, folder):
        cmd = ['codex', 'exec', '--json', '--skip-git-repo-check', '--sandbox', 'read-only', '-C', str(folder), '-c', 'model_reasoning_effort=low', PROBE_PROMPT]
        done = run(cmd, capture_output=True, text=True, timeout=PROBE_SECONDS, stdin=subprocess.DEVNULL)
        message = ''
        for line in done.stdout.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get('type') == 'turn.failed':
                message = str((record.get('error') or {}).get('message') or '')
        found = usage(now=now + 1)
        if found and usagelib._epoch(found.get('at')) >= now - 5:
            return found, ''
        return found, reason(message or done.stderr, msg('msg.usage.none_returned'))
