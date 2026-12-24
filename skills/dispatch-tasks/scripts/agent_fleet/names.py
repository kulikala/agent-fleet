"""Every name the tool shows or writes comes from here."""
from pathlib import Path

TOOL = 'agent-fleet'                    # the command, the config folder and the state folder
SKILL = 'dispatch-tasks'                # the folder of the skill that holds the command
PACKAGE = 'agent_fleet'
ENV_PREFIX = 'AGENT_FLEET_'
STATUS_SCHEMA = 'agent-fleet.status/1'
JOB_SCHEMA = 'agent-fleet.job/1'
EVENT_SCHEMA = 'agent-fleet.ev/1'       # one event of a run's ledger
DEF_SCHEMA = 'agent-fleet.def/1'
BEAT_SCHEMA = 'agent-fleet.hb/1'
BUNDLE_SCHEMA = 'agent-fleet.bundle/1'
HOST_SCHEMA = 'agent-fleet.host/1'        # what one machine tells about itself (its engines)
OP_SCHEMA = 'agent-fleet.op/1'
MILESTONE_SCHEMA = 'agent-fleet.milestone/1'   # one file of the event ledger (events.py)
OPS_TEXT_HEADER = 'agent-fleet ops/1'
LEDGER_FORMAT = 1                       # <ledger>/format.json and the `format` of each event
PACK_PREFIX = 'fdz1:'
SYSTEMD_UNIT = 'agent-fleet-tend'       # <unit>.service and <unit>.timer
WORKER_UNIT_PREFIX = 'agent-fleet-worker'
LAUNCHD_LABEL = 'local.agent-fleet.tend'
TIMER_SECONDS = 120
VERSION = (Path(__file__).parent / 'VERSION').read_text(encoding='utf-8').strip()
# A name that is used in a path or a command: a task id, a worker name, a host name.
ID_PATTERN = r'[A-Za-z0-9][A-Za-z0-9._-]*'


def env(name):
    """The environment variable of this tool for a short name (HOST -> AGENT_FLEET_HOST)."""
    return ENV_PREFIX + name
