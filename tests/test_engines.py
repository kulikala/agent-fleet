"""Engines as plugins: the built-in command lines, engines added from a plugin folder, and what each machine tells the
others about its engines through the ledger."""
import json
import subprocess
import sys

import pytest
import yaml

from helpers import SCRIPTS, make, other_host, setup_env, use_pc, write_def
from agent_fleet import dispatcher, engines, i18n, job, ops, status
from agent_fleet.plugins import engines as registry
from agent_fleet.queue import Queue
from agent_fleet.supervisor import supervise

PY_ENGINE = '''
from agent_fleet.plugins.engines import Engine


class Echo(Engine):
    """Writes the prompt into the folder of the task, the way an agent would write its result."""
    name = 'echo-agent'
    label = 'Echo agent'
    fields = ({'key': 'tone', 'label': 'Tone', 'type': 'select', 'options': ['plain', 'loud'], 'required': False},)
    isolation = 'Writes only result.txt in the folder of the task.'
    default_concurrency = 3
    measures_cost = True

    def command(self, ctx):
        text = ctx.prompt.upper() if ctx.runner.get('tone') == 'loud' else ctx.prompt
        return ['/bin/sh', '-c', 'printf %s "$1" > "$2/result.txt"; echo \\'{"session_id": "echo-1", "cost_usd": 0.25}\\'', 'echo', text, ctx.values['out_dir']]

    def resume(self, ctx, session):
        return self.command(ctx) + ['--again', session]


ENGINES = [Echo()]
'''

YAML_ENGINE = {
    'name': 'line-agent', 'label': 'Line agent', 'icon': 'Bot', 'executable': 'sh',
    'command': 'sh -c \'printf %s "$1" > "$2/result.txt"; echo "Session ID: line-7"; echo finished\' line {prompt} {out_dir} {session_args} {sandbox_args}',
    'session_flag': '--session', 'sandbox_args': '--write {writable}',
    'fields': [{'key': 'model', 'label': 'Model'}],
}


def plugin_dir(tmp_path, host=''):
    return tmp_path / '.fleet-config' / host / 'plugins'


def install(tmp_path, host=''):
    folder = plugin_dir(tmp_path, host)
    (folder / 'engines').mkdir(parents=True, exist_ok=True)
    (folder / 'echo.py').write_text(PY_ENGINE, encoding='utf-8')
    (folder / 'engines' / 'line.yaml').write_text(yaml.safe_dump(YAML_ENGINE), encoding='utf-8')
    return folder


def one_worker(tmp_path, monkeypatch, engine, **more):
    return make(tmp_path, monkeypatch, name='engine-test', tasks={'list': [{'id': 'task-1'}]}, done={'files': ['result.txt']},
                runners=[{'name': 'worker', 'host': 'host1', 'engine': engine, 'usage_cap': 'none'} | more], **({'engine_command': 'true'} if engine == 'shell' else {'engine_command': None}))


# ---- the built-in engines ----

def test_the_built_in_engines_are_registered_with_what_the_page_needs():
    found = registry.all_engines()
    assert list(found) == ['claude', 'codex', 'sidecar', 'opencode', 'shell']
    assert {name: engine.default_concurrency for name, engine in found.items()} == {'claude': 2, 'codex': 1, 'sidecar': 2, 'opencode': 1, 'shell': 4}
    described = {name: engine.describe() for name, engine in found.items()}
    assert all(set(item) == {'name', 'label', 'icon', 'fields', 'isolation', 'available', 'reason', 'default_concurrency', 'reads_usage', 'measures_cost'} for item in described.values())
    assert [f['key'] for f in described['sidecar']['fields']] == ['account', 'model', 'effort'] and described['sidecar']['fields'][0]['required'] is True
    assert {name: item['icon'] for name, item in described.items()} == {'claude': 'Sparkles', 'codex': 'CodeXml', 'sidecar': 'KeyRound', 'opencode': 'CodeXml', 'shell': 'SquareTerminal'}
    assert described['shell']['fields'] == [] and described['shell']['reads_usage'] is False and described['shell']['measures_cost'] is False
    assert described['opencode']['isolation'] == {'t': 'msg.engine.opencode.isolation', 'a': {}}
    assert all(item['available'] is True and item['reason'] == '' for item in described.values())   # the stand-ins of the tests are on PATH


def test_fresh_and_resumed_command_lines_of_every_built_in_engine(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, name='engine-test', tasks={'list': [{'id': 'task-1'}]}, engine_command='echo {task_id} > "{out_dir}/x"',
             runners=[{'name': 'worker', 'host': 'host1', 'engine': 'shell'}], input={'dir': 'shared:projects/in'})
    fresh = dict(q.states()[0], attempt=1)
    again = dict(fresh, session='s-9', attempt=2)
    local, out, work = q.local_dir, str(q.out_dir(fresh)), str(q.work_dir(fresh))
    prompt = local / 'prompt.md'

    cmd = engines.command(q, {'engine': 'claude', 'model': 'opus', 'effort': 'high'}, fresh, local)
    assert cmd[:6] == ['claude', '-p', 'task-1', '--output-format', 'stream-json', '--verbose'] and '--resume' not in cmd
    assert cmd[cmd.index('--model') + 1] == 'opus' and cmd[cmd.index('--effort') + 1] == 'high' and cmd[cmd.index('--permission-mode') + 1] == 'dontAsk'
    cmd = engines.command(q, {'engine': 'claude'}, again, local)
    assert cmd[cmd.index('--resume') + 1] == 's-9' and '--model' not in cmd and cmd[2].endswith('task-1') and cmd[2] != 'task-1'   # a re-run says what came before

    cmd = engines.command(q, {'engine': 'codex', 'model': 'gpt', 'effort': 'low'}, fresh, local)
    assert cmd[:6] == ['codex', 'exec', '-C', work, '--sandbox', 'workspace-write'] and cmd[-1] == 'task-1'
    assert cmd[cmd.index('-m') + 1] == 'gpt' and 'model_reasoning_effort=low' in cmd and '--json' in cmd
    cmd = engines.command(q, {'engine': 'codex'}, again, local)
    assert cmd[:4] == ['codex', 'exec', 'resume', 's-9'] and '-C' not in cmd and 'sandbox_mode="workspace-write"' in cmd

    cmd = engines.command(q, {'engine': 'sidecar', 'account': 'token-a'}, fresh, local, prompt)
    assert cmd[0].endswith('sidecar-agent') and cmd[1:5] == ['run', '--json', '--account', 'token-a'] and cmd[-2:] == ['-f', str(prompt)]
    assert cmd[cmd.index('--cwd') + 1] == work and cmd[cmd.index('--model') + 1] == 'sonnet' and '--resume' not in cmd
    monkeypatch.setenv('SIDECAR_AGENT_HOME', str(tmp_path))
    assert '--resume' not in engines.command(q, {'engine': 'sidecar', 'account': 'token-a'}, again, local, prompt)   # a session it does not know: start over
    (tmp_path / 'usage.jsonl').write_text('broken s-9\n{"session_id": "s-9"}\n')
    cmd = engines.command(q, {'engine': 'sidecar', 'account': 'token-a', 'model': 'opus', 'effort': 'high'}, again, local, prompt)
    assert cmd[cmd.index('--resume') + 1] == 's-9' and cmd[cmd.index('--model') + 1] == 'opus' and cmd[cmd.index('--effort') + 1] == 'high'

    cmd = engines.command(q, {'engine': 'opencode', 'model': 'provider/model', 'effort': 'high'}, fresh, local)
    assert cmd == ['opencode', 'run', '--format', 'json', '--dir', work, '--model', 'provider/model', '--variant', 'high', '--', 'task-1']
    cmd = engines.command(q, {'engine': 'opencode'}, again, local)
    assert cmd[:8] == ['opencode', 'run', '--format', 'json', '--dir', work, '--session', 's-9'] and cmd[-2] == '--'

    cmd = engines.command(q, {'engine': 'shell'}, fresh, local)
    assert cmd == ['/bin/sh', '-c', 'echo "${AGENT_FLEET_VALUE_task_id}" > "${AGENT_FLEET_VALUE_out_dir}/x"']
    assert engines.environment(q, {'engine': 'shell'}, fresh, local) == {'AGENT_FLEET_VALUE_task_id': 'task-1', 'AGENT_FLEET_VALUE_out_dir': out}
    assert engines.command(q, {'engine': 'shell'}, again, local) == cmd            # a shell command has no session to continue
    assert engines.workdir(q, {'engine': 'shell'}, fresh) == out and engines.workdir(q, {'engine': 'opencode'}, fresh) == work


def test_engines_give_the_reason_of_a_failure(tmp_path):
    claude, codex, sidecar = (registry.get(name) for name in ('claude', 'codex', 'sidecar'))
    record = {'type': 'result', 'is_error': True, 'result': 'Please run /login', 'api_error_status': 401}
    assert claude.failure('{"type": "system"}\n' + json.dumps(record), 'a warning') == '401 Please run /login'
    assert claude.failure(json.dumps({'type': 'result', 'is_error': False, 'result': 'the answer'}), 'one\ntwo\n\n') == 'two'
    assert claude.failure(json.dumps({'type': 'result', 'is_error': True, 'subtype': 'error_max_turns'}), '') == 'error_max_turns'
    assert codex.failure(json.dumps({'type': 'turn.failed', 'error': {'message': 'model not found'}}), '') == 'model not found'
    assert registry.get('opencode').failure(json.dumps({'type': 'error', 'error': {'name': 'X', 'data': {'message': 'no key'}}}), '') == 'no key'
    assert claude.failure('plain words', '') == ''                                 # not taken from the output: it can be the work itself
    (tmp_path / 'attempt-1.stderr.log').write_text('login expired\n')
    final = {'status': 'error', 'run_dir': str(tmp_path), 'attempt': 1, 'result': None}
    assert sidecar.failure(json.dumps(final, indent=2), 'Usage. This run: 0 USD') == 'login expired'
    assert sidecar.failure('', 'No run with session ID x is in the usage records.\n').startswith('No run')


@pytest.mark.parametrize('text,shown', [
    ('\x1b[31mAuthorization: Bearer abc.def-1\x1b[0m', 'Authorization: Bearer ***'), ('bad key sk-ant-oat01-abcdefgh', 'bad key ***'),
    ('https://user:pw@host/a/b', 'https://***@host/a/b'), ("open 'C:\\Users\\me\\x.txt'", "open '.../x.txt'"), ('/mnt/c/Users/me/a.txt: gone', '.../a.txt: gone'),
    ('ANTHROPIC_API_KEY="abc"', 'ANTHROPIC_API_KEY="***"'), ('key ' + 'a1' * 20, 'key ***'), ('exit 1/2 and a/b/c', 'exit 1/2 and a/b/c'), ('two\nlines', 'two lines')])
def test_what_goes_to_the_ledger_has_no_secrets_or_folders(text, shown):
    assert registry.shareable(text) == shown
    assert len(registry.shareable(text + ' word' * 100)) == 200


def test_engines_read_their_own_output_and_tell_how_a_run_ended():
    opencode = registry.get('opencode')
    lines = [{'type': 'step_start', 'sessionID': 'ses_1', 'part': {}},
             {'type': 'step_finish', 'sessionID': 'ses_1', 'part': {'cost': 0.5, 'tokens': {'total': 10}}},
             {'type': 'step_finish', 'sessionID': 'ses_1', 'part': {'cost': 0.25, 'tokens': {'total': 30}}}]
    assert opencode.collect('\n'.join(map(json.dumps, lines)) + '\nnot json\n') == {'session': 'ses_1', 'cost_usd': 0.75, 'tokens': {'total': 30}}
    kinds = registry
    assert registry.get('claude').classify(1, 'Error: 401 Unauthorized', 500) == kinds.AUTH
    assert registry.get('claude').classify(1, 'You hit the usage limit', 500) == kinds.LIMIT
    assert registry.get('claude').classify(1, '{"type":"rate_limit_event"}', 5) == kinds.FAILED      # the record of a reading is not a limit
    assert registry.get('claude').classify(2, '', 5) == kinds.FATAL
    assert [registry.get('sidecar').classify(rc, '', 5) for rc in (5, 4, 3, 2, 1)] == [kinds.INTERRUPTED, kinds.AUTH, kinds.LIMIT, kinds.FATAL, kinds.FAILED]
    assert registry.get('codex').classify(1, '', 5) == kinds.QUICK and registry.get('codex').classify(1, '', 500) == kinds.FAILED
    assert registry.get('shell').cap_key({'engine': 'shell'}) is None and registry.get('shell').cap_key({'account': 'a'}) == 'shell:a'
    assert registry.get('sidecar').cap_key({'account': 'token-a'}) == 'sidecar:token-a' and registry.get('codex').cap_key({}) == 'codex:login'


def test_what_an_engine_asks_of_a_worker_is_checked_in_the_job(tmp_path, monkeypatch):
    for runner, reason in (({'engine': 'sidecar'}, 'account'), ({'engine': 'claude', 'account': 'token-a'}, 'sidecar'), ({'engine': 'shell'}, 'engine_command')):
        with pytest.raises(job.ValidationError, match=reason):
            make(tmp_path, monkeypatch, runners=[{'name': 'w', 'host': 'host1'} | runner], engine_command=None)


# ---- availability ----

def test_a_missing_program_makes_the_engine_unavailable_and_stops_this_machines_job(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    assert registry.get('codex').available() == (False, {'t': 'msg.engine.not_found', 'a': {'command': 'codex'}})
    assert registry.get('shell').available() == (True, '')
    assert registry.get('sidecar').available()[0] is False
    with pytest.raises(job.ValidationError, match='codex was not found'):
        one_worker(tmp_path, monkeypatch, 'codex')
    tool = tmp_path / 'tools' / 'my-sidecar'
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\n')
    use_pc(tmp_path, monkeypatch, 'host1', own=False, engines={'sidecar': {'executable': str(tool)}})   # the setting names the program
    assert registry.get('sidecar').available() == (True, '') and registry.get('sidecar').prefix() == [str(tool)]
    use_pc(tmp_path, monkeypatch, 'host1', own=False, engines={'sidecar': {'executable': str(tool) + '-gone'}})
    assert registry.get('sidecar').available()[0] is False


# ---- engines from a plugin folder ----

def test_a_python_engine_of_the_plugin_folder_runs_a_job_to_completion(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    folder = install(tmp_path)
    assert registry.get('echo-agent').source == str(folder / 'echo.py') and registry.get('echo-agent').default_concurrency == 3
    q = one_worker(tmp_path, monkeypatch, 'echo-agent', tone='loud')
    assert q.runner('worker')['concurrency'] == 3                               # the engine's own default
    supervise(q, 'worker', poll_seconds=.005, max_cycles=200)
    row = q.states()[0]
    assert row['state'] == 'done' and (row['session'], row['cost_usd']) == ('echo-1', 0.25)
    assert (q.output_dir / 'task-1' / 'result.txt').read_text() == 'TASK-1'       # the worker's own field reached the engine


def test_a_declared_engine_runs_a_job_to_completion(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    folder = install(tmp_path)
    engine = registry.get('line-agent')
    assert engine.source == str(folder / 'engines' / 'line.yaml') and engine.describe()['fields'] == [{'key': 'model', 'label': 'Model', 'type': 'text', 'required': False}]
    q = one_worker(tmp_path, monkeypatch, 'line-agent')
    task = dict(q.states()[0], attempt=1)
    out, local = str(q.out_dir(task)), str(q.local_dir)
    cmd = engines.command(q, q.runner('worker'), task, q.local_dir)
    assert cmd[:3] == ['sh', '-c', 'printf %s "$1" > "$2/result.txt"; echo "Session ID: line-7"; echo finished']
    assert cmd[3:] == ['line', 'task-1', out, '--write', out, local]            # no session words for a fresh run; one word per writable folder
    resumed = engines.command(q, q.runner('worker'), dict(task, session='line-7', attempt=2), q.local_dir)
    assert resumed[-5:] == ['--session', 'line-7', '--write', out, local]
    supervise(q, 'worker', poll_seconds=.005, max_cycles=200)
    row = q.states()[0]
    assert row['state'] == 'done' and row['session'] == 'line-7' and row['result'] == 'finished' and not row.get('cost_usd')   # the last line is the result
    assert (q.output_dir / 'task-1' / 'result.txt').read_text() == 'task-1'
    assert engine.classify(0, '401', 1) == registry.DONE and engine.classify(3, 'usage limit', 1) == registry.FAILED       # only the exit code counts


def test_a_resumed_attempts_prompt_file_has_the_resume_note(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    folder = plugin_dir(tmp_path)
    (folder / 'engines').mkdir(parents=True)
    (folder / 'engines' / 'reader.yaml').write_text(yaml.safe_dump({'name': 'reader', 'executable': 'sh', 'command': 'sh -c true reader {prompt_file}'}), encoding='utf-8')
    q = one_worker(tmp_path, monkeypatch, 'reader', limits={'retries': 1})   # ends without the output file, so it runs twice
    q.template = 'translate {task_id}'
    supervise(q, 'worker', poll_seconds=.005, max_cycles=200)
    first, second = (path.read_text(encoding='utf-8') for path in sorted(q.local_dir.glob('task-1/*/prompt.md')))
    assert first == 'translate task-1'
    assert 'The completion conditions are not met' in second and second.endswith('\n\n' + first)


def test_unusable_plugin_files_are_skipped_with_a_warning(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch)
    folder = install(tmp_path)
    (folder / 'broken.py').write_text('raise RuntimeError("no")\n')
    (folder / 'engines' / 'bad.yaml').write_text('name: bad name\ncommand: x\n')
    (folder / 'engines' / 'nocmd.yaml').write_text('name: nocmd\n')
    assert set(registry.all_engines()) == {'claude', 'codex', 'sidecar', 'opencode', 'shell', 'echo-agent', 'line-agent'}
    err = capsys.readouterr().err
    assert 'broken.py' in err and 'bad.yaml' in err and 'nocmd.yaml' in err
    assert not list(folder.rglob('__pycache__'))                                  # loading leaves nothing in the settings folder


def test_plugin_dirs_of_the_settings_replace_the_default_folder(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    install(tmp_path)
    assert registry.known('echo-agent')
    elsewhere = tmp_path / 'my-plugins'
    (elsewhere / 'engines').mkdir(parents=True)
    (elsewhere / 'engines' / 'other.yaml').write_text('name: other-agent\ncommand: other {prompt}\n')
    use_pc(tmp_path, monkeypatch, 'host1', own=False, plugin_dirs=[str(elsewhere)])
    assert registry.known('other-agent') and not registry.known('echo-agent')
    assert registry.get('other-agent').available() == (True, '')                  # nothing to look up when no executable is named


# ---- what each machine tells the others ----

def two_machines(tmp_path, monkeypatch, **updates):
    """pc-a knows the engines of its plugin folder, pc-b only the built-in ones. The job has a worker on each."""
    shared = setup_env(tmp_path, monkeypatch, 'pc-a')
    use_pc(tmp_path, monkeypatch, 'pc-b')
    use_pc(tmp_path, monkeypatch, 'pc-a')
    install(tmp_path, 'pc-a')
    job_def = {'name': 'two', 'tasks': {'list': [{'id': 't1'}]}, 'engine_command': 'true',
               'runners': [{'name': 'a1', 'host': 'pc-a', 'engine': 'shell'}, {'name': 'b1', 'host': 'pc-b', 'engine': 'shell'}]} | updates
    return write_def(shared, 'defs/two', **job_def)


def test_a_job_with_an_engine_of_another_machine_starts_with_a_warning(tmp_path, monkeypatch):
    folder = two_machines(tmp_path, monkeypatch, runners=[{'name': 'a1', 'host': 'pc-a', 'engine': 'echo-agent'}, {'name': 'b1', 'host': 'pc-b', 'engine': 'shell'}])
    use_pc(tmp_path, monkeypatch, 'pc-b')                                         # pc-b does not know echo-agent, and the worker is not its own
    result = dispatcher.start(folder)
    assert result['changed'] and len(result['warnings']) == 1 and 'a1' in result['warnings'][0] and 'echo-agent' in result['warnings'][0] and 'pc-a' in result['warnings'][0]
    assert Queue(result['run_id'], host='pc-b').runner('a1', check_host=False)['concurrency'] == 1   # until pc-a tells the engine's own default
    done = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'agent-fleet'), 'run', str(folder), 'validate'], capture_output=True, text=True)
    assert done.returncode == 0 and json.loads(done.stdout)['valid'] is True and 'echo-agent' in json.loads(done.stdout)['warnings'][0]
    # the same engine for a worker of this machine stops the job
    mine = write_def(tmp_path / 'shared', 'defs/mine', name='mine', tasks={'list': [{'id': 't1'}]}, runners=[{'name': 'b1', 'host': 'pc-b', 'engine': 'echo-agent'}])
    with pytest.raises(job.ValidationError, match='echo-agent'):
        dispatcher.start(mine)
    use_pc(tmp_path, monkeypatch, 'pc-a')
    assert 'warnings' not in dispatcher.start(folder)                                # on pc-a nothing is left to warn about
    dispatcher.tend_run(result['run_id'])
    assert Queue(result['run_id'], host='pc-b').runner('a1', check_host=False)['concurrency'] == 3


def test_status_lists_the_engines_of_every_machine(tmp_path, monkeypatch):
    folder = two_machines(tmp_path, monkeypatch)
    run_id = dispatcher.start(folder)['run_id']
    first = dispatcher.tend_run(run_id)
    assert first['engines_published'] is True and dispatcher.tend_run(run_id)['engines_published'] is False     # written only when it changed
    files = sorted(p.name for p in (tmp_path / 'shared/ledger/runs' / run_id / 'hosts').iterdir())
    assert files == ['pc-a_00000001.json']
    use_pc(tmp_path, monkeypatch, 'pc-b')
    monkeypatch.setenv('PATH', '/usr/bin:/bin')                                   # pc-b has none of the agent programs
    dispatcher.tend_run(run_id)
    listed = {e['name']: e for e in status.build_status(Queue(run_id, host='pc-b'))['engines']}
    assert set(listed) == {'claude', 'codex', 'sidecar', 'opencode', 'shell', 'echo-agent', 'line-agent'}
    assert all(set(e) == {'name', 'label', 'reads_usage', 'measures_cost', 'icon', 'fields', 'isolation', 'hosts'} for e in listed.values())
    assert listed['codex']['hosts'] == {'pc-a': {'available': True, 'reason': ''}, 'pc-b': {'available': False, 'reason': {'t': 'msg.engine.not_found', 'a': {'command': 'codex'}}}}
    assert listed['shell']['hosts'] == {'pc-a': {'available': True, 'reason': ''}, 'pc-b': {'available': True, 'reason': ''}}
    assert listed['echo-agent']['hosts'] == {'pc-a': {'available': True, 'reason': ''}}                      # known on pc-a only
    assert listed['echo-agent']['label'] == 'Echo agent' and listed['echo-agent']['fields'][0]['options'] == ['plain', 'loud'] and listed['echo-agent']['measures_cost'] is True
    assert listed['line-agent']['reads_usage'] is False and (listed['line-agent']['icon'], listed['echo-agent']['icon'], listed['shell']['icon']) == ('Bot', None, 'SquareTerminal')
    assert all(r['stopped'] is None for r in status.build_status(Queue(run_id, host='pc-b'))['runners'])   # never started
    # the page gets the list in the base part
    public = status.public_status(dispatcher.snapshot_data(run_id)[1])
    from agent_fleet import parts
    base = json.loads(parts.cut(public, lambda name: None)['base'])
    assert [e['name'] for e in base['engines']][:5] == ['claude', 'codex', 'sidecar', 'opencode', 'shell'] and 'i18n' not in base
    # pc-b gets a program later: its record changes, and a new file is added
    use_pc(tmp_path, monkeypatch, 'pc-b', engines={'sidecar': {'executable': '/bin/sh'}})
    assert dispatcher.tend_run(run_id)['engines_published'] is True
    assert sorted(p.name for p in (tmp_path / 'shared/ledger/runs' / run_id / 'hosts').iterdir()) == ['pc-a_00000001.json', 'pc-b_00000001.json', 'pc-b_00000002.json']
    assert {e['name']: e for e in engines.union(Queue(run_id, host='pc-a'))}['sidecar']['hosts']['pc-b'] == {'available': True, 'reason': ''}


def add(run_id, target, **args):
    q = Queue(run_id, host=dispatcher.host_name())
    doc = {'id': ops.new_id(), 'kind': 'worker.add', 'target': target, 'args': args}
    out = ops.Store(q).sync([{'id': doc['id'], 'data': doc}])['outcomes'][0]
    return out | {'result': i18n.render(out.get('result', ''))}          # the reason is a message object: read it as English


def test_adding_a_worker_is_checked_against_the_engines_of_its_machine(tmp_path, monkeypatch):
    folder = two_machines(tmp_path, monkeypatch)
    run_id = dispatcher.start(folder)['run_id']
    dispatcher.tend_run(run_id)
    use_pc(tmp_path, monkeypatch, 'pc-b')
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    dispatcher.tend_run(run_id)                                                   # both machines have told their engines
    # from pc-b: an engine nobody knows, one that only pc-a has, one that pc-b cannot run
    assert 'No machine knows' in add(run_id, 'w1', host='pc-b', engine='nothing')['result']
    assert 'pc-b does not have the engine echo-agent' in add(run_id, 'w2', host='pc-b', engine='echo-agent')['result']
    out = add(run_id, 'w3', host='pc-b', engine='codex')
    assert out['state'] == 'rejected' and 'cannot run on pc-b' in out['result'] and 'codex was not found' in out['result']
    # the engine's own fields: unknown, required, not one of the options
    assert 'does not take this field: tone' in add(run_id, 'w4', host='pc-a', engine='shell', tone='loud')['result']
    assert 'sidecar needs: account' in add(run_id, 'w5', host='pc-a', engine='sidecar')['result']
    assert 'not one of its options' in add(run_id, 'w6', host='pc-a', engine='echo-agent', tone='shrill')['result']
    assert add(run_id, 'w7', host='pc-a', engine='echo-agent', tone='loud')['state'] == 'accepted'   # pc-b accepts what pc-a published
    assert Queue(run_id, host='pc-b').runner('w7', check_host=False)['tone'] == 'loud'
    # a machine that has not told its engines yet is trusted, and makes the final check itself
    assert add(run_id, 'w8', host='pc-c', engine='codex')['state'] == 'accepted'
    use_pc(tmp_path, monkeypatch, 'pc-c')
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    dispatcher.tend_run(run_id)
    dispatcher.operate(run_id, 'worker.start', ['w8'])                             # asked to start: tend tells why it does not
    assert dispatcher.tend_run(run_id)['workers']['w8'].startswith('engine-unavailable: The command codex was not found')   # and it is not launched
    rows = {r['target']: r for r in ops.Store(Queue(run_id, host='pc-c')).rows() if r['kind'] == 'worker.add'}
    assert rows['w8']['state'] == 'failed' and rows['w8']['result'] == {'t': 'msg.op.add.unavailable', 'a': {'engine': 'codex', 'host': 'pc-c', 'reason': {'t': 'msg.engine.not_found', 'a': {'command': 'codex'}}}}
    use_pc(tmp_path, monkeypatch, 'pc-a')
    dispatcher.tend_run(run_id)
    rows = {r['target']: r for r in ops.Store(Queue(run_id, host='pc-a')).rows()}
    assert rows['w7']['state'] == 'applied'


def test_a_workers_field_values_stay_in_its_row_and_can_be_changed(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    install(tmp_path)
    q = make(tmp_path, monkeypatch, name='fields', tasks={'list': [{'id': 't1'}]}, engine_command=None,
             runners=[{'name': 'e', 'host': 'host1', 'engine': 'echo-agent', 'tone': 'plain'}, {'name': 's', 'host': 'host1', 'engine': 'sidecar', 'account': 'token-a'},
                      {'name': 'c', 'host': 'host1', 'engine': 'claude'}])
    rows = {r['name']: r for r in status.public_status(status.build_status(q))['runners']}
    assert rows['e']['tone'] == 'plain' and rows['s']['account'] == 'token-a' and 'account' not in rows['c']

    def change(target, **args):
        doc = {'id': ops.new_id(), 'kind': 'worker.set', 'target': target, 'args': args}
        return ops.Store(Queue(q.run_id, host='host1')).sync([{'id': doc['id'], 'data': doc}])['outcomes'][0]
    assert change('e', tone='loud')['state'] != 'rejected' and Queue(q.run_id, host='host1').runner('e')['tone'] == 'loud'
    assert change('s', account='token-b')['state'] != 'rejected'
    assert change('c', account='token-b')['state'] == 'rejected' and change('c', tone='loud')['state'] == 'rejected'
    assert change('e', host='pc-z')['state'] == 'rejected' and change('e', engine='shell')['state'] == 'rejected'


# ---- plugins list ----

def test_plugins_list_shows_engines_and_link_providers_with_their_source(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    folder = install(tmp_path)
    (folder / 'links.py').write_text('from agent_fleet.plugins.links import Provider\n\n\nclass Wiki(Provider):\n    name = "wiki"\n    label = "Wiki"\n\n\nLINK_PROVIDERS = [Wiki()]\n')
    bin_dir = tmp_path / 'only-these'
    bin_dir.mkdir()
    for name in ('claude', 'codex', 'opencode'):
        (bin_dir / name).write_text('#!/bin/sh\n')
        (bin_dir / name).chmod(0o755)
    env = dict(__import__('os').environ, PATH=f'{bin_dir}:/usr/bin:/bin')         # no sidecar-agent on this PATH
    done = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'agent-fleet'), 'plugins', 'list', '--json'], capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert found['folders'] == [str(folder)]
    rows = {r['name']: r for r in found['engines']}
    assert [rows[n]['available'] for n in ('claude', 'codex', 'opencode', 'sidecar', 'shell', 'echo-agent', 'line-agent')] == [True, True, True, False, True, True, True]
    assert 'sidecar-agent was not found' in rows['sidecar']['reason'] and rows['claude']['source'] == 'built-in' and rows['shell']['label'] == 'Shell command'
    assert rows['echo-agent']['source'] == str(folder / 'echo.py') and rows['line-agent']['source'] == str(folder / 'engines' / 'line.yaml')
    links = {r['name']: r for r in found['links']}
    assert list(links) == ['local', 'sharepoint', 'command', 'wiki'] and links['wiki'] == {'name': 'wiki', 'label': 'Wiki', 'source': str(folder / 'links.py')}


# ---- found by running the real programs ----

def test_claude_tells_a_usage_limit_from_a_login_error_by_the_result_record():
    """The output of a real run that hit the limit: ids in it contain "401", and the result record says 429."""
    claude = registry.get('claude')
    hook = json.dumps({'type': 'system', 'subtype': 'hook_started', 'hook_id': '2c0f4445-4699-4015-893a-46c7e4cee0b1'})
    limit = json.dumps({'type': 'result', 'is_error': True, 'api_error_status': 429, 'api_error_type': 'rate_limit_error',
                        'api_error': 'usage_limit_reached', 'result': "You've hit your 5-hour limit"})
    assert claude.classify(1, hook + '\n' + limit + '\n', 5) == registry.LIMIT
    login = json.dumps({'type': 'result', 'is_error': True, 'api_error_status': 401, 'result': 'Invalid API key'})
    assert claude.classify(1, hook + '\n' + login + '\n', 5) == registry.AUTH
    assert claude.classify(1, hook + '\n' + json.dumps({'type': 'result', 'is_error': True, 'result': 'boom'}), 500) == registry.FAILED
    # without a result record the text decides, and a number inside an id or a longer number is not a status
    assert claude.classify(1, 'id 4699-4015-893a and 14015', 500) == registry.FAILED
    assert claude.classify(1, 'HTTP 401', 500) == registry.AUTH and claude.classify(1, '"status":429,', 500) == registry.LIMIT


def test_codex_windows_are_told_apart_by_their_length(tmp_path):
    from agent_fleet.plugins.engines import codex
    folder = tmp_path / 'sessions' / '2026' / '01' / '02'
    folder.mkdir(parents=True)

    def rollout(name, **limits):
        (folder / f'rollout-{name}.jsonl').write_text(json.dumps({'timestamp': '2026-01-02T00:00:00Z', 'payload': {'rate_limits': limits}}) + '\n')
        return codex.usage(tmp_path / 'sessions', now=(folder / f'rollout-{name}.jsonl').stat().st_mtime)
    month = rollout('a', primary={'used_percent': 19.0, 'window_minutes': 43200, 'resets_at': 4102444800}, secondary=None)   # a plan with one long window
    assert month['five_hour']['pct'] is None and month['seven_day']['pct'] == 19.0
    (folder / 'rollout-a.jsonl').unlink()
    both = rollout('b', primary={'used_percent': 40, 'window_minutes': 300, 'resets_at': 4102444800}, secondary={'used_percent': 7, 'window_minutes': 10080, 'resets_at': 4102444800})
    assert (both['five_hour']['pct'], both['seven_day']['pct']) == (40, 7)
    (folder / 'rollout-b.jsonl').unlink()
    old = rollout('c', primary={'used_percent': 3, 'resets_at': 4102444800}, secondary={'used_percent': 9, 'resets_at': 4102444800})   # no length given: by position
    assert (old['five_hour']['pct'], old['seven_day']['pct']) == (3, 9)


def test_opencode_is_allowed_to_write_where_the_task_writes(tmp_path, monkeypatch):
    """opencode refuses to write outside its working directory unless its settings allow the folder."""
    setup_env(tmp_path, monkeypatch)
    q = one_worker(tmp_path, monkeypatch, 'opencode')
    task = dict(q.states()[0], attempt=1)
    monkeypatch.delenv('OPENCODE_CONFIG_CONTENT', raising=False)
    env = engines.environment(q, q.runner('worker'), task, q.local_dir)
    allowed = json.loads(env['OPENCODE_CONFIG_CONTENT'])['permission']['external_directory']
    out = str(q.out_dir(task))
    assert allowed[out] == 'allow' and allowed[out + '/**'] == 'allow' and allowed[str(q.local_dir) + '/**'] == 'allow'
    assert all(value == 'allow' for value in allowed.values()) and str(q.work_dir(task)) not in allowed
    monkeypatch.setenv('OPENCODE_CONFIG_CONTENT', json.dumps({'model': 'x/y', 'permission': {'bash': 'ask', 'external_directory': {'/elsewhere/**': 'deny'}}}))
    merged = json.loads(engines.environment(q, q.runner('worker'), task, q.local_dir)['OPENCODE_CONFIG_CONTENT'])
    assert merged['model'] == 'x/y' and merged['permission']['bash'] == 'ask'            # what the person set stays
    assert merged['permission']['external_directory'] == {'/elsewhere/**': 'deny'} | allowed
    monkeypatch.setenv('OPENCODE_CONFIG_CONTENT', 'not json')
    assert json.loads(engines.environment(q, q.runner('worker'), task, q.local_dir)['OPENCODE_CONFIG_CONTENT'])['permission']['external_directory'] == allowed
