"""Setup shared by the tests: a folder that the machines share (with the ledger in it), this machine's work folder,
and a started run, all below tmp_path."""
import copy
import json
import uuid
from pathlib import Path

import yaml

from agent_fleet import dispatcher, fold, job, ledger, ops, packing, page, queue, status  # noqa: E402,F401
from agent_fleet import engines as engines_module  # noqa: E402,F401

SOURCE = Path(dispatcher.__file__).resolve().parent     # the package
SCRIPTS = SOURCE.parent                                  # what goes on sys.path
TEMPLATE = Path(__file__).resolve().parent / 'fixtures' / 'page-template.html'   # a minimal page with the two script elements

BASE_JOB = {
    'schema': 'agent-fleet.job/1', 'name': 'test',
    'tasks': {'list': [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]},
    'output': {'dir': 'shared:projects/out'},
    'runners': [{'name': 'r1', 'host': 'host1', 'engine': 'shell'}, {'name': 'r2', 'host': 'host2', 'engine': 'shell'}],
    'engine_command': 'true', 'parallel': {'max_total': 4, 'default': {'shell': 2}}, 'assignment': {'claim_settle_seconds': 0},
}


def write_config(path, **values):
    """Write a settings file. Values given as None are left out."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({k: v for k, v in values.items() if v is not None}, allow_unicode=True), encoding='utf-8')
    return path


def use_pc(tmp_path, monkeypatch, host, own=True, **settings):
    """Become the machine `host`. Every machine has the same shared root (tmp_path/shared, with the ledger in it).
    With own=True the machine has its own settings file, state folder and work folder; with own=False all machines of
    the test use the same ones (the tests that only need a second name in the ledger)."""
    shared = tmp_path / 'shared'
    shared.mkdir(exist_ok=True)
    part = host if own else ''
    config_file = tmp_path / '.fleet-config' / part / 'config.yaml'
    monkeypatch.setenv('AGENT_FLEET_CONFIG', str(config_file))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / '.fleet-state' / part))
    monkeypatch.setenv('AGENT_FLEET_HOST', host)
    monkeypatch.setenv('AGENT_FLEET_MACHINE_ID', 'machine-' + host)
    kept = yaml.safe_load(config_file.read_text(encoding='utf-8')) if config_file.exists() else {}   # what an earlier call set stays
    write_config(config_file, **({'roots': {'shared': str(shared)}, 'ledger': 'shared:ledger', 'work_dir': str(tmp_path / 'local' / part)} | kept | settings))
    return shared


def setup_env(tmp_path, monkeypatch, host='host1'):
    """Use a shared folder (tmp_path/shared) with the ledger in it (shared/ledger), and return the shared folder."""
    shared = use_pc(tmp_path, monkeypatch, host, own=False)
    monkeypatch.setenv('AGENT_FLEET_READ_SECONDS', '0')
    monkeypatch.setenv('AGENT_FLEET_USAGE_PROBE', 'off')
    monkeypatch.setenv('AGENT_FLEET_EVENTS', 'off')
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'off')
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN_MODE', 'off')   # only the tests of folder listings set it to inline
    monkeypatch.setenv('AGENT_FLEET_USAGE_REFRESH', 'inline')
    page_waits(monkeypatch)
    return shared


def page_waits(monkeypatch, **values):
    """The waiting times of the page updater. By default it leaves no gap and returns at once when there is nothing to do."""
    for name, value in ({'TICK': 0.02, 'WAIT': 0, 'GAP': 0, 'REREAD': 0} | values).items():
        monkeypatch.setenv('AGENT_FLEET_PAGE_' + name, str(value))


def idle_updater(live, slug, seconds=10000):
    """Pretend the updater has waited this many seconds with no event and no action by a person."""
    with live.editing(slug) as memory:
        memory['updater']['event_at'] -= seconds
        memory['updater']['human_at'] = 0
    path = live._file(slug, 'poke', 'at')
    if path.exists():   # a page poke made earlier is moved back by the same amount
        mark = str(int(path.read_text()) - int(seconds * 1e9))
        path.write_text(mark)
        with live.editing(slug) as memory:
            memory['updater']['poked'] = mark


TREES = ('fin', 'find', 'fout', 'foutd')   # parts of the folder listings; the page reads them apart from the status


def join_parts(found):
    """Build the public status from its parts (name -> content), the same way as lib/parts.ts of the page."""
    base, found = dict(found['base']), {n: p for n, p in found.items() if n not in TREES}
    loose, tail, count = base.pop('tasks'), base.pop('events'), base.pop('count')
    number = lambda name: int(name[1:])
    tasks = [None] * count
    for name in sorted((n for n in found if n[0] == 't'), key=number):
        for i, row in enumerate(found[name]['rows'], found[name]['from']):
            tasks[i] = row
    for i, row in loose.items():
        tasks[int(i)] = row
    events = []
    for part in [*(found[n] for n in sorted((n for n in found if n[0] == 'e'), key=number)), tail]:
        assert part['from'] == len(events)
        events += [dict(zip(('at', 'runner', 'host', 'what', 'task', 'text'), row, strict=True)) for row in part['rows']]
    assert None not in tasks
    return base | {'job': found['job'], 'tasks': tasks, 'events': events}


class Artifact:
    """A stand-in for the artifact. A database write is refused as a whole when a version does not match; assets keep their
    content by id. merge overlays nested fields, as the real one does."""

    def __init__(self):
        self.docs, self.assets, self.ok, self.started, self.sizes = {}, {}, '', False, []

    def write(self, ops):
        assert len(ops) <= 50 and len({op['path'] for op in ops}) == len(ops)
        for op in ops:
            have = self.docs.get(op['path'])
            if op.get('ifVersion') != (have[0] if have else None):
                return op['path']
        self.sizes.append(len(json.dumps(ops, ensure_ascii=False).encode()))
        for op in ops:
            version, data = self.docs.get(op['path'], (0, {}))
            if op['op'] == 'delete':
                del self.docs[op['path']]
                continue
            assert op['op'] in ('set', 'merge')
            data = copy.deepcopy(op['data']) if op['op'] == 'set' else self._merge(copy.deepcopy(data), op['data'])
            assert '__delete__' not in json.dumps(data) and len(json.dumps(data, ensure_ascii=False).encode()) < 256 * 1024
            self.docs[op['path']] = (version + 1, data)
        return ''

    def _merge(self, data, new):
        for key, value in new.items():
            if value == {'__delete__': True}:
                data.pop(key, None)
            elif isinstance(value, dict) and isinstance(data.get(key), dict):
                self._merge(data[key], value)
            else:
                data[key] = copy.deepcopy(value)
        return data

    def next(self, slug, **kw):
        out = page.next_round(slug, ok=self.ok, start=not self.started, **kw)
        self.ok, self.started = out.get('plan', ''), True
        return out

    def upload(self, out):
        """upload_asset and delete_asset. Part number -> asset id."""
        found = {}
        assert len(out.get('upload', [])) <= 25
        for item in out.get('upload', []):
            found[item['key']] = asset = uuid.uuid4().hex
            self.assets[asset] = packing.unpack(Path(item['path']).read_text())   # assets are uploaded packed
        for asset in out.get('delete', []):
            self.assets.pop(asset, None)
        return found

    def round(self, slug, requests=None):
        """One round of the updater. Returns the output of page next plus the ops written."""
        out = self.next(slug)
        assets = self.upload(out)
        if not (assets or requests or out.get('write')):
            return out | {'ops': []}
        planned = page.plan_round(slug, assets, requests)
        assert not self.write(planned['ops'])
        self.ok = planned['plan']
        return out | planned

    def apply(self, slug, requests=None):
        """Go round until there is nothing to do and return the paths of the documents written."""
        paths = []
        for _ in range(60):
            out = self.round(slug, requests)
            requests = None
            paths += [op['path'] for op in out['ops']]
            if 'stop' in out or out['why'] == ['no change; call again']:
                return paths
        raise AssertionError('the writing does not end')

    def data(self, path):
        return self.docs[path][1] if path in self.docs else None

    def status(self, run_id):
        """The status the page reads. Every asset a reference points to must still exist."""
        return join_parts({name: self.assets[asset] for name, asset in self.data('runs/' + run_id)['parts'].items()})

    def status_job(self, run_id):
        return self.status(run_id)['job']


def write_def(shared, place='defs/test', prompt='{task_id}', **updates):
    folder = shared / place
    folder.mkdir(parents=True, exist_ok=True)
    config = dict(BASE_JOB)
    config.update(updates)
    (folder / 'job.yaml').write_text(yaml.safe_dump(config, allow_unicode=True), encoding='utf-8')
    (folder / 'prompt.md').write_text(prompt, encoding='utf-8')
    return folder


def make(tmp_path, monkeypatch, host='host1', place='defs/test', **updates):
    """Start a run and return the queue of that machine."""
    shared = setup_env(tmp_path, monkeypatch, host)
    folder = write_def(shared, place, **updates)
    result = dispatcher.start(folder)
    return queue.Queue(result['run_id'], host=host)


def other_host(q, host):
    """The queue of another machine looking at the same ledger (they share one copy; test_ledger mimics sync delay)."""
    return queue.Queue(q.run_id, host=host)
