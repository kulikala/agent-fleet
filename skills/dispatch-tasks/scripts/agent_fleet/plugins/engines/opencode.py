"""OpenCode (`opencode run`), non-interactive, with JSON events."""
import json
import os

from ...i18n import msg
from . import EFFORT, MODEL, Engine

SETTINGS = 'OPENCODE_CONFIG_CONTENT'   # opencode reads settings as JSON from this variable, on top of its files


class OpenCode(Engine):
    name = 'opencode'
    label = 'OpenCode'
    icon = 'CodeXml'
    executable = 'opencode'
    fields = (MODEL, EFFORT)
    # `opencode run` has no option that limits where a run may write. The run starts in a folder of this machine; the
    # folders the task writes to are allowed through opencode's settings (env), and what else it may touch is decided
    # by the permission settings of opencode on that machine.
    measures_cost = True
    isolation = msg('msg.engine.opencode.isolation')
    default_concurrency = 1
    reads_usage = False

    def _command(self, ctx, session):
        cmd = ['opencode', 'run', '--format', 'json', '--dir', ctx.workdir]
        if session:
            cmd += ['--session', session]
        if ctx.model:
            cmd += ['--model', ctx.model]        # provider/model
        if ctx.effort:
            cmd += ['--variant', ctx.effort]
        return cmd + ['--', ctx.prompt]

    def command(self, ctx):
        return self._command(ctx, '')

    def resume(self, ctx, session):
        return self._command(ctx, session)

    def env(self, ctx):
        """opencode asks before it touches a folder outside its working directory, and a run without a person answers
        no. Its settings given through the environment allow the folders this task writes to (and nothing else);
        settings a person already put there are kept."""
        try:
            settings = json.loads(os.environ.get(SETTINGS) or '{}')
        except ValueError:
            settings = {}
        settings = settings if isinstance(settings, dict) else {}
        permission = settings.get('permission') if isinstance(settings.get('permission'), dict) else {}
        outside = permission.get('external_directory') if isinstance(permission.get('external_directory'), dict) else {}
        allowed = {}
        for folder in ctx.writable:
            folder = str(folder).rstrip('/')
            allowed |= {folder: 'allow', folder + '/*': 'allow', folder + '/**': 'allow'}
        settings['permission'] = permission | {'external_directory': outside | allowed}
        return {SETTINGS: json.dumps(settings)}

    def parse(self, line, state):
        if not line.startswith('{'):
            return
        try:
            record = json.loads(line)
        except ValueError:
            return
        if not isinstance(record, dict):
            return
        if isinstance(record.get('sessionID'), str) and record['sessionID']:
            state['session'] = record['sessionID']
        part = record.get('part') if isinstance(record.get('part'), dict) else {}
        if record.get('type') == 'step_finish':
            cost = part.get('cost')
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                state['cost_usd'] = round(state.get('cost_usd', 0) + cost, 6)
            if isinstance(part.get('tokens'), dict):
                state['tokens'] = part['tokens']
