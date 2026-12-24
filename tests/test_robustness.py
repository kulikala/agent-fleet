"""Things that must not break the tool: values JSON cannot carry, broken or unusual plugins, look-alike paths, a `ps`
that fails, and timer services that answer late."""
import json
import math
import os
import subprocess
import sys

import yaml

from helpers import make, setup_env, write_config, write_def
from agent_fleet import config, dispatcher, engines, localstop, parts, places, status, supervisor, timer, uiitems
from agent_fleet.plugins import engines as registry
from agent_fleet.plugins.engines import Context, declared
from test_dispatcher import JOB, begin, run  # noqa: F401 (run prepares the test)
from test_timer import calls  # noqa: F401 (records the calls to the timer services)


# ---- the periodic step on a machine without a timer service ----

def test_resume_right_after_stop_all_starts_the_loop_again(tmp_path, monkeypatch):
    """`stop --all` ended the loop less than five minutes ago: a recent round does not count as a running loop."""
    setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'loop')
    started = []
    monkeypatch.setattr(timer, 'start_loop', lambda: started.append(1))
    config.state_dir().mkdir(parents=True, exist_ok=True)
    timer.beat_path().touch()                                                  # what the loop's last round left
    localstop.stop(everything=True)
    assert timer.state() == 'stopped' and started == []
    localstop.resume(everything=True)
    assert timer.state() == 'not-installed'
    dispatcher.ensure_tend()
    assert started == [1]


def test_a_recent_round_still_counts_where_a_timer_service_exists(calls, monkeypatch):  # noqa: F811
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    config.state_dir().mkdir(parents=True, exist_ok=True)
    timer.beat_path().touch()
    assert timer.state() == 'running'


def test_launchd_is_asked_again_while_the_old_job_is_still_unloading(calls, monkeypatch):  # noqa: F811
    monkeypatch.setenv('AGENT_FLEET_TIMER', 'launchd')
    monkeypatch.setattr(timer.time, 'sleep', lambda seconds: None)
    asked = []

    def launchctl(*args, timeout=60):
        asked.append(args[0])
        busy = args[0] == 'bootstrap' and asked.count('bootstrap') < 3
        return subprocess.CompletedProcess(args, 5 if busy else 0, '', 'Bootstrap failed: 5: Input/output error' if busy else '')
    monkeypatch.setattr(timer, '_launchctl', launchctl)
    assert timer.install()['installed'] is True and asked == ['bootout', 'bootstrap', 'bootstrap', 'bootstrap']
    asked.clear()
    monkeypatch.setattr(timer, '_launchctl', lambda *args, timeout=60: (asked.append(args[0]), subprocess.CompletedProcess(args, 5, '', 'failed'))[1])
    out = timer.install()                                                      # it never loads: said so, after a few tries
    assert out['installed'] is False and out['output'] == 'failed' and 2 < asked.count('bootstrap') < 10


# ---- numbers that JSON cannot carry ----

def test_values_that_are_not_finite_numbers_never_reach_the_page():
    for raw in ('nan', 'inf', '-Infinity', float('nan'), float('inf')):
        assert uiitems.shape({'format': 'number'}, raw) is None and uiitems.shape({'format': 'percent'}, raw) is None
    assert uiitems.shape({'format': 'text'}, float('nan')) is None
    assert uiitems.shape({'format': 'number'}, '12') == 12 and uiitems.shape({'format': 'number'}, 1.5) == 1.5
    data = {'ui_items': {'values': {'overview': {'x': float('nan'), 'y': [float('inf'), 2.5]}}}, 'cost': -math.inf}
    for text in (status.dumps(data), status.dumps(data, indent=1), parts.dump(data)):
        assert 'NaN' not in text and 'Infinity' not in text
        assert json.loads(text, parse_constant=lambda word: 1 / 0) == {'ui_items': {'values': {'overview': {'x': None, 'y': [None, 2.5]}}}, 'cost': None}


# ---- engines declared in YAML ----

def declare(tmp_path, command, **more):
    path = tmp_path / 'engine.yaml'
    path.write_text(yaml.safe_dump({'name': 'myagent', 'executable': 'myagent', 'command': command} | more), encoding='utf-8')
    return declared.load(path)


def test_an_option_without_a_value_goes_away_with_its_flag(tmp_path):
    engine = declare(tmp_path, 'myagent run --cwd {workdir} {session_args} {sandbox_args} --model {model} --effort={effort} --json {session_args} {prompt}',
                     session_flag='--session')
    bare = Context(prompt='do it', workdir='/w', runner={}, values={})
    assert engine.command(bare) == ['myagent', 'run', '--cwd', '/w', '--json', 'do it']       # the prompt is never taken for a model
    full = Context(prompt='do it', workdir='/w', runner={'model': 'big', 'effort': 'high'}, values={})
    assert engine.command(full) == ['myagent', 'run', '--cwd', '/w', '--model', 'big', '--effort=high', '--json', 'do it']
    assert engine.resume(full, 's-1')[-4:] == ['--json', '--session', 's-1', 'do it']
    listed = declare(tmp_path, 'myagent --allow-write {writable} {prompt}')
    assert listed.command(bare) == ['myagent', 'do it']                                       # an empty list takes its option along too
    assert listed.command(Context(prompt='p', workdir='/w', runner={}, values={}, writable=['/a', '/b'])) == ['myagent', '--allow-write', '/a', '/b', 'p']


# ---- plugins ----

RAISING = '''from agent_fleet.plugins.engines import Engine


class Bad(Engine):
    name = "bad"
    executable = "sh"

    def available(self, runner=None):
        return self.no_such_attribute


ENGINES = [Bad()]
'''

WITH_DATACLASS = '''from __future__ import annotations

from dataclasses import dataclass

from agent_fleet.plugins.engines import Engine


@dataclass
class Options:
    tone: str = "plain"


class Typed(Engine):
    name = "typed"
    executable = "sh"

    def command(self, ctx):
        return ["sh", "-c", "true", Options().tone]


ENGINES = [Typed()]
'''


def test_a_plugin_engine_that_raises_does_not_stop_the_periodic_step(run, tmp_path, capsys):  # noqa: F811
    folder = config.config_dir() / 'plugins'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'bad.py').write_text(RAISING, encoding='utf-8')
    run_id = begin(write_def(tmp_path / 'shared', 'projects/p', **JOB))
    [result] = dispatcher.tend()                                               # no traceback: the run is looked at as usual
    assert result['run_id'] == run_id and 'error' not in result
    described = {item['name']: item for item in engines.local()}
    assert described['bad']['available'] is False and described['bad']['reason']['t'] == 'msg.engine.plugin_error'
    assert 'AttributeError' in described['bad']['reason']['a']['error'] and described['shell']['available'] is True
    assert 'bad.py' in capsys.readouterr().err                                 # and the person is told which file
    listed = {item['name']: item for item in status.build_status(dispatcher.open_queue(run_id))['engines']}
    assert listed['bad']['hosts']['pc-a']['available'] is False


def test_an_error_nobody_foresaw_in_one_run_leaves_the_other_runs_tended(run, tmp_path, monkeypatch):  # noqa: F811
    first = begin(write_def(tmp_path / 'shared', 'projects/one', **dict(JOB, name='one')))
    second = begin(write_def(tmp_path / 'shared', 'projects/two', **dict(JOB, name='two')))
    real = dispatcher.tend_run

    def tend_run(run_id, **more):
        if run_id == first:
            raise TypeError('unexpected')
        return real(run_id, **more)
    monkeypatch.setattr(dispatcher, 'tend_run', tend_run)
    results = {r['run_id']: r for r in dispatcher.tend() if 'run_id' in r}
    assert 'TypeError: unexpected' in results[first]['error'] and 'error' not in results[second]


def test_a_plugin_may_use_dataclasses_with_postponed_annotations(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch)
    folder = config.config_dir() / 'plugins'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'typed.py').write_text(WITH_DATACLASS, encoding='utf-8')
    engine = registry.get('typed')
    assert engine is not None and capsys.readouterr().err == ''
    assert engine.command(Context(prompt='p', workdir='/w', runner={}, values={}))[-1] == 'plain'


def test_a_ui_item_file_that_is_not_utf8_is_skipped_with_a_warning(tmp_path, monkeypatch, capsys):
    setup_env(tmp_path, monkeypatch)
    folder = config.config_dir() / 'plugins' / 'ui'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'latin.yaml').write_bytes('id: caf\u00e9\nlabel: Caf\u00e9\n'.encode('latin-1'))
    (folder / 'good.yaml').write_text(yaml.safe_dump({'id': 'reviewer', 'label': 'Reviewer', 'where': 'task', 'value': '{reviewer}'}), encoding='utf-8')
    assert [item['id'] for item in uiitems.listing()] == ['reviewer']
    assert 'latin.yaml' in capsys.readouterr().err


# ---- paths of this machine in texts ----

def test_scrub_leaves_longer_paths_and_urls_alone(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    home = str(config.home())
    write_config(tmp_path / 'config.yaml', roots={'data': '/data', 'share': '/mnt/share'})
    monkeypatch.setenv('AGENT_FLEET_CONFIG', str(tmp_path / 'config.yaml'))
    config._cache.clear()
    same = f'see https://example.com/data/report, /mnt/data/x, /backup{home}/y and https://host/mnt/share/z'
    assert places.scrub(same) == same
    text = f'/data/a "/data/b" cwd=/mnt/share/c -I{home}/include file://{home}/f PATH=/usr/bin:/data/bin ({home})'
    assert places.scrub(text) == 'data:a "data:b" cwd=share:c -I~/include file://~/f PATH=/usr/bin:data:bin (~)'
    assert json.loads(status.dumps({'memo': f'wrote /data/out, see https://example.com/data/out'})) == {'memo': 'wrote data:out, see https://example.com/data/out'}


# ---- a run taken over from the supervisor before ----

def test_an_adopted_run_is_not_over_because_ps_failed_once(monkeypatch):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        record = supervisor.identity(child.pid)
        adopted = supervisor.AdoptedProcess(record)
        monkeypatch.setattr(os, 'waitpid', lambda pid, options: (_ for _ in ()).throw(ChildProcessError()))   # not our child
        assert adopted.poll() is None
        monkeypatch.setattr(supervisor, 'identity', lambda pid: None)          # `ps` timed out; the process is still there
        assert adopted.poll() is None and adopted.poll() is None
        monkeypatch.setattr(supervisor, 'identity', lambda pid: record)
        assert adopted.poll() is None and adopted.unseen == 0
        monkeypatch.setattr(supervisor, 'identity', lambda pid: {'pid': pid, 'start': 'another process'})   # the pid was reused
        assert adopted.poll() == 0
        gone = supervisor.AdoptedProcess(record)
        monkeypatch.setattr(supervisor, 'identity', lambda pid: None)
        monkeypatch.setattr(supervisor, '_exists', lambda pid: False)          # no such process: over at once
        assert gone.poll() == 0
        stuck = supervisor.AdoptedProcess(record)
        monkeypatch.setattr(supervisor, '_exists', lambda pid: True)           # never identified again: over after the retries
        assert [stuck.poll() for _ in range(supervisor.ADOPTED_RETRIES)][-2:] == [None, 0]
    finally:
        child.kill()
        child.wait()


# ---- what this machine tells the others about its engines ----

def test_the_step_after_a_request_does_not_rewrite_the_engines_of_this_machine(run, tmp_path, monkeypatch):  # noqa: F811
    """A request is applied in the session that made it, whose PATH may lack a program the periodic step finds."""
    run_id = begin(write_def(tmp_path / 'shared', 'projects/p', **JOB))
    q = dispatcher.open_queue(run_id)
    folder = q.ledger.dir / 'hosts'
    assert dispatcher.tend_run(run_id)['engines_published'] is True
    codex = lambda: {e['name']: e for e in dispatcher.open_queue(run_id).ledger.hosts()['pc-a']['engines']}['codex']['available']
    assert codex() is True and len(list(folder.glob('pc-a_*.json'))) == 1
    with monkeypatch.context() as session:
        session.setenv('PATH', '/usr/bin:/bin')                                # codex is not on this PATH
        assert dispatcher.tend_now([run_id])[0]['run_id'] == run_id
        assert codex() is True and len(list(folder.glob('pc-a_*.json'))) == 1  # the record of the periodic step stays
        assert dispatcher.tend_run(run_id)['engines_published'] is True and codex() is False   # the periodic step itself does record a change
    for _ in range(3):                                                         # and its own older records do not pile up
        with monkeypatch.context() as session:
            session.setenv('PATH', '/usr/bin:/bin')
            dispatcher.tend_run(run_id)
        dispatcher.tend_run(run_id)
    assert len(list(folder.glob('pc-a_*.json'))) == 2 and codex() is True


def test_the_first_step_on_a_machine_records_its_engines_even_after_a_request(run, tmp_path):  # noqa: F811
    run_id = begin(write_def(tmp_path / 'shared', 'projects/p', **JOB))
    dispatcher.tend_now([run_id])
    assert dispatcher.open_queue(run_id).ledger.hosts()['pc-a']['engines']


# ---- reasons that other machines and the page read ----

def test_reasons_written_by_the_tool_stay_message_objects(tmp_path, monkeypatch):
    """What reaches the ledger or the status is shown in the reader's language, so it is never rendered here."""
    from agent_fleet import i18n
    from agent_fleet.plugins.engines import claude
    fallback = i18n.msg('msg.usage.none_returned')
    assert claude.reason('', fallback) == fallback and claude.reason('a\n  login required \n', fallback) == 'login required'
    assert i18n.join([]) is None and i18n.join(['a']) == 'a'
    assert i18n.render(i18n.join(['a', i18n.msg('msg.usage.and_more', count=2), 'c'])) == 'a, and 2 more, c'
    q = make(tmp_path, monkeypatch, name='launch', tasks={'list': [{'id': 'task-1'}]}, done={'files': ['result.txt']}, engine_command=None,
             runners=[{'name': 'worker', 'host': 'host1', 'engine': 'codex', 'usage_cap': 'none'}])
    monkeypatch.setenv('PATH', '/usr/bin:/bin')                                # codex was removed after the run was started
    supervisor.supervise(q, 'worker', poll_seconds=.005, max_cycles=20, usage_reader=lambda item: None)
    memo = q.states()[0]['memo']
    assert q.states()[0]['state'] == 'failed' and memo['t'] == 'msg.memo.launch_failed'
    assert memo['a']['reason'] == {'t': 'msg.engine.not_found', 'a': {'command': 'codex'}}
