"""Fold ledger events into the current state. Only pure functions that read no files.

Every machine gets the same answer from the same set of events (the arrival order does not matter; the order is
(logical time, machine, sequence number)). Other clocks are not used for ordering. The caller judges liveness
(measured by when this machine saw things).
"""
import bisect
import hashlib

from . import ops as ops_module
from .i18n import msg
from .ledger import order

TERMINAL_EVENTS = {'task.paused', 'task.failed', 'task.released', 'task.done'}
# Fields of event data copied into the state row. The fields that express claim and state (state, runner, claim, ...) are decided by the fold only
ROW_FIELDS = {'memo', 'cost_usd', 'tokens', 'session', 'result', 'questions', 'reported', 'retries_used', 'quick_failures', 'exit_code'}


def rank(event):
    """The order that decides a claim. At equal logical time, a hash of the task, generation, worker and claim ID decides."""
    text = f'{event["task"]}|{event["gen"]}|{event["runner"]}|{event["claim"]}'
    return (event['lc'], hashlib.sha256(text.encode()).hexdigest())


def base_row(definition):
    row = dict(definition)
    row.setdefault('pin_runner', '')
    row.setdefault('pin_host', '')
    row.update(state='skipped' if definition.get('skip') else 'pending', runner='', host='', started='', finished='', step='',
               session='', attempt=0, cost_usd=0, tokens=None, result='', questions=0, memo='', history=[], updated='', gen=0,
               claim='', files=[])
    return row


def accepted_ops(events):
    """The accepted requests (in ledger order). If two machines accepted the same ID, the first one is taken."""
    found = {}
    for event in events:
        if event['kind'] != 'op.accepted':
            continue
        op = dict(event.get('data') or {})
        try:
            # pass the same check as on acceptance (a broken request is left out of the effects)
            checked = ops_module.normalize(op)
        except (ops_module.Rejected, TypeError, ValueError, KeyError, AttributeError):
            continue
        op.update(target=checked['target'], args=checked['args'], text=checked['text'])
        op.setdefault('requested_at', checked['requested_at'])
        op.setdefault('by', checked['by'])
        op.setdefault('page', checked['page'])
        op.update(host=event['host'], taken_at=event['at'], seq=event['lc'], ev=(event['host'], event['seq']))
        if op['id'] not in found:
            found[op['id']] = op
    return list(found.values())


class Derived:
    """The tasks of the job definition plus the tasks added by re-run requests (task.rerun).
    An added task goes after the original (after the last task added from the same original).
    It inherits the original's content (variables, weight, prerequisites, stage); only the priority and worker pin come
    from the request. The request decides the ID. A request whose ID already exists adds nothing (if two machines accept
    the same request, only the first takes effect)."""

    def __init__(self, base):
        self.base = [dict(d) for d in base]
        self.by_id = {d['id']: d for d in self.base}
        self.added = {}     # original task ID -> added tasks (in the order added)
        self._all = None

    def add(self, op):
        """Return the ID of the task the request adds, or an empty string if it adds none."""
        args = op.get('args') or {}
        new_id, origin = args.get('id'), self.by_id.get(op['target'])
        if origin is None or new_id in self.by_id:
            return ''
        root = origin.get('origin') or origin['id']
        item = {k: v for k, v in origin.items() if k not in {'origin', 'rerun_op', 'pin_runner', 'pin_host'}}
        item.update(id=new_id, origin=root, rerun_op=op['id'], skip='', pin_runner=args.get('pin_runner', ''), pin_host=args.get('pin_host', ''))
        if 'priority' in args:
            item['priority'] = args['priority']
        self.by_id[new_id] = item
        self.added.setdefault(root, []).append(item)
        self._all = None
        return new_id

    def all(self):
        if self._all is None:
            self._all = [d for own in self.base for d in (own, *self.added.get(own['id'], ()))]
        return self._all


def _result(event):
    data = event.get('data') or {}
    return {'op': data.get('op', ''), 'host': event['host'], 'at': event['at'], 'state': data.get('state', ''), 'text': data.get('text', '')}


def _insert(rows, event):
    """Insert keeping the order. True if it went to the end."""
    if not rows or order(rows[-1]) < order(event):
        rows.append(event)
        return True
    bisect.insort(rows, event, key=order)
    return False


class Folder:
    """Each time events arrive, fold again only the tasks they concern.

    The state of a task depends only on its definition, its events, its retry requests and the effects of requests
    (priority, pin, skip), so the rows of other tasks can be reused. Events are inserted keeping their order, so an old
    event that arrives late because of sync gives the same result as folding everything from the start. Requests stack on
    the effects of earlier ones, so when an old request arrives late, or a request that adds a worker arrives (earlier
    requests for all workers apply to it too), every task is folded again."""

    def __init__(self, definitions, runner_names):
        self.base, self.names = definitions, list(runner_names)
        self.by_task, self.op_events, self.result_events = {}, [], []
        self.revision = 0    # number that increases whenever the result of the fold changes
        self._fresh_ops, self._restart, self._changed = [], True, True
        self._start()

    def add(self, events):
        for event in events:
            kind = event['kind']
            if kind.startswith(('claim.', 'task.')):
                if event.get('task'):
                    _insert(self.by_task.setdefault(event['task'], []), event)
                    self.dirty.add(event['task'])
            elif kind == 'op.accepted':
                if _insert(self.op_events, event):
                    self._fresh_ops.append(event)
                else:
                    self._restart = True
            elif kind == 'op.result':
                if _insert(self.result_events, event):
                    self.results.setdefault((event.get('data') or {}).get('op', ''), []).append(_result(event))
                    self._changed = True
                else:
                    self._restart = True

    @property
    def definitions(self):
        return self.derived.all()

    def _start(self):
        self.ops = accepted_ops(self.op_events)
        self.added = ops_module.fold(self.ops, self.names)['added']
        self.overlay = ops_module.Overlay([*self.names, *self.added])
        self.derived, self.retries, self.dirty = Derived(self.base), {}, set()
        self.tasks, self.claims, self.results = {}, {}, {}
        for event in self.result_events:
            self.results.setdefault((event.get('data') or {}).get('op', ''), []).append(_result(event))
        for op in self.ops:
            self._take(op)
        self.known_ops = {op['id'] for op in self.ops}
        self.dirty = set(self.derived.by_id)
        self._fresh_ops, self._restart, self._changed = [], False, True

    def _take(self, op):
        self.overlay.apply(op)
        if op['kind'] == 'task.rerun':
            self.dirty.add(self.derived.add(op))
        elif op['kind'] in ops_module.TASK_KINDS:
            self.dirty.add(op['target'])
            if op['kind'] == 'task.retry':
                self.retries.setdefault(op['target'], []).append(op)

    def state(self):
        """{ops, results, overlay, tasks, claims}. The rows and lists are reused by the next fold, so the caller must not change them.

        tasks: task ID -> state row (state is pending, running, paused, failed, done or skipped; the caller computes blocked)
        claims: task ID -> {gen, prev, chain, offers (undecided), starts (with the same prev), all_starts}"""
        fresh, self._fresh_ops = [op for op in accepted_ops(self._fresh_ops) if op['id'] not in self.known_ops], []
        if self._restart or any(op['kind'] == 'worker.add' for op in fresh):
            self._start()
        else:
            for op in fresh:
                self.ops.append(op)
                self.known_ops.add(op['id'])
                self._take(op)
        if self._changed or fresh or self.dirty:
            effects = self.overlay.tasks
            for task_id in self.dirty:
                definition = self.derived.by_id.get(task_id)
                if definition is not None:
                    self.tasks[task_id], self.claims[task_id] = _fold_task(
                        definition, self.by_task.get(task_id, []), self.retries.get(task_id, []), effects.get(task_id))
            self.dirty, self._changed = set(), False
            self.revision += 1
            self._state = {'ops': self.ops, 'results': self.results, 'overlay': self.overlay.result(), 'tasks': self.tasks, 'claims': self.claims}
        return self._state


def fold(definitions, runner_names, events):
    """Make the current state (the form of Folder.state) from all events."""
    folder = Folder(definitions, runner_names)
    folder.add(events)
    return folder.state()


def _fold_task(definition, mine, retries, effect):
    """The state row of one task and the outcome of its claims. `mine` holds its events (in ledger order)."""
    row = base_row(definition)
    # generation: the number of retries that took effect
    gen, reset_ops = 0, []
    for op in retries:
        seen = op.get('seen') or {}
        later = any(e['gen'] == gen and e['seq'] > seen.get(e['host'], 0) for e in mine)
        confirmed = any(e['kind'] == 'claim.start' and e['gen'] == gen + 1 for e in mine)
        if confirmed or not later:
            gen += 1
            reset_ops.append(op)
    current = [e for e in mine if e['gen'] == gen]
    closed = {e['claim'] for e in current if e['kind'] in {'claim.withdraw', 'claim.yield', 'claim.start'}}
    starts = [e for e in current if e['kind'] == 'claim.start']
    ended = {e['claim'] for e in current if e['kind'] in TERMINAL_EVENTS}
    by_prev, by_claim = {}, {}
    for event in starts:
        by_prev.setdefault((event.get('data') or {}).get('prev', ''), []).append(event)
    for event in current:
        if event['kind'].startswith('task.'):
            by_claim.setdefault(event['claim'], []).append(event)
    # claim chain: after each claim ends, the first-ranked start that follows it
    chain, winners, prev = [], set(), ''
    while True:
        candidates = [e for e in by_prev.get(prev, []) if e['claim'] not in winners]
        if not candidates:
            break
        winner = min(candidates, key=rank)
        chain.append(winner)
        winners.add(winner['claim'])
        if winner['claim'] not in ended:
            break
        prev = winner['claim']
    row['gen'] = gen
    for op in reset_ops:
        row['history'].append({'at': op['taken_at'], 'text': msg('msg.history.retry')})
    row['reset_ops'] = [op['id'] for op in reset_ops]
    for attempt, claim in enumerate(chain, 1):
        row.update(state='running', runner=claim['runner'], host=claim['host'], started=claim['at'], finished='',
                   attempt=attempt, claim=claim['claim'])
        row['history'].append({'at': claim['at'], 'text': msg('msg.history.started') if attempt == 1 else msg('msg.history.resumed')})
        for event in sorted(by_claim.get(claim['claim'], []), key=lambda e: e['seq']):
            _apply(row, event)
    done_elsewhere = [e for e in current if e['kind'] == 'task.done' and e['claim'] not in winners]
    if row['state'] != 'done' and done_elsewhere:
        # if the confirmed claimant has no completion and only a failed claimant has one, take it (the output is already copied)
        event = min(done_elsewhere, key=rank)
        row.update(runner=event['runner'], host=event['host'], claim=event['claim'])
        _apply(row, event)
    row['updated'] = max([e['at'] for e in current] + [op['taken_at'] for op in reset_ops] + [''])
    _overlay_task(row, effect)
    # position being contested: after the last claim if it ended, the same position as that claim if it is running
    if chain and chain[-1]['claim'] in ended:
        tip = chain[-1]['claim']
    elif chain:
        tip = (chain[-1].get('data') or {}).get('prev', '')
    else:
        tip = ''
    offers = [e for e in current if e['kind'] == 'claim.offer' and e['claim'] not in closed and (e.get('data') or {}).get('prev', '') == tip]
    return row, {'gen': gen, 'prev': tip, 'chain': chain, 'offers': offers,
                 'running': chain[-1]['claim'] if chain and chain[-1]['claim'] not in ended else '',
                 'starts': by_prev.get(tip, []),
                 'all_starts': [e for e in mine if e['kind'] == 'claim.start'],
                 'ended': {e['claim'] for e in mine if e['kind'] in TERMINAL_EVENTS | {'claim.yield'}},
                 'winners': winners}


def _apply(row, event):
    data = event.get('data') or {}
    kind = event['kind']
    step = data.get('step')
    row.update({k: v for k, v in data.items() if k in ROW_FIELDS})
    if kind == 'task.note':
        if data.get('reported'):
            row['reported'] = event['at']
        if step:
            row['step'] = step
            row['history'].append({'at': event['at'], 'text': step})
    elif kind == 'task.paused':
        row.update(state='paused', finished=event['at'])
        row['history'].append({'at': event['at'], 'text': msg('msg.history.paused', memo=data.get('memo', ''))})
    elif kind == 'task.failed':
        row.update(state='failed', finished=event['at'])
        row['history'].append({'at': event['at'], 'text': msg('msg.history.failed', memo=data.get('memo', ''))})
    elif kind == 'task.released':
        row.update(state='pending', runner='', host='', session='', started='', claim='')
        row['history'].append({'at': event['at'], 'text': data.get('memo') or msg('msg.history.reset')})
    elif kind == 'task.skipped':
        row.update(state='skipped', finished=event['at'])
    elif kind == 'task.done':
        row.update(state='done', finished=event['at'], step=msg('msg.step.done'), files=(event.get('data') or {}).get('files', []))
        row['history'].append({'at': event['at'], 'text': msg('msg.history.done')})


def _overlay_task(task, item):
    """Apply the effects of requests on a task (priority, pin, skip)."""
    if not item:
        return
    if 'priority' in item:
        task['priority'] = item['priority']
    if 'pin_at' in item:
        task.update(pin_runner=item['pin_runner'], pin_host=item['pin_host'])
    if item.get('skip') and task['state'] in {'pending', 'paused', 'failed'}:
        task.update(skipped_from=task['state'], state='skipped', skip=item['skip'])
    elif item.get('skip') == '' and task['state'] == 'skipped' and task.get('skipped_from'):
        task.update(state=task['skipped_from'], skip='')
    elif item.get('skip') == '' and task['state'] == 'skipped':
        task.update(state='pending', skip='')


def seen_marks(events, task_id):
    """What a retry request records: the events of this task that were visible on acceptance (the highest sequence number per machine)."""
    marks = {}
    for event in events:
        if event.get('task') == task_id and event['kind'].startswith(('claim.', 'task.')):
            marks[event['host']] = max(marks.get(event['host'], 0), event['seq'])
    return marks


def lost(claims, claim_id):
    """Did our start (claim_id) fail to claim? A start that is in the ledger but not in the claim chain did."""
    info = claims or {}
    started = any(e['claim'] == claim_id for e in info.get('all_starts', []))
    return started and claim_id not in info.get('winners', set())
