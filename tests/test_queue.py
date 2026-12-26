"""The queue: claims, states and completion on the coordination ledger, and the copy to the output folder."""
import json
import time

import pytest
import yaml

from helpers import job, make, other_host, queue, setup_env, write_def, dispatcher
from agent_fleet import places, shellvalues
from agent_fleet.i18n import msg


def tasks(*items):
    return {'list': [i if isinstance(i, dict) else {'id': i} for i in items]}


def test_start_freezes_definition_and_prompt(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks({'id': 'a', 'vars': {'name': 'item'}}), prompt='{task_id} {name} {in_dir} {"preserved": 1}')
    task = q.next('r1')
    assert task['attempt'] == 1 and task['state'] == 'running'
    assert q.render(task, q.template).startswith('a item ')
    assert q.render(task, q.template).endswith('{"preserved": 1}')
    # after the job definition folder is deleted, another machine runs from the frozen definition in the ledger alone
    (tmp_path / 'shared/defs/test/job.yaml').unlink()
    assert other_host(q, 'host2').definitions[0]['id'] == 'a'


@pytest.mark.parametrize('change', [
    {'tasks': tasks('../escape')},
    {'tasks': tasks('a', 'a')},
    {'tasks': tasks({'id': 'a', 'weight': 0})},
    {'tasks': tasks({'id': 'a', 'after': ['missing']})},
    {'tasks': tasks({'id': 'a', 'after': ['b']}, {'id': 'b', 'after': ['a']})},
    {'runners': [{'name': 'r', 'host': 'host1', 'engine': 'unknown'}]},   # an engine this machine does not know, for its own worker
    {'runners': [{'name': 'r', 'host': 'h', 'engine': 'no good'}]},
    {'runners': [{'name': 'r', 'host': 'h', 'engine': 'claude', 'account': 'token-a'}]},   # a token account belongs to the sidecar engine
    {'parallel': {'max_total': 0}},
    {'assignment': {'mode': 'claim'}},
    {'tasks': tasks({'id': 'a', 'pin_runner': 'r1', 'pin_host': 'host1'})},
    {'tasks': tasks({'id': 'a', 'pin_runner': 'missing'})},
    {'limits': {'retries': 1.5}},
    {'finish': {'dry_run_env': ''}},
    {'runners': [{'name': 'r', 'host': 'h', 'engine': 'shell', 'usage_cap': 'all'}]},
    {'output': {}},
    {'output': {'dir': '/mnt/c/somewhere'}},
    {'output': {'dir': '../outside'}},
    {'output': {'dir': 'shared:projects/out', 'publish': 'copy'}},
    {'input': {'dir': '/abs/in'}},
    {'permissions': {'write': ['/abs']}},
    {'schema': 'agent-fleet.job/2'},   # a version this tool does not know
    # a job that uses after across machines puts the output folder in a synced place
    {'tasks': tasks('a', {'id': 'b', 'after': ['a']}), 'output': {'dir': '~/work/out'}},
    {'runners': [{'name': 'r1', 'host': 'host1', 'engine': 'shell', 'label': 'same'}, {'name': 'r2', 'host': 'host2', 'engine': 'shell', 'label': 'same'}]},
])
def test_validate_rejects_invalid(tmp_path, monkeypatch, change):
    with pytest.raises(job.ValidationError):
        make(tmp_path, monkeypatch, **change)


def test_local_output_is_fine_on_one_pc(tmp_path, monkeypatch):
    runners = [{'name': 'r1', 'host': 'host1', 'engine': 'shell'}]
    q = make(tmp_path, monkeypatch, runners=runners, tasks=tasks('a', {'id': 'b', 'after': ['a']}), output={'dir': '~/work/out'})
    assert q.output_dir == tmp_path / 'home/work/out'


def test_start_again_adds_a_version_only_when_changed(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    folder = tmp_path / 'shared/defs/test'
    assert dispatcher.start(folder)['changed'] is False
    config = yaml.safe_load((folder / 'job.yaml').read_text())
    config['tasks']['list'][0]['weight'] = 10
    (folder / 'job.yaml').write_text(yaml.safe_dump(config))
    result = dispatcher.start(folder)
    assert (result['changed'], result['version']) == (True, 2)
    assert queue.Queue(q.run_id, host='host1').states()[0]['weight'] == 10
    assert len(list((q.ledger.dir / 'def').glob('*.json'))) == 2


def test_dry_run_start_writes_nothing(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    folder = write_def(shared)
    result = dispatcher.start(folder, dry_run=True)
    assert result['changed'] and not (shared / 'ledger').exists()


def test_stages_after_and_sort(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks({'id': 'a', 'stage': 'first', 'weight': 3}, {'id': 'b', 'stage': 'first', 'weight': 1, 'priority': 2},
                                                {'id': 'c', 'stage': 'second', 'after': ['a']}),
             stages=['first', 'second'], order={'sort': ['priority desc', 'weight asc']}, engine_command='true')
    assert q.states()[2]['state'] == 'blocked'
    assert q.next('r1')['id'] == 'b'
    q.done('b', 'r1')
    assert q.next('r1')['id'] == 'a'
    assert q.next('r1') is None
    q.done('a', 'r1')
    assert q.next('r1')['id'] == 'c'


def test_after_waits_until_the_earlier_output_arrives(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a', {'id': 'b', 'after': ['a']}))
    task = q.next('r1')
    q.out_dir(task).mkdir(parents=True)
    (q.out_dir(task) / 'result.txt').write_text('ok')
    q.done('a', 'r1')
    done = q.task('a')
    assert done['files'][0]['path'] == 'result.txt' and done['files'][0]['size'] == 2
    assert (q.output_dir / 'a' / 'result.txt').read_text() == 'ok'
    # like a machine the sync has not reached: delete the output and the later task stays blocked
    (q.output_dir / 'a' / 'result.txt').unlink()
    remote = other_host(q, 'host2')
    assert next(t for t in remote.states() if t['id'] == 'b')['state'] == 'blocked'
    (q.output_dir / 'a' / 'result.txt').write_text('ok')
    assert remote.next('r2')['id'] == 'b'


def test_output_removed_after_it_arrived_stops_the_start(tmp_path, monkeypatch):
    """Even an output remembered as arrived is checked again just before the next task starts."""
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'first'}, {'id': 'second', 'after': ['first']}]})
    out = q.out_dir(q.next('r1'))
    out.mkdir(parents=True)
    (out / 'a.txt').write_text('x')
    q.done('first', 'r1')
    assert [t['state'] for t in q.states()] == ['done', 'pending']
    (q.output_dir / 'first/a.txt').unlink()
    assert q.next('r1') is None
    assert [t['state'] for t in q.states()] == ['done', 'blocked']


def test_pool_workers_take_distinct_tasks(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    remote = other_host(q, 'host2')
    taken = [q.next('r1')['id'], remote.next('r2')['id'], q.next('r1')['id']]
    assert sorted(taken) == ['a', 'b', 'c']
    assert remote.next('r2') is None
    assert {d['runner'] for d in q.raw_states()} == {'r1', 'r2'}


def test_pin_runner_only_that_worker_takes(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks({'id': 'a', 'pin_runner': 'r2'}, 'b'))
    assert q.next('r1')['id'] == 'b'
    assert q.next('r1') is None
    task = other_host(q, 'host2').next('r2')
    assert (task['id'], task['host']) == ('a', 'host2')


def test_pin_request_changes_who_can_take(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks({'id': 'a', 'pin_runner': 'r2'}, 'b'))
    q.pin('a', host='host1')
    row = q.task('a')
    assert (row['pin_runner'], row['pin_host']) == ('', 'host1')
    assert q.next('r1')['id'] == 'a'
    for kwargs in ({'runner': 'r1', 'host': 'host1'}, {'runner': 'missing'}, {'host': 'nowhere'}):
        with pytest.raises(ValueError):
            q.pin('b', **kwargs)
    with pytest.raises(ValueError):
        q.pin('a', host='host2')   # the pin of a running task cannot be changed


def test_pin_moves_paused_task_away_from_its_worker(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a'))
    q.next('r1')
    q.set('a', 'r1', 'paused', session='s-1')
    q.pin('a', runner='r2')
    assert q.reconcile('r1') == ['a']
    row = q.task('a')
    assert (row['state'], row['runner'], row['session']) == ('pending', '', '')
    assert q.next('r1') is None
    assert other_host(q, 'host2').next('r2')['id'] == 'a'


def test_paused_task_is_resumed_by_its_worker(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a', 'b'))
    q.next('r1')
    q.set('a', 'r1', 'paused', session='s-1')
    assert other_host(q, 'host2').next('r2')['id'] == 'b'   # another worker does not take a paused task
    task = q.next('r1')
    assert (task['id'], task['attempt'], task['session']) == ('a', 2, 's-1')


def test_settle_waits_then_head_offer_wins(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a'), assignment={'claim_settle_seconds': 100})
    assert q.next('r1') is None and q._waiting_claim
    # no offer for a task that shows a live offer of another worker
    remote = other_host(q, 'host2')
    assert remote.next('r2') is None
    assert [e['kind'] for e in q.events()] == ['claim.offer']
    q.job['assignment']['claim_settle_seconds'] = 0
    assert q.next('r1')['id'] == 'a'


def test_sync_gap_blocks_starting(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    remote = other_host(q, 'host2')
    for _ in range(3):
        remote.event('r2', msg('msg.event.usage_unreadable'))
    second = next(p for p in (q.ledger.dir / 'ev').rglob('host2_00000002_*.json'))
    second.rename(second.with_name('.hidden'))
    assert q.next('r1') is None
    assert q.conflicts() == [msg('msg.sync.gap', host='host2', count=1, first=2)]      # a message object: the page shows it in the viewer's language
    (second.with_name('.hidden')).rename(second)
    assert q.next('r1')['id'] == 'a'


def test_global_and_runner_limits(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks(*[str(i) for i in range(5)]), parallel={'max_total': 2, 'default': {'shell': 1}})
    q.next('r1')
    assert q.next('r1') is None
    remote = other_host(q, 'host2')
    assert remote.next('r2')
    assert remote.next('r2') is None


def test_other_pc_cannot_write_for_a_worker(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    q.next('r1')
    remote = other_host(q, 'host2')
    with pytest.raises(ValueError):
        remote.note('a', 'r2', 'bad')
    with pytest.raises(ValueError):
        remote.set('a', 'r1', 'paused')


def test_completion_publishes_and_records_files(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, done={'files': ['result.txt'], 'reported': True, 'command': 'test -f result.txt'})
    q.next('r1')
    q.set('a', 'r1', 'paused')
    task = q.next('r1')
    assert task['attempt'] == 2
    with pytest.raises(ValueError):
        q.done('a', 'r1')
    (q.out_dir(task)).mkdir(parents=True, exist_ok=True)
    (q.out_dir(task) / 'result.txt').write_text('ok')
    q.note('a', 'r1', 'report written', reported=True)
    assert q.import_notes('r1', ['a']) == 1
    q.done('a', 'r1', cost_usd=1)
    row = q.task('a')
    assert (row['state'], row['cost_usd']) == ('done', 1)
    assert (q.output_dir / 'a/result.txt').read_text() == 'ok'
    assert len(row['files'][0]['sha256']) == 64


def test_loser_does_not_publish(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a'))
    task = q.next('r1')                     # the offer (logical time 1) and the start (2)
    # because of sync delay another machine had started without reading the ledger (logical time 1); the earlier rank is the claimant
    remote = other_host(q, 'host2')
    remote._append('claim.start', task='a', gen=0, runner='r2', claim='remote', data={'prev': ''})
    assert q.task('a')['runner'] == 'r2'
    q.out_dir(task).mkdir(parents=True, exist_ok=True)
    (q.out_dir(task) / 'x.txt').write_text('x')
    with pytest.raises(ValueError):
        q.done('a', 'r1')
    assert not (q.output_dir / 'a').exists()
    assert q.check_lost('r1', ['a']) == ['a']   # the supervisor stops the run and appends the yield
    assert q.check_lost('r1', ['a']) == []


def test_glob_and_command_task_sources(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    (shared / 'in').mkdir()
    (shared / 'in/item.pdf').write_text('fake')
    folder = write_def(shared, input={'dir': 'shared:in'}, tasks={'glob': {'pattern': '*.pdf', 'id': '{stem}'}})
    q = queue.Queue(dispatcher.start(folder)['run_id'], host='host1')
    assert q.definitions[0]['id'] == 'item' and q.definitions[0]['vars']['path'] == 'item.pdf'
    folder = write_def(shared, place='defs/cmd', tasks={'command': "printf '%s\\n' '{\"id\":\"generated\"}'"})
    assert queue.Queue(dispatcher.start(folder)['run_id'], host='host1').definitions[0]['id'] == 'generated'


@pytest.mark.parametrize('method', ['note', 'done', 'set'])
def test_protected_fields_cannot_replace_owner(tmp_path, monkeypatch, method):
    q = make(tmp_path, monkeypatch)
    q.next('r1')
    with pytest.raises(ValueError):
        if method == 'note':
            q.note('a', 'r1', 'x', host='host2')
        elif method == 'done':
            q.done('a', 'r1', host='host2')
        else:
            q.set('a', 'r1', 'paused', host='host2')
    assert q.states()[0]['host'] == 'host1'


def test_local_directory_and_callback(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, input={'dir': 'shared:in'})
    task = q.next('r1')
    assert q.local_dir == tmp_path / 'local' / ('test-' + q.run_id.rsplit('-', 1)[-1])
    text = q.render(task, '{local_dir} {q} {runner} {in_dir} {output_dir} {out_dir}')
    assert q.run_id + ' --host host1' in text
    assert str(tmp_path / 'shared/in') in text and str(tmp_path / 'shared/projects/out') in text
    assert str(q.local_dir / 'a' / 'out') in text


def test_direct_publish_writes_to_the_output_dir(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, output={'dir': 'shared:projects/out', 'publish': 'direct'})
    task = q.next('r1')
    assert q.out_dir(task) == q.output_dir / 'a'


def test_finish_runs_once_and_guard_disables(tmp_path, monkeypatch):
    marker = tmp_path / 'finished-count'
    q = make(tmp_path, monkeypatch, finish={'command': f"printf x >> {marker}"})
    q.next('r1')
    q.done('a', 'r1')
    q.done('a', 'r1')
    assert marker.read_text() == 'x'
    q.next('r1')
    monkeypatch.setenv('AGENT_FLEET_NO_FINISH', '1')
    q.done('b', 'r1')
    assert marker.read_text() == 'x'


def test_builtin_concurrency_defaults(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, parallel={'max_total': 10})
    assert q.runner('r1')['concurrency'] == 4
    q.job['runners'][0]['engine'] = 'claude'
    assert q.runner('r1')['concurrency'] == 2


def test_many_dependencies_do_not_use_python_recursion_limit(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    config = dict(q.job)
    config['tasks'] = {'list': [{'id': f't{i}', 'after': [f't{i-1}'] if i else []} for i in range(2000)]}
    assert job.validate(config)


def test_set_cannot_bypass_start_or_job_definition(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch)
    q.next('r1')
    q.set('a', 'r1', 'paused')
    with pytest.raises(ValueError):
        q.set('a', 'r1', 'running')
    for key in ('vars', 'weight', 'priority', 'after', 'stage', 'skip', 'claim', 'gen'):
        with pytest.raises(ValueError):
            q.set('a', 'r1', **{key: 1})
    assert q.start('a', 'r1')['state'] == 'running'


def test_abandon_withdraws_offers_up_to_free_slots(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, assignment={'claim_settle_seconds': 100})
    assert q.next('r1') is None
    assert q.next('r1') is None
    offers = [e for e in q.events() if e['kind'] == 'claim.offer']
    assert len(offers) == 2   # offers in parallel up to the free count (concurrency 2)
    assert q.abandon_claims('r1') == 2
    assert all(not info['offers'] for info in q._fold()['claims'].values())


def test_dead_offer_of_other_pc_does_not_freeze_task(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks=tasks('a', 'b'), assignment={'claim_settle_seconds': 0})
    remote = other_host(q, 'host2')
    remote._append('claim.offer', task='a', gen=0, runner='r2', claim='dead', data={'prev': ''})
    # an offer seen for the first time counts as alive, so another task is taken
    assert q.next('r1')['id'] == 'b'
    q._seen()['offer/dead'] = [1, time.time() - 10000]
    assert q.next('r1')['id'] == 'a'


def test_pin_to_released_worker_is_valid_but_nobody_takes(tmp_path, monkeypatch):
    runners = [{'name': 'r1', 'host': 'host1', 'engine': 'shell'}, {'name': 'r2', 'host': 'host2', 'engine': 'shell', 'released': True}]
    q = make(tmp_path, monkeypatch, tasks=tasks({'id': 'a', 'pin_runner': 'r2'}, {'id': 'b', 'pin_host': 'host2'}, 'c'), runners=runners)
    assert q.next('r1')['id'] == 'c'
    assert q.next('r1') is None


def test_runner_label_and_sidecar_token_change(tmp_path, monkeypatch):
    runners = [{'name': 'r1', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-a', 'label': '\u5171\u7528A'},
               {'name': 'r2', 'host': 'host2', 'engine': 'claude', 'account': 'login'},
               {'name': 'r3', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-c', 'released': True}]
    q = make(tmp_path, monkeypatch, runners=runners)
    q.set_runner('r1', label='\u5171\u7528B', account='token-b')
    again = other_host(q, 'host2')
    item = again.runner('r1', check_host=False)
    assert (item['label'], item['account']) == ('\u5171\u7528B', 'token-b')
    with pytest.raises(ValueError):
        again.set_runner('r2', account='token-x')        # not a sidecar worker
    for name, kwargs in (('r2', {'label': '\u5171\u7528B'}), ('r2', {'label': 'r1'}), ('r1', {'account': 'login'}), ('r1', {}), ('r3', {'label': '\u7d42\u4e86'})):
        with pytest.raises(ValueError):
            again.set_runner(name, **kwargs)


def test_heartbeat_marks_worker_alive_and_stale(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, assignment={'claim_settle_seconds': 0, 'claim_lease_seconds': 900})
    remote = other_host(q, 'host2')
    remote.next('r2')
    remote.ledger.heartbeat('r2', {'alive': True})
    row = q.task('a')
    assert not q.stale(row)   # a heartbeat seen for the first time counts as running
    q._seen()['hb/host2/r2'][1] = time.time() - 10000
    assert q.stale(row)
    remote.ledger.heartbeat('r2', {'alive': True})
    assert not q.stale(row)


def test_place_variables_inside_task_vars(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'input': '{in_dir}/a.csv and {output_dir}/b/r.md'}}]}, input={'dir': 'shared:projects/in'})
    text = q.render('a', '{input}')
    assert text == f"{tmp_path / 'shared/projects/in'}/a.csv and {tmp_path / 'shared/projects/out'}/b/r.md"


def test_list_values_become_lines_in_prompts_and_quoted_words_in_commands(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'input': ['{in_dir}/a 1.csv', 'b.md'], 'name': 'x'}}]}, input={'dir': 'shared:projects/in'})
    first = f"{tmp_path / 'shared/projects/in'}/a 1.csv"
    assert q.render('a', 'Input:\n  - {input}\nEnd') == f'Input:\n  - {first}\n  - b.md\nEnd'
    assert q.render('a', '{name} reads {input} {"k": 1}') == f'x reads {first}, b.md {{"k": 1}}'
    text, env = shellvalues.command('cat {input}', q.values(q.task('a')))
    assert text == 'cat "${AGENT_FLEET_VALUE_0_input}" "${AGENT_FLEET_VALUE_1_input}"' and list(env.values()) == [first, 'b.md']
    (tmp_path / 'other').mkdir()
    with pytest.raises(ValueError, match='a list in task.vars'):
        make(tmp_path / 'other', monkeypatch, tasks={'list': [{'id': 'a', 'vars': {'input': [['x']]}}]})


@pytest.mark.parametrize('name', ['file-check', 'document-summary', 'staged-documents'])
def test_examples_pass_validation(tmp_path, monkeypatch, name):
    from helpers import SOURCE
    shared = setup_env(tmp_path, monkeypatch)
    folder = SOURCE / 'examples' / name
    config = yaml.safe_load((folder / 'job.yaml').read_text(encoding='utf-8'))
    source = places.resolve(config['input']['dir'])
    source.mkdir(parents=True)
    (source / 'guide.md').write_text('# example')
    loaded, definitions = job.load(folder)
    assert loaded['schema'] == 'agent-fleet.job/1' and definitions

