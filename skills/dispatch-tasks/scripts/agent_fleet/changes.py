"""Classification of status changes. The changes that alter a reader's judgement (events) and the values that only
need to arrive together with an event (accompanying values) are decided here, in one place.

Updating the page (live.survey), notifying the main session (live.record_change) and the milestones of the event ledger
(dispatcher.notify) all use this classification. Every function answers from the status it is given alone (it reads no
file and no clock).

Accompanying values: when the status was built, when the last response and the usage were read, the usage values and
reset times, cost, and the token counts of running tasks.
Of the usage, these changes are events: a cap was reached, it cannot be read, extra usage began, it was read for the
first time.
"""
import hashlib
import json

from .i18n import key_of, t

OPEN = {'pending', 'paused', 'blocked', 'running'}
FINISH = {'done': 'cli.changes.state.done', 'failed': 'cli.changes.state.failed', 'skipped': 'cli.changes.state.skipped',
          'paused': 'cli.changes.state.paused', 'blocked': 'cli.changes.state.blocked', 'pending': 'cli.changes.state.pending'}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:20]


def _without(row, *keys):
    return {k: v for k, v in row.items() if k not in keys}


def usage_state(usage):
    """The items of a usage record that are treated as events."""
    windows = dict(usage.get('windows') or {})
    for name in ('five_hour', 'seven_day'):
        old = usage.get(name)
        if isinstance(old, dict) and old.get('pct') is not None:
            windows[name] = {'used_percent': old['pct'], 'cap': old.get('cap')}
    number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool)
    return {'read': bool(usage.get('read_at') or usage.get('at')), 'error': usage.get('error') or '', 'extra': usage.get('using_extra_usage'),
            'full': sorted(k for k, w in windows.items() if isinstance(w, dict) and number(w.get('used_percent')) and number(w.get('cap')) and w['used_percent'] >= w['cap'])}


def core(public):
    """The published status without the accompanying values. It is an event when this changes."""
    view = _without(public, 'generated')
    if 'totals' in view:
        view['totals'] = _without(view['totals'], 'cost_usd')
    view['tasks'] = [_without(t, 'cost_usd', 'tokens') if t.get('state') == 'running' else t for t in view.get('tasks', [])]
    if isinstance(view.get('ui_items'), dict):   # the values of UI items come along; their definitions are part of the view
        view['ui_items'] = _without(view['ui_items'], 'values')
    view['runners'] = [_without(r, 'last_seen', 'cost_usd') | {'usage': usage_state(r.get('usage') or {})} for r in view.get('runners', [])]
    return view


def digests(public):
    """core: the hash of what makes events. whole: the hash of everything, accompanying values included."""
    return {'core': digest(core(public)), 'whole': digest(_without(public, 'generated'))}


# ---- milestones ----

def with_version(data, state):
    """The workers whose version is in this state (versions.survey)."""
    return [r for r in data.get('runners', []) if not r.get('released') and (r.get('tool_version') or {}).get('state') == state]


def milestones(data, host=''):
    """The milestones that need a person's or an agent's judgement, and the end of the run. With host, the per-task
    milestones are only those of that machine."""
    tasks = data.get('tasks', [])
    own = [t for t in tasks if not host or t.get('host') == host]
    return {
        'failed': [t for t in own if t.get('state') == 'failed'],
        'auth': [t for t in own if t.get('state') == 'paused' and key_of(t.get('memo')) == 'msg.memo.auth'],
        'stale': sorted(t['id'] for t in tasks if t.get('stale')),
        'conflicts': list(data.get('conflicts') or []),
        'unsupported': [r for r in with_version(data, 'unsupported') if r.get('stopped') is not None],
        'old': with_version(data, 'old'),
        'old_machines': list(data.get('old_machines') or []),
        'ended': bool(tasks) and not any(t.get('state') in OPEN for t in tasks),
    }


def signature(data):
    """A summary to compare with the previous round. It holds neither accompanying values nor heartbeats."""
    marks = milestones(data)
    return {
        'tasks': {t['id']: [t.get('state', ''), t.get('gen', 0)] for t in data.get('tasks', [])},
        'workers': {r['name']: [r.get('stopped'), bool(r.get('released'))] for r in data.get('runners', [])},
        'ops': {o['id']: o.get('state', '') for o in data.get('ops', []) if o.get('id')},
        'fleet': data.get('fleet', ''),
        'conflicts': len(marks['conflicts']),
        'stale': marks['stale'],
        'auth': sorted({t.get('runner') or '' for t in marks['auth']}),
        'unsupported': sorted(r['name'] for r in marks['unsupported']),
        'old': sorted(r['name'] for r in marks['old']),
        'old_machines': sorted(m['host'] for m in marks['old_machines']),
        'ended': marks['ended'],
    }


def _names(ids, limit=3):
    ids = sorted(ids)
    head = ', '.join(ids[:limit])
    return f'{head} {t("cli.changes.more", count=len(ids) - limit)}' if len(ids) > limit else head


def changes(old, new):
    """The differences between two summaries, as a list of short phrases."""
    out = []
    started, finished = [], {}
    for tid, (state, gen) in new['tasks'].items():
        before = old['tasks'].get(tid)
        if before == [state, gen]:
            continue
        if state == 'running':
            started.append(tid)
        else:
            finished.setdefault(t(FINISH[state]) if state in FINISH else state, []).append(tid)
    if started:
        out.append(t('cli.changes.started', names=_names(started)))
    for label, ids in finished.items():
        out.append(f'{label} {_names(ids)}')
    for name, (stopped, released) in new['workers'].items():
        before = old['workers'].get(name)
        if before is None:
            out.append(t('cli.changes.worker_added', name=name))
        elif before != [stopped, released]:
            phrase = 'cli.changes.worker_released' if released else 'cli.changes.worker_stopped' if stopped else 'cli.changes.worker_started'
            out.append(t(phrase, name=name))
    applied = [i for i, s in new['ops'].items() if s != old['ops'].get(i) and s in ('applied', 'failed', 'rejected')]
    if applied:
        out.append(t('cli.changes.requests_applied', count=len(applied)))
    if new['fleet'] != old['fleet']:
        phrase = {'running': 'cli.changes.fleet_running', 'idle': 'cli.changes.fleet_idle', 'closed': 'cli.changes.fleet_closed'}.get(new['fleet'])
        out.append(t(phrase) if phrase else f'Fleet {new["fleet"]}')
    if new['conflicts'] and not old['conflicts']:
        out.append(t('cli.changes.waiting_sync'))
    gone_stale = set(new['stale']) - set(old['stale'])
    if gone_stale:
        out.append(t('cli.changes.no_response', names=_names(gone_stale)))
    return out


def attention(old, new):
    """The changes that need the main session's judgement. They are notified even while the page's updater is running."""
    out = []
    failed = [i for i, value in new['tasks'].items() if value[0] == 'failed' and old['tasks'].get(i) != value]
    if failed:
        out.append(t('cli.changes.failed_tasks', names=_names(failed)))
    auth = set(new['auth']) - set(old.get('auth', []))
    if auth:
        out.append(t('cli.changes.auth_workers', names=_names(auth)))
    stale = set(new['stale']) - set(old['stale'])
    if stale:
        out.append(t('cli.changes.stale_tasks', names=_names(stale)))
    if new['conflicts'] and not old['conflicts']:
        out.append(t('cli.changes.waiting_sync'))
    for key, phrase in (('unsupported', 'cli.changes.version_stopped'), ('old', 'cli.changes.version_old'), ('old_machines', 'cli.changes.version_machines')):
        found = set(new[key]) - set(old.get(key, []))
        if found:
            out.append(t(phrase, names=_names(found)))
    if new['ended'] and not old.get('ended'):
        out.append(t('cli.changes.nothing_left'))
    return out
