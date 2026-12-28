"""Requests (ops) from the page, people and agents. An accepted request is only appended to the coordination ledger
as an event and never rewritten; readers compute its effect by laying the requests on top of each other with the same
rules.

Events appended to the ledger:
  op.accepted   an accepted request. The machine that accepted it appends it once
  op.result     a record that a request was confirmed (applied) or could not be applied (failed). The machine that
                confirmed it appends it
"""
import datetime as dt
import json
import math
import re
import uuid

from . import config, engines, names, versions
from . import i18n
from .i18n import msg, render

SCHEMA = names.OP_SCHEMA
TEXT_HEADER = names.OPS_TEXT_HEADER
NAME = re.compile(names.ID_PATTERN)
ID_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{7,63}')
FLEET_KINDS = {'fleet.start', 'fleet.stop', 'fleet.close'}
WORKER_KINDS = {'worker.start', 'worker.stop', 'worker.release', 'worker.unrelease', 'worker.set', 'worker.add'}
TASK_KINDS = {'task.priority', 'task.pin', 'task.skip', 'task.unskip', 'task.retry', 'task.rerun'}
PAGE_KINDS = {'alert.resolve'}
RUN_KINDS = {'run.set'}   # a setting of the run itself: language
# Handled by usage.refresh() on each machine that has workers. usage.refresh re-reads the usage values that are old; fleet.refresh
# re-reads all of them, after the periodic step has looked at the machine's workers and tasks
USAGE_KINDS = {'usage.refresh', 'fleet.refresh'}
AGENT_KINDS = {'request', 'comment'}
KINDS = FLEET_KINDS | WORKER_KINDS | TASK_KINDS | PAGE_KINDS | USAGE_KINDS | AGENT_KINDS | RUN_KINDS
OPEN_STATES = {'requested', 'accepted'}
SET_KEYS = {'concurrency', 'usage_cap', 'label', 'account'}
MAX_TARGET, MAX_ARGS = 300, 2000   # length limits of the items kept in the ledger (a text is at most 4000 characters)
ADD_KEYS = {'host', 'engine', 'account', 'concurrency', 'usage_cap', 'label', 'model', 'effort'}
# what a worker's row holds besides ADD_KEYS: an engine's own field cannot take one of these names
RUNNER_KEYS = {'name', 'host', 'engine', 'released', 'stopped', 'stopped_by', 'stopped_needs', 'tool_version', 'added', 'engine_command', 'account_aliases', 'usage_margin'}


class Rejected(ValueError):
    """A request refused by a check. `message` is the message object giving the reason that the page shows."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message

    def __str__(self):
        return render(self.message)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _safe(value):
    # It goes into file names and file search patterns, so separators, pattern characters and long names are refused.
    return isinstance(value, str) and 0 < len(value) <= 80 and value not in {'.', '..'} and not any(c in value for c in '/\\\x00\n\r:*?<>|"[]')


def _name(value):
    """A name that goes into paths and commands (a worker, a host, a task): the same rule as in job definitions."""
    return _safe(value) and bool(NAME.fullmatch(value))


def usage_cap(value):
    """Put a usage cap into the form the engines read: none, or for the 5-hour and the 7-day window each 50 to 95 or
    none; the 7-day window also takes spread (a daily share)."""
    if value in (None, 'none'):
        return 'none'
    if not isinstance(value, dict) or set(value) - {'five_hour', 'seven_day'}:
        raise Rejected(msg('msg.op.cap.form'))
    result = {}
    for key in ('five_hour', 'seven_day'):
        item = value.get(key, 'none')
        if item in (None, 'none'):
            continue
        if key == 'seven_day' and item == 'spread':
            result[key] = 'spread'
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not 50 <= item <= 95:
            raise Rejected(msg('msg.op.cap.range_week' if key == 'seven_day' else 'msg.op.cap.range'))
        result[key] = item
    return result or 'none'


def _check_fields(args, fixed):
    """The keys besides the fixed ones are an engine's own fields: a plain name and a text or a number. Whether the
    worker's engine has the field is checked against the ledger when the request is taken."""
    for key in set(args) - fixed:
        value = args[key]
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', str(key)) or key in RUNNER_KEYS or isinstance(value, bool) or not (
                (isinstance(value, str) and len(value) <= 200) or (isinstance(value, (int, float)) and math.isfinite(value))):
            raise Rejected(msg('msg.op.add.field', field=str(key)[:40]))


def normalize(doc):
    """Check only the shape of one request the page wrote, and normalize it. Whether the target exists now and its
    state fits is checked when the request is accepted."""
    if not isinstance(doc, dict):
        raise Rejected(msg('msg.op.not_mapping'))
    op_id, kind = doc.get('id'), doc.get('kind')
    if not isinstance(op_id, str) or not ID_PATTERN.fullmatch(op_id):
        raise Rejected(msg('msg.op.bad_id'))
    if not isinstance(kind, str) or kind not in KINDS:
        raise Rejected(msg('msg.op.unknown_kind'))
    target, args, text = doc.get('target') or '', doc.get('args') or {}, doc.get('text') or ''
    if not isinstance(target, str) or not isinstance(args, dict) or not isinstance(text, str):
        raise Rejected(msg('msg.op.bad_types'))
    if len(text) > 4000:
        raise Rejected(msg('msg.op.text_too_long'))
    if not isinstance(doc.get('run') or '', str):
        raise Rejected(msg('msg.op.run_not_string'))
    if kind in WORKER_KINDS | TASK_KINDS and not _safe(target):
        raise Rejected(msg('msg.op.no_target'))
    if kind == 'run.set':
        if target or set(args) != {'language'}:
            raise Rejected(msg('msg.op.run_set.form'))
        language = '' if args['language'] in (None, '', 'default') else args['language']   # empty: back to the job's or the machine's
        if not isinstance(language, str) or language and not config.LANGUAGE.fullmatch(language):
            raise Rejected(msg('msg.op.run_set.form'))
        args = {'language': language}
    elif kind == 'worker.set':
        if not args:
            raise Rejected(msg('msg.op.set.empty'))
        args = dict(args)
        _check_fields(args, SET_KEYS)
        if 'concurrency' in args and (type(args['concurrency']) is not int or not 1 <= args['concurrency'] <= 32):
            raise Rejected(msg('msg.op.concurrency'))
        if 'usage_cap' in args:
            args['usage_cap'] = usage_cap(args['usage_cap'])
        for key in ('label', 'account'):
            if key in args and (not isinstance(args[key], str) or not args[key].strip() or len(args[key]) > 80):
                raise Rejected(msg('msg.op.string_1_80', field=key))
            if key in args:
                args[key] = args[key].strip()
        if 'account' in args and not _safe(args['account']):
            raise Rejected(msg('msg.op.token_chars'))
    elif kind == 'worker.add':
        if not _name(target) or not _name(args.get('host')) or not _name(args.get('engine')):
            raise Rejected(msg('msg.op.add.needs'))
        args = dict(args)
        _check_fields(args, ADD_KEYS)
        # without concurrency the engine's own default applies, as for a worker of the job definition
        if 'concurrency' in args and (type(args['concurrency']) is not int or not 1 <= args['concurrency'] <= 32):
            raise Rejected(msg('msg.op.concurrency'))
        args['usage_cap'] = usage_cap(args.get('usage_cap'))
        for key in ('account', 'label', 'model', 'effort'):
            if key in args and (not isinstance(args[key], str) or len(args[key]) > 80):
                raise Rejected(msg('msg.op.string_80', field=key))
        if args.get('account') and not _safe(args['account']):
            raise Rejected(msg('msg.op.token_chars'))
    elif kind == 'task.priority':
        if set(args) != {'priority'} or not _priority(args['priority']):
            raise Rejected(msg('msg.op.priority'))
    elif kind == 'task.pin':
        runner, host = args.get('runner') or '', args.get('host') or ''
        if set(args) - {'runner', 'host'} or not isinstance(runner, str) or not isinstance(host, str):
            raise Rejected(msg('msg.op.pin_form'))
        if runner and host:
            raise Rejected(msg('msg.op.both_pins'))
        args = {'runner': runner, 'host': host}
    elif kind == 'task.rerun':
        # id: the ID of the task to add (the original task's ID plus -number; checked against it when accepted).
        # priority, pin_runner and pin_host are optional
        if set(args) - {'id', 'priority', 'pin_runner', 'pin_host'} or not _name(args.get('id')):
            raise Rejected(msg('msg.op.rerun_args'))
        if 'priority' in args and not _priority(args['priority']):
            raise Rejected(msg('msg.op.priority'))
        pin_runner, pin_host = args.get('pin_runner') or '', args.get('pin_host') or ''
        if not isinstance(pin_runner, str) or not isinstance(pin_host, str):
            raise Rejected(msg('msg.op.rerun_pin_form'))
        if pin_runner and pin_host:
            raise Rejected(msg('msg.op.both_pins'))
        args = {k: v for k, v in args.items() if k in {'id', 'priority'}} | {k: v for k, v in (('pin_runner', pin_runner), ('pin_host', pin_host)) if v}
    elif kind == 'alert.resolve':
        if not isinstance(args.get('key'), str):
            raise Rejected(msg('msg.op.resolve_key'))
        args = {'key': args['key']}
    else:
        args = {}   # the other kinds take no arguments
        if kind in AGENT_KINDS and not text.strip():
            raise Rejected(msg('msg.op.no_text'))
    return {'id': op_id, 'run': doc.get('run') or '', 'kind': kind, 'target': target, 'args': args, 'text': text,
            'by': str(doc.get('by') or '')[:200], 'page': str(doc.get('page') or '')[:200], 'requested_at': str(doc.get('at') or '')[:40]}


def check_size(op):
    """Check the length and the characters of what a newly accepted request leaves in the ledger. Not applied to
    requests already in the ledger."""
    if len(op['target']) > MAX_TARGET:
        raise Rejected(msg('msg.op.target_too_long', max=MAX_TARGET))
    if len(json.dumps(op['args'], ensure_ascii=False)) > MAX_ARGS:
        raise Rejected(msg('msg.op.args_too_long', max=MAX_ARGS))
    try:
        json.dumps(op, ensure_ascii=False, allow_nan=False).encode()
    except ValueError:
        raise Rejected(msg('msg.op.unrecordable')) from None


def _priority(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and abs(value) <= 1000


def _when(value):
    """An ISO 8601 time as a comparable value; the earliest time when it cannot be read."""
    try:
        stamp = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.timezone.utc)


def parse_text(text):
    """Take the requests out of pasted text: only the lines that parse as JSON and have a kind."""
    docs = []
    for line in text.split('\n'):   # splitlines would also split at U+2028 and the like inside a text
        line = line.strip().strip('`')
        if not line.startswith('{'):
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict) and 'kind' in item:
            docs.append({'id': item.get('id'), 'data': item})
    return docs


def new_id():
    return 'op-' + uuid.uuid4().hex[:20]


class Overlay:
    """Lay the accepted requests on top of each other in order to get their effect on workers and tasks. The same list
    gives the same answer on every machine."""

    def __init__(self, runner_names):
        self.runners, self.tasks, self.added, self.resolved, self.closed = {}, {}, {}, set(), False
        self.run, self.fleet_stopped = {}, False
        self.names = dict.fromkeys(runner_names)

    def apply(self, op):
        kind, target, args = op['kind'], op.get('target', ''), op.get('args') or {}
        runners, tasks = self.runners, self.tasks
        if kind == 'fleet.close':
            self.closed = True
            for name in self.names:
                runners.setdefault(name, {})['stopped'] = True
        elif self.closed and kind in FLEET_KINDS | {'worker.start'}:
            return   # a closed run is not reopened (a machine that left does not come back)
        elif kind in FLEET_KINDS:
            # A worker stopped by its own worker.stop stays stopped until its worker.start: the Fleet switch moves the rest
            self.fleet_stopped = kind == 'fleet.stop'
            for name in self.names:
                item = runners.get(name, {})
                if not item.get('released') and item.get('stopped_by') not in ('worker', 'version'):
                    runners.setdefault(name, {}).update(stopped=kind == 'fleet.stop', stopped_by='fleet' if kind == 'fleet.stop' else '')
        elif kind == 'worker.add':
            if target not in self.names:
                self.names[target] = None
                self.added[target] = {'name': target, **{k: v for k, v in args.items() if v not in ('', None)}, 'added': True}
        elif kind in WORKER_KINDS:
            if target not in self.names:
                return
            item = runners.setdefault(target, {})
            if kind in {'worker.start', 'worker.stop'}:
                # reason: the Fleet stopped it for its version (versions.enforce)
                by = 'version' if op.get('reason') == 'version' else 'worker'
                needs = op.get('needs') if by == 'version' and versions.number(op.get('needs')) else ''
                item.update(stopped=kind == 'worker.stop', stopped_by=by if kind == 'worker.stop' else '', stopped_needs=needs if kind == 'worker.stop' else '')
            elif kind in {'worker.release', 'worker.unrelease'}:
                item['released'] = kind == 'worker.release'
            else:
                item.update(args)
        elif kind == 'task.priority':
            tasks.setdefault(target, {})['priority'] = args['priority']
        elif kind == 'task.pin':
            tasks.setdefault(target, {}).update(pin_runner=args.get('runner', ''), pin_host=args.get('host', ''), pin_at=op['taken_at'])
        elif kind in {'task.skip', 'task.unskip'}:
            tasks.setdefault(target, {})['skip'] = (op.get('text') or msg('msg.skip.from_page')) if kind == 'task.skip' else ''
        # task.retry (advances the generation) is counted by fold.py together with the task's events
        elif kind == 'alert.resolve':
            self.resolved.add(args.get('key', ''))
        elif kind == 'run.set':
            self.run.update(args)

    def result(self):
        if self.closed:
            for name in self.names:
                self.runners.setdefault(name, {})['stopped'] = True
        return {'runners': self.runners, 'tasks': self.tasks, 'added': self.added, 'resolved': sorted(self.resolved), 'closed': self.closed, 'run': self.run, 'fleet_stopped': self.fleet_stopped}


def fold(accepted, runner_names):
    """The effect of all accepted requests."""
    overlay = Overlay(runner_names)
    for op in accepted:
        overlay.apply(op)
    return overlay.result()


class Store:
    """The requests of one run. q is its Queue."""

    def __init__(self, q):
        self.q, self.host = q, q.host

    def accepted(self):
        return self.q._fold()['ops']

    def results(self):
        return self.q._fold()['results']

    def _write_op(self, op):
        self.q._append('op.accepted', data=op)

    def own(self, op_id, kind, target, **fields):
        """Accept a request that the tool itself makes. False when it is in the ledger already."""
        if any(op['id'] == op_id for op in self.accepted()):
            return False
        stamp = now()
        self._write_op(normalize({'id': op_id, 'run': self.q.run_id, 'kind': kind, 'target': target, 'at': stamp})
                       | {'schema': SCHEMA, 'taken_at': stamp, 'host': self.host, 'handler': 'engine'} | fields)
        return True

    def record(self, op_id, state, text=''):
        """Append that this machine confirmed a request (applied) or could not apply it (failed); once per request.
        text is a message object, or a plain string written by an agent."""
        if any(r.get('host') == self.host for r in self.results().get(op_id, [])):
            return False
        self.q._append('op.result', data={'op': op_id, 'state': state, 'text': text})
        return True

    def _fields(self, engine):
        """{key: field} of an engine's add-worker fields, from every machine that knows the engine."""
        found = {}
        for known in engines.per_host(self.q).values():
            for item in (known.get(engine) or {}).get('fields') or []:
                if isinstance(item, dict) and isinstance(item.get('key'), str):
                    found.setdefault(item['key'], item)
        return found

    def _check_engine(self, target, args):
        """Can a worker with this engine be added on that machine, as far as the ledger tells? The machine that
        publishes its engines must list the engine as usable; a machine that has not published yet is trusted when any
        machine knows the engine, and makes the final check itself (confirm_local)."""
        hosts, name, host = engines.per_host(self.q), args['engine'], args['host']
        if not any(name in known for known in hosts.values()):
            raise Rejected(msg('msg.op.add.unknown_engine', engine=name, known=', '.join(sorted({n for known in hosts.values() for n in known}))))
        if host in hosts:
            item = hosts[host].get(name)
            if item is None:
                raise Rejected(msg('msg.op.add.not_on_host', engine=name, host=host))
            if not item.get('available'):
                raise Rejected(msg('msg.op.add.unavailable', engine=name, host=host, reason=item.get('reason') or ''))
        fields = self._fields(name)
        unknown = sorted(set(args) - ADD_KEYS - set(fields))
        if unknown:
            raise Rejected(msg('msg.op.add.field', field=', '.join(unknown)))
        missing = [key for key, item in fields.items() if item.get('required') and args.get(key) in ('', None)]
        if missing:
            raise Rejected(msg('msg.op.add.required', engine=name, field=', '.join(missing)))
        for key, item in fields.items():
            if key in args and item.get('type') == 'select' and str(args[key]) not in [str(o) for o in item.get('options') or []]:
                raise Rejected(msg('msg.op.add.option', field=key))
        engine = engines.registry.get(name)
        if engine is not None:
            reason = engine.check({'name': target, **args}, self.q.job)
            if reason:
                raise Rejected(reason)

    def _cannot_run(self, op):
        """The final check of an added worker on its own machine: why its engine cannot run here (a message object), or ''."""
        name = op['args'].get('engine')
        engine = engines.registry.get(name)
        if engine is None:
            return msg('msg.op.add.not_on_host', engine=str(name), host=self.host)
        ok, reason = engine.available({'name': op['target'], **op['args']})
        return '' if ok else msg('msg.op.add.unavailable', engine=name, host=self.host, reason=reason)

    def _check(self, op):
        """Check a request against the current state; Rejected refuses it. Returns the items to add to the accepted request."""
        q, kind, target, args = self.q, op['kind'], op['target'], op['args']
        runners = {r['name']: r for r in q.runners()}
        if op['run'] and op['run'] != q.run_id:
            raise Rejected(msg('msg.op.other_run', run=op['run']))
        if q.overlay()['closed'] and kind not in AGENT_KINDS | PAGE_KINDS:
            raise Rejected(msg('msg.op.run_closed'))
        if kind == 'usage.refresh' and not any(not r.get('released') and engines.reads_usage(r, q) for r in runners.values()):
            raise Rejected(msg('msg.op.no_usage_worker'))
        if kind == 'run.set' and args['language'] and args['language'] not in i18n.packs():
            # the page of the run is written from this machine's packs: a language it does not have would not show
            raise Rejected(msg('msg.op.run_set.language', code=args['language'], known=', '.join(sorted(i18n.packs()))))
        if kind == 'worker.add':
            if target in runners:
                raise Rejected(msg('msg.op.name_taken', name=target))
            self._check_engine(target, args)
            label = args.get('label')
            if label and label in {r['name'] for r in runners.values()} | {r.get('label') for r in runners.values()}:
                raise Rejected(msg('msg.op.label_taken', label=label))
        elif kind in WORKER_KINDS:
            runner = runners.get(target)
            if runner is None:
                raise Rejected(msg('msg.op.no_worker', name=target))
            if runner.get('released') and kind != 'worker.unrelease':
                raise Rejected(msg('msg.op.worker_released', name=target))
            if kind == 'worker.start' and (tool := versions.survey(q)[target])['state'] == 'unsupported':
                raise Rejected(msg('msg.op.worker_version', name=target, host=runner['host'], needed=tool['needed']))
            if kind == 'worker.set':
                others = [r for r in runners.values() if r['name'] != target]
                label = args.get('label')
                if label and (label in {r['name'] for r in others} or label in {r.get('label') for r in others}):
                    raise Rejected(msg('msg.op.label_taken', label=label))
                fields = self._fields(runner['engine'])
                if 'account' in args and (args['account'] == 'login' or 'account' not in fields):
                    raise Rejected(msg('msg.op.set.account'))
                unknown = sorted(set(args) - SET_KEYS - set(fields))
                if unknown:
                    raise Rejected(msg('msg.op.add.field', field=', '.join(unknown)))
        elif kind in TASK_KINDS:
            tasks = q._fold()['tasks']
            task = tasks.get(target)
            if task is None:
                raise Rejected(msg('msg.op.no_task', task=target))
            state = task['state']
            if kind == 'task.pin':
                if state not in {'pending', 'paused'}:
                    raise Rejected(msg('msg.op.pin_state'))
                if args['runner'] and (args['runner'] not in runners or runners[args['runner']].get('released')):
                    raise Rejected(msg('msg.op.pin_runner', name=args['runner']))
                if args['host'] and not any(r['host'] == args['host'] and not r.get('released') for r in runners.values()):
                    raise Rejected(msg('msg.op.pin_host', host=args['host']))
            elif kind == 'task.skip' and state in {'running', 'done', 'skipped'}:
                raise Rejected(msg('msg.op.skip_state'))
            elif kind == 'task.unskip' and state != 'skipped':
                raise Rejected(msg('msg.op.not_skipped'))
            elif kind == 'task.rerun':
                if state != 'done':
                    raise Rejected(msg('msg.op.rerun_not_done'))
                root = task.get('origin') or target
                if not re.fullmatch(re.escape(root) + r'-[0-9]{1,4}', args['id']):
                    raise Rejected(msg('msg.op.rerun_id_form', root=root))
                if args['id'] in tasks:
                    raise Rejected(msg('msg.op.rerun_id_taken', id=args['id']))
                if args.get('pin_runner') and (args['pin_runner'] not in runners or runners[args['pin_runner']].get('released')):
                    raise Rejected(msg('msg.op.pin_runner', name=args['pin_runner']))
                if args.get('pin_host') and not any(r['host'] == args['pin_host'] and not r.get('released') for r in runners.values()):
                    raise Rejected(msg('msg.op.pin_host', host=args['pin_host']))
            elif kind == 'task.retry':
                if state == 'done':
                    raise Rejected(msg('msg.op.retry_done'))
                if state == 'running' and not q.stale(task):
                    raise Rejected(msg('msg.op.retry_running'))
                if state in {'pending', 'skipped'}:
                    raise Rejected(msg('msg.op.retry_state'))
                from . import fold as fold_module   # imported here because fold imports ops
                return {'seen': fold_module.seen_marks(q.task_events(target), target)}
        return {}

    def take(self, docs):
        """Check and accept requests (pairs of an id and a data body). Returns the outcome of each.
        The caller decides and fills in the requester (data's by) and the page that took it (data's page).
        A refused one carries the message object of the reason in 'rejected'."""
        accepted = {op['id']: op for op in self.accepted()}
        outcomes = []
        stamp = now()
        for doc in docs:
            data = dict(doc.get('data') or {})
            outer = doc.get('id')
            if outer is not None and data.get('id') not in (None, outer):
                outcomes.append({'id': outer, 'data': data, 'rejected': msg('msg.op.id_mismatch')})
                continue
            data.setdefault('id', outer)
            outcome = {'id': data.get('id'), 'data': data}
            try:
                if isinstance(data.get('id'), str) and data['id'] in accepted:
                    if accepted[data['id']].get('by', '') != str(data.get('by') or ''):
                        raise Rejected(msg('msg.op.id_taken'))
                    outcome.update(op=accepted[data['id']], known=True)
                else:
                    op = normalize(data)
                    check_size(op)
                    op.update(self._check(op))
                    handler = 'agent' if op['kind'] in AGENT_KINDS else 'page' if op['kind'] in PAGE_KINDS else 'engine'
                    op.update(schema=SCHEMA, run=self.q.run_id, taken_at=stamp, host=self.host, handler=handler)
                    self._write_op(op)   # the requests that follow are checked with this one's effect applied
                    accepted[op['id']] = outcome['op'] = op
            except Rejected as exc:
                outcome['rejected'] = exc.message
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError):
                outcome['rejected'] = msg('msg.op.malformed')   # one malformed request does not stop taking the ones after it
            outcomes.append(outcome)
        return outcomes

    def confirmers(self, op, runners=None):
        """The names of the machines that confirm this request."""
        runners = runners if runners is not None else self.q.runners()
        if op['kind'] in FLEET_KINDS or op['kind'] == 'fleet.refresh':
            return sorted({r['host'] for r in runners if not r.get('released')})
        if op['kind'] in USAGE_KINDS:
            return sorted({r['host'] for r in runners if not r.get('released') and engines.reads_usage(r, self.q)})
        if op['kind'] in WORKER_KINDS:
            return sorted({r['host'] for r in runners if r['name'] == op['target']})
        return [op['host']]

    def rows(self):
        """The requests shown in the status. state is accepted (waiting for sync or confirmation), applied or failed."""
        results, runners, rows = self.results(), self.q.runners(), []
        tasks, accepted = self.q._fold()['tasks'], self.accepted()
        last_unskip = {op['target']: index for index, op in enumerate(accepted) if op['kind'] == 'task.unskip'}
        for index, op in enumerate(accepted):
            recs = results.get(op['id'], [])
            needed = [] if op['handler'] == 'agent' else self.confirmers(op, runners)
            done = {r['host'] for r in recs}
            waiting = [h for h in needed if h not in done]
            failed = [r for r in recs if r.get('state') == 'failed']
            text = (failed or recs)[-1].get('text', '') if recs else ''
            if op['handler'] == 'agent':
                state = recs[-1]['state'] if recs else 'accepted'
                text = text if recs else msg('msg.op.waiting_agent')
            elif op['kind'] in TASK_KINDS | PAGE_KINDS | RUN_KINDS:
                # A request on a task has no confirming machine; whether it took effect is computed from the current state.
                state, text, waiting = self._task_effect(op, tasks, last_unskip.get(op['target'], -1) > index)
            elif op['kind'] in USAGE_KINDS:
                # even if one machine failed to read, keep it open until the others have finished reading
                state = 'accepted' if waiting else 'failed' if failed else 'applied'
                told = i18n.join([r['text'] for r in failed or recs if r.get('text')], 'msg.op.results')
                reading = 'msg.op.reading_usage' if op['kind'] == 'usage.refresh' else 'msg.op.waiting_hosts'
                text = msg(reading, hosts=', '.join(waiting)) if waiting else told or msg('msg.op.no_target_worker')
            else:
                state = 'failed' if failed else 'accepted' if waiting or not recs else 'applied'
                if state == 'accepted':
                    text = msg('msg.op.waiting_hosts', hosts=', '.join(waiting or needed))
                elif state == 'applied':
                    text = msg('msg.op.checked_hosts', hosts=', '.join(sorted(done)))
            rows.append({'id': op['id'], 'kind': op['kind'], 'target': op['target'], 'args': op['args'], 'text': op['text'], 'by': op['by'], 'page': op.get('page', ''),
                         'at': op['requested_at'] or op['taken_at'], 'taken_at': op['taken_at'], 'host': op['host'], 'handler': op['handler'],
                         'state': state, 'result': text, 'waiting': waiting, 'closed_at': '' if state == 'accepted' else max((r['at'] for r in recs), default=op['taken_at'])})
        return rows

    def _task_effect(self, op, tasks, unskipped=False):
        """Compute from the current state whether a request on a task took effect. unskipped: an "unskip" was accepted
        after this request."""
        task = tasks.get(op['target'])
        if op['kind'] == 'task.rerun':
            new = tasks.get(op['args'].get('id'))
            if new is not None and new.get('rerun_op') == op['id']:
                return 'applied', msg('msg.op.rerun_added', id=new['id']), []
            return 'failed', msg('msg.op.rerun_clash'), []
        if op['kind'] == 'task.retry' and task is not None:
            if op['id'] in task.get('reset_ops', []):
                return 'applied', msg('msg.op.reset_pending') if task['state'] == 'pending' else msg('msg.op.retry_started'), []
            return 'failed', msg('msg.op.retry_void'), []
        if op['kind'] == 'task.skip' and task is not None and task['state'] in {'running', 'done'}:
            # A task put back by a later unskip may run and finish afterwards without changing this request's result
            # (an applied request does not turn into a failed one later)
            if unskipped:
                return 'applied', msg('msg.op.skip_undone'), []
            if task['state'] == 'done':
                before = _when(task.get('finished')) <= _when(op['taken_at'])
                return 'failed', msg('msg.op.skip_done_before') if before else msg('msg.op.skip_done_running'), []
            return 'accepted', msg('msg.op.skip_pending_running'), []
        return 'applied', msg('msg.op.taken'), []

    def confirm_local(self):
        """Append a confirmation record for the requests on this machine's workers that are not confirmed yet. Returns
        the IDs of the requests recorded."""
        results, runners, done = self.results(), self.q.runners(), []
        for op in self.accepted():
            if op['handler'] != 'engine' or op['kind'] not in FLEET_KINDS | WORKER_KINDS:
                continue
            if self.host in self.confirmers(op, runners) and not any(r.get('host') == self.host for r in results.get(op['id'], [])):
                problem = self._cannot_run(op) if op['kind'] == 'worker.add' else ''
                if problem:
                    if self.record(op['id'], 'failed', problem):
                        done.append(op['id'])
                elif self.record(op['id'], 'applied', msg('msg.op.confirmed_on', host=self.host)):
                    done.append(op['id'])
        return done

    def sync(self, docs):
        """Accept requests and return the state of each, plus those still waiting for the agent."""
        outcomes = self.take([d for d in docs if isinstance(d, dict) and isinstance(d.get('data') or {}, dict)])
        rows = {r['id']: r for r in self.rows()}
        result, agent = [], []
        for outcome in outcomes:
            if 'rejected' in outcome:
                result.append({'id': outcome['id'], 'state': 'rejected', 'result': outcome['rejected']})
                continue
            row = rows[outcome['id']]
            result.append({'id': row['id'], 'state': row['state'], 'result': row['result']} | ({'known': True} if outcome.get('known') else {}))
            if row['handler'] == 'agent' and row['state'] == 'accepted':
                agent.append({k: row[k] for k in ('id', 'kind', 'target', 'text', 'by', 'at')})
        return {'outcomes': result, 'agent': agent}
