"""The decision of the page's updater to wait: write, wait or end, from collected facts. Reads neither clock nor files.

What counts as an event is decided in changes.py; here only how long to wait and when to write. The state of the Fleet is
not a condition: nothing happens while it runs if there is no task to take, and after a stop request the running tasks
still run to the end.
"""
import os
from dataclasses import dataclass

from .i18n import t

DEFAULTS = {
    'GAP': 20,          # lower bound between writes of events of one run (seconds)
    'LOOSE_GAP': 300,   # interval for writing changes of the values that come along, for a run with activity (seconds)
    'POLL': 60,         # interval for reading requests from the DB while there is activity or the main session is engaged, and a person acted within WARM (seconds)
    'POLL_SLOW': 300,   # the same otherwise
    'POLL_LAST': 120,   # if this many seconds have passed since requests were last read, read them once more before ending
    'QUIET': 300,       # end when there is no activity and this many seconds have passed since the last event
    'WARM': 600,        # after a person acts, do not end for this many seconds, for the next action
    'SETTLE': 300,      # seconds to keep scanning folders after the ledger changed. Outputs of other machines may sync later than the ledger
    'WAIT': 150,        # cap on the wait of one call (seconds). A foreground Bash moves to the background at 180 seconds, so shorter than that
    'ROUNDS': 50,       # the updater hands over when its rounds reach this number
}
EMPTY_ROUND = 1 / 7     # how many rounds a return with nothing to do counts as. The context grows by about 2,500 tokens per round and about 360 per empty return

WAIT, WRITE, END = 'wait', 'write', 'end'


def seconds(name, default=None):
    """A value such as a waiting time. Changed with the environment variable AGENT_FLEET_PAGE_<name>."""
    return float(os.environ.get('AGENT_FLEET_PAGE_' + name, DEFAULTS.get(name, 0) if default is None else default))


@dataclass(frozen=True)
class Facts:
    now: float
    active: bool = False          # a running task, or an open request accepted recently
    engaged: bool = False         # the main session is busy or waits for the user, so it cannot pass on the page's calls
    events: tuple = ()            # events to write now (reasons)
    loose: tuple = ()             # values that come along, due for a run with activity (reasons)
    poked: bool = False           # page poke was called after the previous round
    garbage: bool = False         # there are old assets not deleted
    polled_at: float = 0          # when requests were last read (0: not read since start)
    event_at: float = 0           # when the last event happened (including ones waiting for the gap)
    human_at: float = 0           # when a person last acted


def warm(now, human_at):
    """Is this the time to be ready for the person's next action?"""
    return now - human_at < seconds('WARM')


def poll_every(now, human_at, near):
    """near: requests have to be read often, because there is activity or nobody else would pass them on."""
    return seconds('POLL') if near and warm(now, human_at) else seconds('POLL_SLOW')


def decide(f):
    """Return (what to do, list of reasons)."""
    why = [*f.events, *f.loose]
    if f.poked:
        why.append(t('cli.pace.poked'))
    if not f.polled_at or f.now - f.polled_at >= poll_every(f.now, f.human_at, f.active or f.engaged):
        why.append(t('cli.pace.requests'))
    if why:
        return WRITE, why
    if f.active or f.now - f.event_at < seconds('QUIET') or warm(f.now, f.human_at):
        return WAIT, []
    if f.garbage:
        return WRITE, [t('cli.pace.garbage')]   # clean up before ending
    if f.now - f.polled_at >= seconds('POLL_LAST'):
        return WRITE, [t('cli.pace.last_requests')]
    return END, []


def spent(rounds, empties):
    """Rounds the updater has used. Returns with nothing to do also count for the context they add."""
    return rounds + empties * EMPTY_ROUND


def scan_due(now, active, ledger_at, scan_at, took, watching):
    """Whether to scan folders: only while there is activity, for a while after the ledger changed, while no scan that started after a ledger change exists,
    or while a person has a file open (watching)."""
    return active or ledger_at > scan_at - took or now - ledger_at < seconds('SETTLE') or watching
