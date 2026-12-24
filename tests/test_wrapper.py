"""A wrapper skill end to end: two wrappers are registered by name, a job is made from the first one's template, shell
workers run it, and only the first wrapper's additions are on that run."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from helpers import SCRIPTS, write_config
from agent_fleet import dispatcher, files, status
from agent_fleet.queue import Queue

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """Call the command in another process, in a temporary configuration; workers are detached processes."""
    shared = tmp_path / 'shared'
    shared.mkdir()
    write_config(tmp_path / '.fleet-config' / 'config.yaml', host='host-a', roots={'shared': str(shared)}, ledger='shared:ledger',
                 work_dir=str(tmp_path / 'local'))
    for name, value in (('READ_SECONDS', '0'), ('USAGE_PROBE', 'off'), ('PAGE_SCAN_MODE', 'off'), ('SPAWN', 'direct')):
        monkeypatch.setenv('AGENT_FLEET_' + name, value)

    def call(*args):
        done = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'agent-fleet'), *args], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    yield call
    call('stop', '--all')   # ends a worker that a failed test left behind


def test_a_wrapper_from_registration_to_a_finished_run(tmp_path, fleet):
    skills = tmp_path / 'skills'
    for name in ('translate', 'summarize'):   # the other one first: its opener would win if scoping failed
        shutil.copytree(FIXTURES / f'{name}-docs', skills / name)
        fleet('plugins', 'add', '--name', f'{name}-docs', str(skills / name / 'fleet'))
    listed = fleet('plugins', 'list', '--json')
    assert {r['name'] for r in listed['templates']} >= {'summarize-docs'}

    job = tmp_path / 'jobs' / 'summaries'
    fleet('new', 'summarize-docs', str(job))
    data = yaml.safe_load((job / 'job.yaml').read_text(encoding='utf-8'))
    data['assignment'] = {'claim_settle_seconds': 0}
    (job / 'job.yaml').write_text(yaml.safe_dump(data), encoding='utf-8')
    source = tmp_path / 'shared' / 'summarize' / 'in'
    source.mkdir(parents=True)
    for name in ('guide', 'notes'):
        (source / f'{name}.md').write_text(f'# {name}\nbody\n', encoding='utf-8')

    run_id = fleet('start', str(job), '--go')['run_id']
    milestones = tmp_path / '.fleet-state' / 'summarize-docs-milestones.jsonl'
    end = time.monotonic() + 20
    while True:
        fleet('tend', run_id)
        found = fleet('run', run_id, 'status', '--json')
        if found['totals']['done'] == 2 and milestones.exists():
            break
        assert time.monotonic() < end, found['totals']
        time.sleep(0.2)
    assert (tmp_path / 'shared' / 'summarize' / 'out' / 'sum-guide' / 'summary.md').read_text() == '# guide\n'

    q = Queue(run_id, host='host-a')
    public = status.public_status(dispatcher.snapshot_data(run_id, q)[1])
    ui = public['ui_items']
    assert [(d['id'], d['label']) for d in ui['defs']] == [
        ('document', {'t': 'x.summarize-docs.document', 'a': {}}), ('summarized', {'t': 'x.summarize-docs.summarized', 'a': {}})]
    assert [(t['id'], t['label']['t']) for t in ui['tabs']] == [('quality', 'x.summarize-docs.tab')]
    assert [b['kind'] for b in ui['tabs'][0]['blocks']] == ['values', 'table', 'markdown', 'table', 'action']
    assert ui['values']['overview'] == {'summarized': 2} and ui['values']['task']['sum-guide'] == {'document': 'guide.md'}
    assert [o['id'] for o in public['job']['openers']] == ['stats']
    made = ui['values']['tab']['quality']
    assert made['notes'] == {'text': 'Each summary is checked for **length** and sources.'}
    assert [c['label']['t'] for c in made['rules']['columns']] == ['x.summarize-docs.rule', 'x.summarize-docs.limit']
    assert made['rules']['rows'] == [['lines', 40]]
    packs = public['i18n']['packs']
    assert packs['en']['messages']['x.summarize-docs.tab'] == 'Quality' and 'x.summarize-docs.tab' in packs['ja']['messages']

    opened = files.read(q, 'out:sum-guide/size.stats')
    assert opened['via'] == 'stats' and opened['text'].split() == ['lines', '2']

    records = [json.loads(line) for line in milestones.read_text(encoding='utf-8').splitlines()]
    assert {r['kind'] for r in records} == {'work_completed'} and {r['run_id'] for r in records} == {run_id}
    # the other wrapper has left nothing on this run (its language pack is machine-wide, as language packs are)
    assert not (tmp_path / '.fleet-state' / 'translate-docs-milestones.jsonl').exists()
    assert 'translate' not in json.dumps([ui, public['job']['openers']])
