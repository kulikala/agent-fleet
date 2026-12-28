"""The entry point of one run. It reads the coordination ledger and, on top of the folded state, appends task claims and
state changes as events.

There is no state file: the current state is computed each time by folding the ledger events (fold.py).
Records of this machine only (when it saw the heartbeats and offers of other machines, the notes that runs wrote) are kept
in this machine's work folder.
"""
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from . import engines as engines_module
from . import fold as fold_module
from .templates import fill  # noqa: F401  (other modules take it from here)
from . import job as job_module
from . import ledger as ledger_module
from . import config, i18n, names, places
from . import ops as ops_module
from .i18n import msg, t

STATES = {'pending', 'running', 'paused', 'failed', 'done', 'skipped'}
TERMINAL = {'done', 'skipped'}
FIXED_FIELDS = {'id', 'state', 'runner', 'host', 'pin_runner', 'pin_host', 'history', 'attempt', 'started', 'finished', 'vars',
                'weight', 'priority', 'after', 'stage', 'skip', 'claim', 'gen', 'files', 'origin', 'rerun_op'}


class Refused(ValueError):
    """A refusal that may be written into the ledger: `message` is a message object, str() is its text on this machine."""

    def __init__(self, message):
        super().__init__(i18n.render(message))
        self.message = message


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def resolve_run(value):
    """The run ID, from a run ID or from a job definition folder (one that has job.yaml)."""
    text = str(value)
    path = Path(os.path.expanduser(text))
    if (path / 'job.yaml').is_file():
        _, job = job_module.read(path)
        return job_module.run_id_for(path, job)
    return text


class Queue:
    def __init__(self, run, host=None, root=None):
        self.run_id = resolve_run(run)
        self.host = host or os.environ.get(names.env('HOST')) or ''
        if not job_module.usable_id(self.host):
            raise ValueError(t('cli.queue.bad_host'))
        self.ledger = ledger_module.Ledger(self.run_id, self.host, root=root)
        definition = self.ledger.read_def()
        if definition is None:
            raise ValueError(t('cli.queue.no_run', run=self.run_id))
        self.definition = definition
        self.version = definition.get('version', 1)
        self.job = definition['job']
        self.base_definitions = definition['tasks']
        self.template = definition.get('template', '')
        self._job_runners = list(self.job['runners'])
        base = self.job.get('local_dir', self.job['name'])
        self.local_dir = config.work_dir() / f'{base}-{self.run_id.rsplit("-", 1)[-1]}'
        self.key = self.run_id
        output = self.job['output']
        self.output_dir = places.resolve(output['dir'])
        self.publish = output.get('publish', 'on_done')
        self.in_dir = places.resolve(self.job['input']['dir']) if self.job.get('input', {}).get('dir') else None
        self.overlay_ttl = float(os.environ.get('AGENT_FLEET_READ_SECONDS', '10'))
        self._read_at = None
        self._folder, self._folded = None, 0       # the folder and the number of events given to it
        self._rows, self._rows_revision = None, -1  # rows with readiness judged, and the revision of the fold they came from
        self._arrived, self._not_arrived = set(), set()
        self._seen_cache, self._seen_dirty = None, False
        self._waiting_claim = False
        self.lost = []
        self.needed_versions = {}    # what versions.needed found for this definition

    # ---- reading ----

    def refresh(self, force=False):
        """Read the ledger again, at most once per overlay_ttl seconds (events appended here are applied at once)."""
        if force or self._read_at is None or time.monotonic() - self._read_at > self.overlay_ttl:
            self.ledger.update()
            self._read_at = time.monotonic()
            if self._not_arrived:   # look again for outputs that had not arrived each time the ledger is re-read
                self._not_arrived, self._rows = set(), None
            newer = self.ledger.read_def()
            if newer:
                self.version = max(self.version, newer.get('version', 1))   # the supervisor restarts when it sees the version change
        return self

    def forget_overlay(self):
        self._read_at = None

    def _fold(self):
        """The current state folded from the ledger (the form of fold.Folder.state). Only events added since the last fold are recomputed."""
        self.refresh()
        names = [r['name'] for r in self._job_runners]
        if self._folder is None or self._folder.names != names:
            self._folder, self._folded, self._rows = fold_module.Folder(self.base_definitions, names), 0, None
        log = self.ledger.log
        if self._folded < len(log):
            self._folder.add(log[self._folded:])
            self._folded = len(log)
        state = self._folder.state()
        self.job['runners'] = self._job_runners + list(self._folder.added.values())
        return state

    @property
    def definitions(self):
        """The tasks of the job definition plus those added by re-run requests (derived from accepted requests; no new file in the ledger)."""
        self._fold()
        return self._folder.definitions

    def overlay(self):
        return dict(self._fold()['overlay'], bad=[])

    def language(self):
        """The language the page of this run starts in: set by a request, else by the job definition, else ''."""
        return next(iter(self.languages()), '')

    def languages(self):
        """The languages asked for, first choice first: the one set by a request, then the one of the job definition."""
        return [code for code in (self._fold()['overlay'].get('run', {}).get('language'), self.job.get('language')) if code]

    def events(self):
        self.refresh()
        return self.ledger.events()

    def task_events(self, task_id):
        """The claim and state events of one task."""
        self._fold()
        return list(self._folder.by_task.get(task_id, []))

    def gaps(self):
        self.refresh()
        return self.ledger.gaps()

    def validate(self):
        return job_module.validate(self.job, self.base_definitions)

    def runners(self):
        self._fold()
        return [self.runner(r['name'], check_host=False) for r in list(self.job['runners'])]

    def runner(self, name, check_host=True):
        state = self._fold()
        for item in self.job['runners']:
            if item['name'] == name:
                if check_host and item['host'] != self.host:
                    raise ValueError(t('cli.queue.other_host', runner=name, host=item['host']))
                result = dict(item)
                result.update(state['overlay']['runners'].get(name, {}))
                result.setdefault('concurrency', self.job.get('parallel', {}).get('default', {}).get(result['engine'], engines_module.default_concurrency(self, result)))
                return result
        raise ValueError(t('cli.queue.no_worker', runner=name))

    def raw_states(self):
        state = self._fold()
        return [dict(state['tasks'][d['id']]) for d in self._folder.definitions]

    def arrived(self, task):
        """Has the output of a done task reached the output folder of this machine (judged by the file list and sizes in the completion record)?"""
        for item in task.get('files') or []:
            try:
                if (self.output_dir / task['id'] / item.get('path', '')).stat().st_size != item.get('size'):
                    return False
            except OSError:
                return False
        return True

    @staticmethod
    def _files_key(task):
        return task['id'], tuple((f.get('path', ''), f.get('size')) for f in task.get('files') or [])

    def _check_arrivals(self, tasks):
        """Check and remember whether outputs of done tasks have arrived. Arrived ones are not checked again; the others are checked each time the ledger is re-read."""
        todo = {key: t for t in tasks if (key := self._files_key(t)) not in self._arrived and key not in self._not_arrived}
        for key, ok in zip(todo, ledger_module.parallel(self.arrived, list(todo.values()))):
            (self._arrived if ok else self._not_arrived).add(key)

    def inputs_arrived(self, task):
        """Are the outputs of the prerequisite tasks in this machine's output folder now? Checked just before starting, without using remembered results."""
        tasks = self._fold()['tasks']
        for before in (tasks[a] for a in task.get('after', [])):
            if not self.arrived(before):
                self._arrived.discard(self._files_key(before))
                self._rows = None
                return False
        return True

    def view(self):
        """The same rows as states. They are reused by later calls, so the caller must not change them."""
        state = self._fold()
        if self._rows is not None and self._rows_revision == self._folder.revision:
            return self._rows
        tasks, stages = state['tasks'], self.job.get('stages', [])
        rows = [tasks[d['id']] for d in self._folder.definitions]
        position = {name: i for i, name in enumerate(stages)}
        stage = lambda row: position[row.get('stage') or stages[0]] if stages else 0
        # all earlier stages are finished = up to the first stage that has an unfinished task
        reached = min((stage(r) for r in rows if r['state'] not in TERMINAL), default=0)
        waiting = [r for r in rows if r['state'] in {'pending', 'paused'}]
        ready = [r for r in waiting if stage(r) <= reached and all(tasks[a]['state'] == 'done' for a in r.get('after', []))]
        before = {a for r in ready for a in r.get('after', [])}
        self._check_arrivals([tasks[a] for a in before])
        missing = {a for a in before if self._files_key(tasks[a]) in self._not_arrived}
        blocked = {r['id'] for r in waiting} - {r['id'] for r in ready if missing.isdisjoint(r.get('after', []))}
        self._rows = [dict(r, blocked_from=r['state'], state='blocked') if r['id'] in blocked else r for r in rows]
        self._rows_revision = self._folder.revision
        return self._rows

    def states(self):
        return [dict(row) for row in self.view()]

    def task(self, task_id):
        state = self._fold()
        if task_id not in state['tasks']:
            raise ValueError(t('cli.queue.no_task', task=task_id))
        return dict(state['tasks'][task_id])

    def conflicts(self):
        """Reasons to hold back claiming: sync gaps (events of another machine have arrived only in part)."""
        return [msg('msg.sync.gap', host=host, count=len(seqs), first=seqs[0]) for host, seqs in sorted(self.gaps().items())]

    # ---- places ----

    def out_dir(self, task):
        """Where the task writes. on_done: this machine's work folder (copied to the output folder on completion); direct: the output folder."""
        if self.publish == 'direct':
            return self.output_dir / task['id']
        gen = task.get('gen', 0)
        return self.local_dir / task['id'] / ('out' if not gen else f'out-g{gen}')

    @staticmethod
    def entry():
        """The command that workers and their engines call: the launcher in the state folder."""
        from . import shim
        return shim.ensure()

    def work_dir(self, task):
        """The engine's working directory for a task: a folder of this machine only, below the work folder. A synced
        folder is never the working directory, so that agent settings placed there (.claude/, CLAUDE.md, AGENTS.md)
        are not read as the worker's own."""
        return self.local_dir / task['id'] / 'cwd'

    def values(self, task):
        fixed = dict(task_id=task['id'], gen=task.get('gen', 0), runner=task.get('runner', ''),
                     in_dir=str(self.in_dir or ''), out_dir=str(self.out_dir(task)), output_dir=str(self.output_dir),
                     local_dir=str(self.local_dir), q=shlex.join([str(self.entry()), 'run', self.run_id, '--host', self.host]))
        # place variables inside task vars ({in_dir}, {output_dir} and so on) also become paths of this machine.
        # The values of a glob are file names: braces in them belong to the name
        place = (lambda value: value) if 'glob' in self.job.get('tasks', {}) else lambda value: fill(value, fixed) if isinstance(value, str) else [place(x) for x in value] if isinstance(value, list) else value
        values = {key: place(value) for key, value in (task.get('vars') or {}).items()}
        values.update(fixed)
        return values

    def render(self, task, text):
        if isinstance(task, str):
            task = self.task(task)
        return fill(text, self.values(task))

    # ---- writing ----

    def _append(self, kind, task='', gen=0, runner='', claim='', data=None):
        # the next fold (_fold) takes it from the ledger log and applies it
        return self.ledger.append(kind, task=task, gen=gen, runner=runner, claim=claim, data=data)

    def event(self, runner, what, task='', text=''):
        """An event of a worker. The start and end of the supervisor are worker.up and worker.down; everything else is a
        task.note (on the task, if there is one). `what` is a code or a message object; `text` is the detail."""
        data = {'what': what} | ({'text': text} if text else {})
        if what == 'worker.started':
            return self._append('worker.up', runner=runner, data=data)
        if what == 'worker.stopped':
            return self._append('worker.down', runner=runner, data=data)
        if task:
            row = self.task(task)
            return self._append('task.note', task=task, gen=row['gen'], runner=runner, claim=row.get('claim', ''), data=data)
        return self._append('task.note', runner=runner, data=data)

    # ---- liveness, and when this machine saw things ----

    def _seen(self):
        if self._seen_cache is None:
            try:
                self._seen_cache = read_json(self.local_dir / f'seen_{self.host}.json')
            except (OSError, ValueError):
                self._seen_cache = {}
        return self._seen_cache

    def save_seen(self):
        if self._seen_dirty:
            write_json(self.local_dir / f'seen_{self.host}.json', self._seen_cache)
            self._seen_dirty = False

    def _observed_age(self, key, value):
        """Seconds since this machine first saw `value` for `key`; restarts at 0 when the value changes (the other clock is not used)."""
        seen = self._seen()
        old = seen.get(key)
        if not old or old[0] != value:
            seen[key] = [value, time.time()]
            self._seen_dirty = True
            return 0
        return time.time() - old[1]

    def lease(self):
        return self.job.get('assignment', {}).get('claim_lease_seconds', 1800)

    def heartbeat_seconds(self):
        return min(300, self.lease() / 3)

    def worker_alive(self, host, runner):
        """Does the worker's supervisor keep adding heartbeats? This machine: the time of the heartbeat; another: the time since the change was seen."""
        beat = self.ledger.heartbeats().get((host, runner))
        if not beat or not (beat.get('data') or {}).get('alive', True):
            return False
        if host == self.host:
            try:
                return time.time() - dt.datetime.fromisoformat(beat['at']).timestamp() <= self.lease()
            except (KeyError, ValueError):
                return False
        return self._observed_age(f'hb/{host}/{runner}', beat.get('n')) <= self.lease()

    def stale(self, task):
        """Still running, but the heartbeat of its worker has stopped (the machine has probably stopped)."""
        if task.get('state') != 'running' or not task.get('runner'):
            return False
        return not self.worker_alive(task.get('host', ''), task['runner'])

    def _offer_live(self, event):
        """Is the offer still alive? The offer of a worker that stopped after offering must not block the task for long."""
        settle = self.job.get('assignment', {}).get('claim_settle_seconds', 180)
        limit = max(3 * settle, 600)
        if event['host'] == self.host:
            try:
                return time.time() - dt.datetime.fromisoformat(event['at']).timestamp() <= limit
            except ValueError:
                return False
        return self._observed_age(f'offer/{event["claim"]}', 1) <= limit

    # ---- claiming ----

    def _free(self, runner):
        """How many tasks this worker can start now. 0 for a stopped or released worker."""
        r = self.runner(runner)
        if r.get('released') or r.get('stopped'):
            return 0
        active = [d for d in self._fold()['tasks'].values() if d['state'] == 'running']
        return max(0, min(self.job.get('parallel', {}).get('max_total', 1) - len(active), r['concurrency'] - sum(d['runner'] == runner for d in active)))

    def allowed(self, task, runner):
        if task.get('pin_runner'):
            return task['pin_runner'] == runner
        if task.get('pin_host'):
            return task['pin_host'] == self.runner(runner, check_host=False)['host']
        return True

    def _sort(self, rows):
        rows = sorted(rows, key=lambda r: r['id'])
        for rule in reversed(self.job.get('order', {}).get('sort', ['priority desc', 'weight asc'])):
            key, direction = rule.split()
            rows.sort(key=lambda r: r[key], reverse=direction == 'desc')
        stages = self.job.get('stages', [])
        if stages:
            rows.sort(key=lambda r: stages.index(r.get('stage') or stages[0]))
        return rows

    def _spread(self, rows, runner):
        """Offer the leading tasks of equal priority (and stage) in a different order per worker, to reduce contention while waiting for sync."""
        if len(rows) < 2 or self.job.get('assignment', {}).get('claim_settle_seconds', 180) <= 0:
            return rows
        active = sum(not r.get('released') and not r.get('stopped') for r in self.runners())
        head, width = rows[0], 0
        while width < min(len(rows), max(1, active)) and (rows[width]['priority'], rows[width].get('stage')) == (head['priority'], head.get('stage')):
            width += 1
        window = sorted(rows[:width], key=lambda r: hashlib.sha256(f'{runner}|{r["id"]}'.encode()).hexdigest())
        return window + rows[width:]

    def _my_offer(self, runner, info):
        """The undecided offer of this worker in the ledger (at the position being contested now)."""
        return next((e for e in info['offers'] if e['runner'] == runner and e['host'] == self.host), None)

    def _claim(self, task, runner, open_new=True):
        """Advance a claim by one step. won: the claim is confirmed and started; waiting: offered, waiting for sync;
        no: this task is not taken.

        Append an offer (claim.offer); after claim_settle_seconds re-read the ledger and append the start (claim.start)
        only if this offer is first, nothing has started and there is no sync gap. Even if two machines start because of
        sync delay, the fold picks the same claimant on every machine."""
        info = self._fold()['claims'][task['id']]
        if info['running'] or info['starts']:
            return 'no'
        mine = self._my_offer(runner, info)
        if mine is None:
            # do not offer for a task that shows a live offer of another worker.
            if not open_new or any(self._offer_live(e) for e in info['offers']):
                return 'no'
            if not self.inputs_arrived(task):
                return 'no'
            mine = self._append('claim.offer', task=task['id'], gen=info['gen'], runner=runner, claim=uuid.uuid4().hex[:16], data={'prev': info['prev']})
        settle = self.job.get('assignment', {}).get('claim_settle_seconds', 180)
        try:
            age = time.time() - dt.datetime.fromisoformat(mine['at']).timestamp()
        except ValueError:
            age = settle
        if age < settle:
            self._waiting_claim = True
            return 'waiting'
        self.refresh(force=True)
        info = self._fold()['claims'][task['id']]
        withdraw = lambda: self._append('claim.withdraw', task=task['id'], gen=mine['gen'], runner=runner, claim=mine['claim'])
        if (info['running'] or info['starts'] or info['gen'] != mine['gen'] or info['prev'] != (mine.get('data') or {}).get('prev', '')
                or not self.inputs_arrived(task)):
            withdraw()
            return 'no'
        if self.gaps():
            self._waiting_claim = True   # do not start while there is a sync gap
            return 'waiting'
        live = [e for e in info['offers'] if e['claim'] == mine['claim'] or self._offer_live(e)]
        if min(live, key=fold_module.rank)['claim'] != mine['claim']:
            withdraw()
            return 'no'
        self._append('claim.start', task=task['id'], gen=mine['gen'], runner=runner, claim=mine['claim'], data={'prev': info['prev']})
        return 'won'

    def abandon_claims(self, runner):
        """Withdraw the undecided offers of this worker (at the start and end of the supervisor)."""
        count = 0
        for task_id, info in self._fold()['claims'].items():
            event = self._my_offer(runner, info)
            if event:
                self._append('claim.withdraw', task=task_id, gen=event['gen'], runner=runner, claim=event['claim'])
                count += 1
        return count

    def check_lost(self, runner, task_ids):
        """Put into self.lost the running tasks whose claim failed or moved to another generation, and append the yield
        (claim.yield). The caller stops the runs."""
        self.refresh(force=True)
        state, self.lost = self._fold(), []
        for task_id in task_ids:
            row, info = state['tasks'][task_id], state['claims'][task_id]
            for event in info['all_starts']:
                if event['runner'] != runner or event['host'] != self.host or event['claim'] in info['ended']:
                    continue
                if event['gen'] != row['gen'] or row.get('claim') != event['claim']:
                    self.lost.append(task_id)
                    self._append('claim.yield', task=task_id, gen=event['gen'], runner=runner, claim=event['claim'])
        return self.lost

    def reconcile(self, runner):
        """Return to not started the tasks paused by this worker that are now outside its pin (another worker cannot continue the session)."""
        changed = []
        for d in list(self._fold()['tasks'].values()):
            if d['state'] == 'paused' and d.get('runner') == runner and d.get('host') == self.host and not self.allowed(d, runner):
                self._append('task.released', task=d['id'], gen=d['gen'], runner=runner, claim=d['claim'], data={'memo': msg('msg.memo.unpinned')})
                changed.append(d['id'])
        return changed

    def next(self, runner, only=None):
        self.runner(runner)
        self._waiting_claim = False
        if self.conflicts():
            self._waiting_claim = True
            return None
        free = self._free(runner)
        if free <= 0:
            return None
        rows = [d for d in self.view() if d['state'] in {'pending', 'paused'} and (not only or re.search(only, d['id']))]
        allowed = [d for d in rows if self.allowed(d, runner) and (d['state'] != 'paused' or d.get('runner') == runner)]
        ids = {d['id'] for d in allowed}
        if not only:
            # withdraw own offers left on tasks that can no longer be taken (skipped, done by another, blocked, outside the pin).
            for task_id, info in self._fold()['claims'].items():
                event = self._my_offer(runner, info)
                if event and task_id not in ids:
                    self._append('claim.withdraw', task=task_id, gen=event['gen'], runner=runner, claim=event['claim'])
        claims = self._fold()['claims']
        mine = {d['id'] for d in allowed if self._my_offer(runner, claims[d['id']])}
        own = self._sort([d for d in allowed if d['state'] == 'paused'])
        other = self._spread(self._sort([d for d in allowed if d['state'] != 'paused']), runner)
        ordered = [d for d in own + other if d['id'] in mine] + [d for d in own + other if d['id'] not in mine]
        opened = 0
        try:
            for d in ordered:
                # offer in parallel up to the free count; tasks already offered for are carried to a decision even beyond it.
                if opened >= free and d['id'] not in mine:
                    break
                result = self._claim(d, runner, open_new=opened < free)
                if result == 'won':
                    return self.task(d['id'])
                if result == 'waiting':
                    opened += 1
            self._waiting_claim = self._waiting_claim or opened > 0
            return None
        finally:
            self.save_seen()

    def start(self, task_id, runner):
        task = self.next(runner, only='^' + re.escape(task_id) + '$')
        if task is None:
            raise ValueError(t('cli.queue.cannot_claim', task=task_id))
        return task

    def _owned(self, task_id, runner):
        self.runner(runner)
        d = self.task(task_id)
        if d.get('runner') != runner or d.get('host') != self.host:
            raise Refused(msg('msg.memo.not_owned', task=task_id, runner=runner))
        return d

    @staticmethod
    def _check_fields(fields):
        if set(fields) & FIXED_FIELDS:
            raise ValueError(t('cli.queue.fixed_fields'))

    @staticmethod
    def _shared(fields):
        """The values written to the ledger. Values of this machine only, such as pid, are not written."""
        return {k: v for k, v in fields.items() if k in fold_module.ROW_FIELDS and v is not None}

    # ---- notes written from inside a run ----

    def notes_dir(self, task_id):
        return self.local_dir / task_id / 'notes'

    def note(self, task_id, runner, text, **fields):
        """A progress note written from inside a run. It goes into this machine's work folder, one file each, not into the
        ledger (an agent run can write only in limited places). The supervisor copies it with import_notes."""
        self._check_fields(fields)
        d = self._owned(task_id, runner)
        item = {'at': now(), 'task': task_id, 'runner': runner, 'claim': d['claim'], 'gen': d['gen'], 'step': text, **fields}
        write_json(self.notes_dir(task_id) / f'{time.time_ns()}_{uuid.uuid4().hex[:6]}.json', item)
        return item

    def import_notes(self, runner, task_ids):
        """Move the notes left by runs into the ledger (moved files are deleted)."""
        count = 0
        for task_id in task_ids:
            folder = self.notes_dir(task_id)
            try:
                names = sorted(n for n in os.listdir(folder) if n.endswith('.json') and not n.startswith('.'))
            except OSError:
                continue
            for name in names:
                try:
                    item = read_json(folder / name)
                except (OSError, ValueError):
                    continue
                if item.get('runner') == runner:
                    extra = {k: v for k, v in item.items() if k not in {'at', 'task', 'runner', 'claim', 'gen', 'step'}}
                    data = {'step': i18n.clip(item.get('step', ''), 300)} | self._shared(extra)
                    if item.get('reported'):
                        data['reported'] = item.get('at') or now()
                    self._append('task.note', task=task_id, gen=item.get('gen', 0), runner=runner, claim=item.get('claim', ''), data=data)
                    count += 1
                (folder / name).unlink(missing_ok=True)
        return count

    def run_hook(self, task, text, cwd, timeout, check=False):
        """Run a command of the job definition (setup, finish, done.command) for a task, so that `stop` on this machine ends it."""
        from . import localstop, osdeps, shellvalues
        command, env = shellvalues.command(text, self.values(task))
        return osdeps.run_hook(command, cwd, timeout, localstop.hooks_dir(self.local_dir),
                               stop=lambda: localstop.stopped(self.run_id), check=check, env=env)

    def check_hooks(self, task):
        """Refuse a task before its engine runs when a command that follows the run could not take its values."""
        from . import shellvalues
        for section in ('done', 'finish'):
            if command := (self.job.get(section) or {}).get('command'):
                shellvalues.command(command, self.values(task))

    # ---- completion and state ----

    def complete(self, task):
        """Is the completion condition (done) met? done.files and done.command are relative to where the task writes ({out_dir})."""
        if isinstance(task, str):
            task = self.task(task)
        done = self.job.get('done', {})
        if done.get('reported') and not task.get('reported'):
            return False
        out = self.out_dir(task)
        if any(not (out / self.render(task, name)).is_file() for name in done.get('files', [])):
            return False
        command = done.get('command')
        if command:
            out.mkdir(parents=True, exist_ok=True)
            if self.run_hook(task, command, out, 120):
                return False
        return True

    def _publish(self, task):
        """Copy the output to the output folder and return the files (relative path, size, hash). With direct, only list what was written."""
        target = self.output_dir / task['id']
        source = target if self.publish == 'direct' else self.out_dir(task)
        files = []
        for path in sorted(p for p in source.rglob('*') if p.is_file() and not p.name.startswith('.')) if source.is_dir() else []:
            relative = path.relative_to(source)
            if self.publish != 'direct':
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                temp = destination.with_name(f'.{destination.name}.{uuid.uuid4().hex[:8]}.tmp')
                shutil.copy2(path, temp)
                temp.replace(destination)
            files.append({'path': str(relative), 'size': path.stat().st_size, 'sha256': file_digest(path)})
        return files

    def done(self, task_id, runner, **fields):
        """Completion: check the condition, re-read the ledger to make sure the claim is still ours and nothing else completed it, then copy the output and append the completion."""
        self._check_fields({k: v for k, v in fields.items() if k not in {'pid', 'process_identity'}})
        d = self._owned(task_id, runner)
        if d['state'] == 'done':
            return d
        if not self.complete(d):
            raise Refused(msg('msg.memo.not_complete', task=task_id))
        self.refresh(force=True)
        state = self._fold()
        row, info = state['tasks'][task_id], state['claims'][task_id]
        if row['state'] == 'done' or row.get('claim') != d['claim'] or fold_module.lost(info, d['claim']):
            self._append('claim.yield', task=task_id, gen=d['gen'], runner=runner, claim=d['claim'])
            raise Refused(msg('msg.memo.claim_taken', task=task_id))
        files = self._publish(d)
        finish = self.job.get('finish', {})
        command = finish.get('command')
        if command and finish.get('dry_run_env', 'AGENT_FLEET_NO_FINISH') not in os.environ:
            self.local_dir.mkdir(parents=True, exist_ok=True)
            self.run_hook(d, command, self.local_dir, 600, check=True)
        self._append('task.done', task=task_id, gen=d['gen'], runner=runner, claim=d['claim'], data=self._shared(fields) | {'files': files})
        return self.task(task_id)

    def set(self, task_id, runner, state=None, **fields):
        if state == 'done':
            return self.done(task_id, runner, **fields)
        if state is not None and state not in {'paused', 'failed', 'pending'}:
            raise ValueError(t('cli.queue.bad_state', state=state))
        self._check_fields({k: v for k, v in fields.items() if k not in {'pid', 'process_identity'}})
        d = self._owned(task_id, runner)
        if state is None:
            data = self._shared(fields)
            if data:
                self._append('task.note', task=task_id, gen=d['gen'], runner=runner, claim=d['claim'], data=data)
            return self.task(task_id)
        kind = {'paused': 'task.paused', 'failed': 'task.failed', 'pending': 'task.released'}[state]
        self._append(kind, task=task_id, gen=d['gen'], runner=runner, claim=d['claim'], data=self._shared(fields))
        return self.task(task_id)

    # ---- requests (from commands, not through the page) ----

    def request(self, kind, target='', args=None, text='', by=''):
        """Check and accept one request, with the same checks as a request from the page (ops.Store.take)."""
        doc = {'id': ops_module.new_id(), 'run': self.run_id, 'kind': kind, 'target': target, 'args': args or {}, 'text': text, 'by': by, 'at': now()}
        outcome = ops_module.Store(self).take([{'id': doc['id'], 'data': doc}])[0]
        if 'rejected' in outcome:
            raise ValueError(i18n.render(outcome['rejected']))
        return outcome['op']

    def pin(self, task_id, runner=None, host=None):
        return self.request('task.pin', task_id, {'runner': runner or '', 'host': host or ''})

    def set_runner(self, name, label=None, account=None):
        args = {k: v for k, v in (('label', label), ('account', account)) if v is not None}
        if not args:
            raise ValueError(t('cli.queue.set_nothing'))
        return self.request('worker.set', name, args)
