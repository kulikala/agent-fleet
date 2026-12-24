"""End-to-end test of two machines sharing one job (the shell version of example 2).

Each machine has its own copy of the shared folder (with the ledger and the output folder), and copying between them
imitates folder sync. Sync arrives late, so both machines may go for the same task at once. No agent is started.
"""
import json
import shutil

from helpers import dispatcher, fold, ops, queue, setup_env, write_def
from agent_fleet.supervisor import supervise

PIN_B = {'tr-03', 'tr-04', 'sum-03'}
SUMS = {'sum-01': ('100\n400', 500), 'sum-02': ('150\n250', 400), 'sum-03': ('400', 400), 'sum-04': ('1000\n200', 1200), 'sum-05': ('100', 100)}

JOB = {
    'name': 'sample-pair', 'title': 'Shared between two machines',
    'input': {'dir': 'shared:projects/sample/in'},
    'output': {'dir': 'shared:projects/sample/out'},
    'tasks': {'list': [
        *[{'id': f'tr-0{i}', 'vars': {'kind': 'tr', 'material': f'sentence {i}'}, **({'pin_host': 'pc-b'} if f'tr-0{i}' in PIN_B else {})} for i in range(1, 5)],
        *[{'id': t, 'vars': {'kind': 'sum', 'material': f'{t}.csv'}, **({'pin_host': 'pc-b'} if t in PIN_B else {'pin_host': 'pc-a'} if t == 'sum-04' else {})} for t in SUMS],
        {'id': 'total-01', 'vars': {'kind': 'total', 'material': ' '.join(SUMS)}, 'after': list(SUMS)}]},
    'parallel': {'max_total': 3},
    'assignment': {'claim_settle_seconds': 0},
    'done': {'files': ['result.md']},
    'runners': [{'name': 'a1', 'host': 'pc-a', 'engine': 'shell', 'concurrency': 1},
                {'name': 'a2', 'host': 'pc-a', 'engine': 'shell', 'concurrency': 1},
                {'name': 'b1', 'host': 'pc-b', 'engine': 'shell', 'concurrency': 1}],
    'engine_command': (
        "case '{kind}' in\n"
        "  sum)   awk -F, 'NR>1{{s+=$2}} END{{print s}}' '{in_dir}/{material}' > result.md ;;\n"
        "  total) for t in {material}; do cat '{output_dir}'/$t/result.md; done | awk '{{s+=$1}} END{{print s}}' > result.md ;;\n"
        "  *)     printf '%s\\n' '{material}' > result.md ;;\n"
        "esac"),
}


def use(monkeypatch, tmp_path, host):
    """Switch machine. The shared folder, ledger and work folder are all per-machine copies."""
    (tmp_path / host).mkdir(exist_ok=True)
    shared = setup_env(tmp_path / host, monkeypatch, host)
    return shared


def writer(path):
    try:
        return json.loads(path.read_text(encoding='utf-8')).get('host', '')
    except (OSError, ValueError):
        return ''


def sync(src, dst):
    """Copy files that are in the shared folder copy of src but not in dst. A ledger file is removed from dst only if the machine that wrote it deleted it."""
    for path in src.rglob('*'):
        if path.is_file() and not path.name.startswith('.'):
            target = dst / path.relative_to(src)
            if not target.exists() or (not path.is_relative_to(src / 'ledger') and target.stat().st_mtime < path.stat().st_mtime):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
    for path in list((dst / 'ledger').rglob('*.json')) if (dst / 'ledger').exists() else []:
        if not (src / path.relative_to(dst)).exists() and writer(path) == src.parent.name:
            path.unlink()


def work(monkeypatch, tmp_path, run_id, host, runners):
    use(monkeypatch, tmp_path, host)
    q = queue.Queue(run_id, host=host)
    for runner in runners:
        supervise(q, runner, poll_seconds=.005, max_cycles=30, reload_seconds=3600)
    return q


def begin(tmp_path, monkeypatch):
    """Start the job on pc-a and deliver the definition, input and ledger to the copy of pc-b."""
    va = use(monkeypatch, tmp_path, 'pc-a')
    folder = write_def(va, 'projects/sample/def', '{task_id}', **JOB)
    (va / 'projects/sample/in').mkdir(parents=True)
    for task, (rows, _) in SUMS.items():
        (va / 'projects/sample/in' / f'{task}.csv').write_text('item,amount\n' + '\n'.join(f'x,{v}' for v in rows.split('\n')) + '\n')
    run_id = dispatcher.start(folder)['run_id']
    vb = tmp_path / 'pc-b' / 'shared'
    vb.mkdir(parents=True, exist_ok=True)
    sync(va, vb)
    return run_id, va, vb


def test_two_pcs_share_one_run_through_synced_copies(tmp_path, monkeypatch):
    run_id, va, vb = begin(tmp_path, monkeypatch)

    use(monkeypatch, tmp_path, 'pc-a')
    # stop the pc-b worker from the page (pc-a accepts the request and sync delivers it to pc-b)
    ops.Store(queue.Queue(run_id, host='pc-a')).sync([{'id': 'op-stop-b1-0001', 'data': {'kind': 'worker.stop', 'target': 'b1'}}])
    sync(va, vb)
    for _ in range(4):
        work(monkeypatch, tmp_path, run_id, 'pc-a', ['a1', 'a2'])
        work(monkeypatch, tmp_path, run_id, 'pc-b', ['b1'])
        sync(va, vb), sync(vb, va)
    rows = {t['id']: t for t in queue.Queue(run_id, host='pc-a').states()}
    # tasks pinned to the stopped machine remain and pc-a took over the rest (total-01 waits for sum-03)
    assert {t for t, row in rows.items() if row['state'] != 'done'} == PIN_B | {'total-01'}
    assert rows['total-01']['state'] == 'blocked'
    assert all(rows[t]['runner'] in ('a1', 'a2') for t in rows if rows[t]['state'] == 'done')

    use(monkeypatch, tmp_path, 'pc-a')
    ops.Store(queue.Queue(run_id, host='pc-a')).sync([{'id': 'op-start-b1-0001', 'data': {'kind': 'worker.start', 'target': 'b1'}}])
    sync(va, vb)
    for _ in range(8):
        work(monkeypatch, tmp_path, run_id, 'pc-b', ['b1'])
        work(monkeypatch, tmp_path, run_id, 'pc-a', ['a1', 'a2'])
        sync(va, vb), sync(vb, va)
        if all(t['state'] == 'done' for t in queue.Queue(run_id, host='pc-a').states()):
            break
    sync(va, vb), sync(vb, va)

    views = {}
    for host, shared in (('pc-a', va), ('pc-b', vb)):
        use(monkeypatch, tmp_path, host)
        q = queue.Queue(run_id, host=host)
        views[host] = {t['id']: (t['state'], t['runner'], t['gen']) for t in q.states()}
        assert not q.gaps()
        # the outputs end up in the output folder (not written to the ledger)
        for task, (_, total) in SUMS.items():
            assert (shared / 'projects/sample/out' / task / 'result.md').read_text().strip() == str(total)
        assert (shared / 'projects/sample/out/total-01/result.md').read_text().strip() == str(sum(v for _, v in SUMS.values()))
        assert not list((shared / 'ledger').rglob('result.md'))
    # both copies fold to the same state
    assert views['pc-a'] == views['pc-b']
    assert {s for s, _, _ in views['pc-a'].values()} == {'done'}
    # tasks pinned to a machine were done only by its worker
    assert {views['pc-a'][t][1] for t in PIN_B} == {'b1'} and views['pc-a']['sum-04'][1] in ('a1', 'a2')

    events = queue.Queue(run_id, host='pc-b').events()
    state = fold.fold(queue.Queue(run_id, host='pc-b').definitions, ['a1', 'a2', 'b1'], events)
    # each task has one effective completion; a completion by a failed claimant does not change the state
    done = [e for e in events if e['kind'] == 'task.done']
    winners = {t: claims['winners'] for t, claims in state['claims'].items()}
    assert sorted({e['task'] for e in done if e['claim'] in winners[e['task']]}) == sorted(views['pc-a'])
    # total-01 was taken after all sum completions were seen
    total_start = min(e['lc'] for e in events if e['kind'] == 'claim.start' and e['task'] == 'total-01')
    assert all(e['lc'] < total_start for e in done if e['task'] in SUMS)


def test_unsynced_pcs_taking_the_same_task_settle_on_one_winner(tmp_path, monkeypatch):
    """Both machines took the same task before sync arrived. The fold picks one claimant and the other steps back."""
    run_id, va, vb = begin(tmp_path, monkeypatch)
    work(monkeypatch, tmp_path, run_id, 'pc-a', ['a1'])
    work(monkeypatch, tmp_path, run_id, 'pc-b', ['b1'])      # pc-a's events have not arrived yet
    sync(va, vb), sync(vb, va)
    events = queue.Queue(run_id, host='pc-b').events()
    both = {e['task'] for e in events if e['kind'] == 'claim.start' and e['host'] == 'pc-a'} & \
           {e['task'] for e in events if e['kind'] == 'claim.start' and e['host'] == 'pc-b'}
    assert both                                              # both machines started the same task
    for _ in range(8):
        work(monkeypatch, tmp_path, run_id, 'pc-a', ['a1', 'a2'])
        work(monkeypatch, tmp_path, run_id, 'pc-b', ['b1'])
        sync(va, vb), sync(vb, va)
    views = []
    for host in ('pc-a', 'pc-b'):
        use(monkeypatch, tmp_path, host)
        q = queue.Queue(run_id, host=host)
        views.append({t['id']: (t['state'], t['runner'], t['claim']) for t in q.states()})
    assert views[0] == views[1] and {s for s, _, _ in views[0].values()} == {'done'}
    events = queue.Queue(run_id, host='pc-b').events()
    state = fold.fold(queue.Queue(run_id, host='pc-b').definitions, ['a1', 'a2', 'b1'], events)
    for task in both:
        starts = {e['claim'] for e in events if e['kind'] == 'claim.start' and e['task'] == task}
        assert len(starts) >= 2 and len(state['claims'][task]['winners'] & starts) == 1
    assert (va / 'projects/sample/out/total-01/result.md').read_text().strip() == '2600'

