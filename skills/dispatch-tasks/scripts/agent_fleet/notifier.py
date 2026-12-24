"""Resolving where notifications to the main session go, and sending them.

With notify.command in the settings, the notice goes to that command on standard input instead of a session.

The target is fixed by session id, and at send time its current name is looked up in the list of running sessions.
SendMessage addresses by name, so nothing is sent when another session has the same name (it could be mistaken).
The periodic step cannot use SendMessage directly, so a short claude -p sends it (it arrives as a message between
sessions, not as input from a person).
"""
import json
import os
import shlex
import subprocess
from pathlib import Path

from . import config, events, names, places
from .i18n import t

SENDER_NAME = names.TOOL + ' notice'
TOOL = names.TOOL
SEND_SECONDS = 300
QUOTE_LIMIT = 200


def __getattr__(name):
    # QUOTE_NOTE: the line that goes with quoted text. Looked up on use, so it follows the language of the settings at that time
    if name == 'QUOTE_NOTE':
        return t('cli.notify.quote_note')
    raise AttributeError(name)


def quote(text):
    """A text that others can write (a job title, a reason, a note), for use inside a notification: one line, cut to a
    fixed length, inside quotation marks that the text itself cannot close."""
    text = ' '.join(str(text or '').split())[:QUOTE_LIMIT]
    return '"' + text.replace('"', "'") + '"'


def sessions():
    """The running sessions (claude agents --json). The file named by the environment variable AGENT_FLEET_AGENTS_JSON replaces it (for tests)."""
    source = os.environ.get(names.env('AGENTS_JSON'))
    try:
        text = Path(source).read_text(encoding='utf-8') if source else subprocess.run(
            ['claude', 'agents', '--json'], capture_output=True, text=True, timeout=60).stdout
        found = json.loads(text or '[]')
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [a for a in found if isinstance(a, dict) and a.get('sessionId') and a.get('pid')] if isinstance(found, list) else []


def find(session_id):
    """The name of the target session, and why it cannot be sent to."""
    live = sessions()
    name = next((a.get('name') or '' for a in live if a['sessionId'] == session_id), None)
    if name is None:
        return '', t('cli.notify.not_running')
    if not name:
        return '', t('cli.notify.no_name')
    if sum(a.get('name') == name for a in live) > 1:
        return '', t('cli.notify.same_name', name=name)
    return name, ''


def send_command(command, text):
    """Give a notice to a command on standard input and return whether it was taken and why not."""
    code, output = events.run_command(command, places.scrub(text) + '\n', config.notify_timeout(events.COMMAND_SECONDS))
    return code == 0, (output or f'exit code {code}')[:200]


def send(name, text):
    """Send to a session and return whether it was sent and why not. With the environment variable AGENT_FLEET_SENDER, the target and the text are passed to that command (for tests)."""
    text = places.scrub(text)   # the one place every notification passes: no path of this machine leaves it
    sender = os.environ.get(names.env('SENDER'))
    if sender:
        done = subprocess.run(shlex.split(sender) + [name, text], capture_output=True, text=True)
        return done.returncode == 0, done.stderr.strip()[:200]
    prompt = t('cli.notify.prompt', tool=TOOL, name=name, body=text)
    # The sender runs in the state folder: a folder of this machine with no project settings of its own
    folder = config.state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run(['claude', '-p', prompt, '-n', SENDER_NAME, '--model', 'haiku', '--setting-sources', 'project',
                               '--no-session-persistence', '--allowedTools', 'SendMessage,ListAgents,ToolSearch', '--max-turns', '6'],
                              capture_output=True, text=True, timeout=SEND_SECONDS, cwd=str(folder), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, t('cli.notify.timeout')
    except OSError as exc:
        return False, t('cli.notify.cannot_run', reason=exc.strerror or type(exc).__name__)
    last = (done.stdout.strip().splitlines() or [''])[-1].strip()
    return done.returncode == 0 and last == 'SENT', (last or done.stderr.strip())[:200]
