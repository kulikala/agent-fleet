"""A shell command from the job definition (`engine_command`). It calls no model by itself."""
from ... import shellvalues, usagelib
from ...i18n import msg
from . import Engine


class Shell(Engine):
    name = 'shell'
    label = msg('msg.engine.shell.label')
    icon = 'SquareTerminal'
    isolation = msg('msg.engine.shell.isolation')
    default_concurrency = 4
    reads_usage = False
    runs_in_output = True

    def check(self, runner, job):
        command = runner.get('engine_command', job.get('engine_command'))
        return '' if isinstance(command, str) and command else msg('msg.engine.shell.no_command')

    def command(self, ctx):
        return ['/bin/sh', '-c', shellvalues.command(ctx.command_template, ctx.values)[0]]

    def env(self, ctx):
        return shellvalues.command(ctx.command_template, ctx.values)[1]

    def usage(self, runner, local_paths=()):
        # No account stands behind a shell command. Only when a run printed rate_limit_event records in the form of
        # Claude Code are they read (a stand-in run can then show the waiting).
        owned = usagelib.usage_stream(local_paths) if local_paths else None
        return owned if owned and owned.get('windows') else None

    def cap_key(self, runner):
        # Only workers that name an account share its count
        return f'shell:{runner["account"]}' if runner.get('account') else None
