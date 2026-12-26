"""Mistakes in a job definition or the settings that would otherwise pass unnoticed, and ordinary definitions that must not be warned about."""
import json

import pytest
import yaml

from helpers import make, setup_env, write_def
from agent_fleet import config, doctor, job, jobcheck, shellvalues
from agent_fleet.supervisor import supervise

SHELL = [{'name': 'w', 'host': 'host1', 'engine': 'shell'}]


def warned(tmp_path, monkeypatch, prompt='{task_id}', source=None, **updates):
    folder = write_def(setup_env(tmp_path, monkeypatch), prompt=prompt, **{'runners': SHELL, 'engine_command': 'true', 'parallel': {'max_total': 1}, **updates})
    if source:
        with (folder / 'job.yaml').open('a') as handle:
            handle.write(source)
    found = []
    return job.freeze(folder, 'host1', found), found


def rows(*values):
    return {'list': [{'id': f't{number}', 'vars': given} for number, given in enumerate(values)]}


@pytest.mark.parametrize('updates, expected', [
    ({'finsh': {'command': 'x'}}, 'Did you mean finish?'),
    ({'done': {'comand': 'x'}}, 'done: comand'),
    ({'limits': {'timeout': 5}}, 'Did you mean timeout_minutes?'),
    ({'runners': [SHELL[0] | {'modle': 'x'}]}, 'Did you mean model?'),
    ({'tasks': {'list': [{'id': 'a', 'aftr': ['b']}]}}, 'Did you mean after?'),
    ({'tasks': rows({'path': 'a'}), 'engine_command': 'cat {pth}'}, 'Did you mean {path}?'),
    ({'engine_command': 'touch {out}/x'}, 'Did you mean {out_dir}?'),
    ({'engine_command': 'cat "{unheard}"'}, '{unheard} is not a value'),
    ({'tasks': rows({'path': 'a', 'lang': 'x'}, {'path': 'b'}), 'prompt': None, 'engine_command': 'cat {path} {lang}'}, '(1) and stays in their text as it is: t1'),
    ({'tasks': rows({'runner': 'x'})}, 'runner is a value that the tool sets'),
    ({'tasks': rows({'資料': 'x'}), 'engine_command': 'cat {資料}'}, '資料 cannot be used'),
    ({'tasks': rows({'path': 'a', 'out': '{path}.txt'})}, '{path} inside another value'),
    ({'engine_command': 'cat {in_dir}/a'}, '{in_dir} is empty'),
    ({'engine_command': 'cat "a'}, '/bin/sh of this machine cannot read'),
    ({'tasks': {'list': []}}, 'no tasks'),
    ({'tasks': {'list': [{'id': 'A'}, {'id': 'a'}]}}, 'same folder: A, a'),
    ({'parallel': {}, 'runners': [SHELL[0], SHELL[0] | {'name': 'w2'}]}, 'only one task at a time'),
])
def test_a_likely_mistake_is_warned_about_once(tmp_path, monkeypatch, updates, expected):
    updates = {key: value for key, value in updates.items() if value is not None}
    _, found = warned(tmp_path, monkeypatch, **updates)
    assert len(found) == 1 and expected in found[0]


def test_a_key_written_twice_is_warned_about(tmp_path, monkeypatch):
    _, found = warned(tmp_path, monkeypatch, source='engine_command: "false"\n')
    assert len(found) == 1 and 'engine_command is written twice' in found[0]


@pytest.mark.parametrize('command', [
    """awk '{print}' "{path}" """, """echo '{"a": {b}}'; echo "${HOME}" "{path}" """, "python3 - {path} <<E\nprint(f'{foo}')\nE",
    "find . -exec echo {} \\;", "for x in a b; do echo $x; done"])
def test_braces_of_other_programs_and_ordinary_commands_are_not_warned_about(tmp_path, monkeypatch, command):
    _, found = warned(tmp_path, monkeypatch, tasks=rows({'path': 'a'}), engine_command=command, prompt='Answer as {"verdict": {x}} for {path}', **{'x-note': 'mine'})
    assert found == []


def test_the_shipped_examples_have_no_warning():
    from agent_fleet.plugins import extras
    for row in extras()['templates']:
        root, definition = job.read(row['path'])
        tasks = definition['tasks'].get('list') or [{'id': 'x', 'vars': {'stem': 'x', 'name': 'x.md', 'path': 'x.md'}}]
        assert jobcheck.warnings(definition, [{'vars': {}} | task for task in tasks], (root / 'prompt.md').read_text(), (root / 'job.yaml').read_text()) == []


def test_values_that_yaml_does_not_read_as_text_become_text(tmp_path, monkeypatch):
    folder = write_def(setup_env(tmp_path, monkeypatch), runners=SHELL, engine_command='true')
    text = (folder / 'job.yaml').read_text()
    data = yaml.safe_load(text) | {'tasks': {'list': [{'id': 'a', 'vars': 'HERE'}]}}
    (folder / 'job.yaml').write_text(yaml.safe_dump(data).replace('HERE', '{a: , b: true, c: 2026-01-02, d: 1.5, e: [x, null]}'))
    frozen = job.freeze(folder, 'host1')
    assert frozen['tasks'][0]['vars'] == {'a': '', 'b': 'true', 'c': '2026-01-02', 'd': 1.5, 'e': ['x', '']} and json.dumps(frozen)
    with pytest.raises(job.ValidationError, match='must be text, a number'):
        warned(tmp_path, monkeypatch, tasks=rows({'a': {'b': 1}}))


@pytest.mark.parametrize('files, glob, expected', [
    (['my file.md', 'ok.md'], {'pattern': '*.md'}, r'\(1\): my file.md'),
    (['a/x.md', 'b/x.md'], {'pattern': '**/*.md'}, 'a/x.md and b/x.md the same task id, x'),
    (['a.md'], {'pattern': '*.md', 'id': '{nope}'}, 'tasks.glob is invalid'),
    (['a.md'], {'pattern': '*.md', 'id': '{'}, 'tasks.glob is invalid'),
    (None, {'pattern': '*.md'}, 'does not exist'),
])
def test_a_glob_that_cannot_make_the_tasks_says_why(tmp_path, monkeypatch, files, glob, expected):
    folder = setup_env(tmp_path, monkeypatch) / 'in'
    for name in files or []:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text('x')
    with pytest.raises(job.ValidationError, match=expected):
        warned(tmp_path, monkeypatch, input={'dir': 'shared:in'}, tasks={'glob': glob})


def test_a_glob_leaves_hidden_files_out_and_keeps_braces_of_a_file_name(tmp_path, monkeypatch):
    folder = setup_env(tmp_path, monkeypatch) / 'in'
    folder.mkdir()
    (folder / '.DS_Store').write_text('x')
    (folder / 'a{in_dir}.md').write_text('x')
    q = make(tmp_path, monkeypatch, input={'dir': 'shared:in'}, tasks={'glob': {'pattern': '*', 'id': 'one'}}, runners=SHELL, engine_command='cat "{in_dir}/{path}"')
    assert [task['id'] for task in q.states()] == ['one'] and q.values(q.task('one'))['path'] == 'a{in_dir}.md'


@pytest.mark.parametrize('command, expected', [('echo oops >&2; exit 3', '3: oops'), ('echo; echo hello', 'line 2 .*hello')])
def test_a_command_that_cannot_make_the_tasks_says_why(tmp_path, monkeypatch, command, expected):
    with pytest.raises(job.ValidationError, match=expected):
        warned(tmp_path, monkeypatch, tasks={'command': command})


def test_a_file_name_that_is_not_utf8_stops_the_job_with_its_task(tmp_path, monkeypatch):
    with pytest.raises(job.ValidationError, match=r'path of task a is not UTF-8.*udce9'):
        warned(tmp_path, monkeypatch, tasks={'command': 'echo \'{"id": "a", "vars": {"path": "caf\\\\udce9.md"}}\''})


def test_a_task_whose_completion_command_cannot_take_its_values_fails_before_its_engine_runs(tmp_path, monkeypatch):
    # a run that an older version started was not checked at the start
    monkeypatch.setattr(shellvalues, 'check', lambda *a: None)
    q = make(tmp_path, monkeypatch, tasks=rows({'path': 'a (1).md'}), runners=SHELL, engine_command='touch "{output_dir}/ran"',
             done={'command': 'sh -c "test -n {path}"'}, assignment={'claim_settle_seconds': 0})
    q.output_dir.mkdir(parents=True, exist_ok=True)
    supervise(q, 'w', poll_seconds=.005, max_cycles=50)
    assert q.task('t0')['state'] == 'failed' and not (q.output_dir / 'ran').exists()


def test_a_worker_goes_on_when_the_results_cannot_be_written(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, tasks={'list': [{'id': 'a'}, {'id': 'b'}]}, runners=SHELL, engine_command='echo x > r.txt',
             limits={'retries': 0}, assignment={'claim_settle_seconds': 0}, order={'sort': ['id asc']})
    q.output_dir.mkdir(parents=True, exist_ok=True)
    (q.output_dir / 'a').write_text('a file where the folder of the task should be')
    supervise(q, 'w', poll_seconds=.005, max_cycles=400)
    assert [q.task(name)['state'] for name in 'ab'] == ['failed', 'done']


def test_doctor_reports_keys_and_values_written_by_hand(tmp_path, monkeypatch):
    setup_env(tmp_path, monkeypatch)
    path = config.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_load(path.read_text()) if path.exists() else {}
    path.write_text(yaml.safe_dump(data | {'root': {'shared': '/x'}, 'timer_seconds': 5}))
    config._cache.clear()
    found = doctor.run()
    assert not found['ok'] and [c['check'] for c in found['checks'] if not c['ok']] == ['config.timer_seconds']
    assert [w['detail'] for w in found['warnings'] if w['check'] == 'config.key'] == ['the settings file has root, which is not a setting and has no effect. Did you mean roots?']
