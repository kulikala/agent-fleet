"""UI items: definitions from the settings and from a plugin folder, values from templates and from a command, and the
`ui_items` object of a status."""
import json
import stat
import subprocess
import sys

import pytest
import yaml

from helpers import SCRIPTS, setup_env, status, use_pc, write_def
from agent_fleet import changes, dispatcher, page, parts, uiitems
from agent_fleet.queue import Queue

JOB = {'name': 'ui', 'title': 'UI items', 'engine_command': 'true',
       'tasks': {'list': [{'id': 't1', 'vars': {'reviewer': 'alex', 'pages': 12, 'ticket': 'A-1'}}, {'id': 't2', 'vars': {'reviewer': '', 'pages': 'many'}}]},
       'runners': [{'name': 'w1', 'host': 'host1', 'engine': 'shell', 'label': 'First'}, {'name': 'w2', 'host': 'host1', 'engine': 'shell'}]}

FROM_SETTINGS = [
    {'id': 'reviewer', 'where': 'task', 'label': 'Reviewer', 'value': '{reviewer}'},
    {'id': 'pages', 'where': 'task', 'label': {'en': 'Pages', 'ja': '\u30da\u30fc\u30b8\u6570'}, 'format': 'number', 'value': '{pages}'},
    {'id': 'ticket', 'where': 'task', 'label': 'ui.common.percent', 'format': 'link', 'value': 'https://tickets.example.com/{ticket}', 'text': '{ticket} ({state})'},
    {'id': 'left', 'where': 'overview', 'format': 'number', 'value': '{pending}'},
    {'id': 'what', 'where': 'overview', 'format': 'badge', 'value': '{title} on {host}'},
]
FROM_PLUGIN = [{'id': 'where-it-runs', 'where': 'worker', 'label': 'Runs', 'format': 'badge', 'value': '{engine}@{host}'},
               {'id': 'shown-as', 'where': 'worker', 'value': '{label}'}]


def start(tmp_path, monkeypatch, settings=FROM_SETTINGS, plugin=FROM_PLUGIN):
    shared = setup_env(tmp_path, monkeypatch)
    use_pc(tmp_path, monkeypatch, 'host1', own=False, ui_items=settings)
    if plugin is not None:
        folder = tmp_path / '.fleet-config' / 'plugins' / 'ui'
        folder.mkdir(parents=True)
        (folder / 'workers.yaml').write_text(yaml.safe_dump(plugin))
    run_id = dispatcher.start(write_def(shared, 'defs/ui', **JOB))['run_id']
    return run_id


def ui_of(run_id):
    return status.public_status(dispatcher.snapshot_data(run_id)[1])['ui_items']


def test_values_from_templates_are_computed_by_tend_and_shown_in_the_status(tmp_path, monkeypatch):
    run_id = start(tmp_path, monkeypatch)
    before = ui_of(run_id)
    assert before['values'] == {'overview': {}, 'task': {}, 'worker': {}}        # the definitions are there before the periodic step has run
    assert before['defs'] == [
        {'id': 'reviewer', 'where': 'task', 'label': 'Reviewer', 'format': 'text'},
        {'id': 'pages', 'where': 'task', 'label': {'en': 'Pages', 'ja': '\u30da\u30fc\u30b8\u6570'}, 'format': 'number'},
        {'id': 'ticket', 'where': 'task', 'label': {'t': 'ui.common.percent', 'a': {}}, 'format': 'link'},      # a key of a language pack
        {'id': 'left', 'where': 'overview', 'label': 'left', 'format': 'number'},
        {'id': 'what', 'where': 'overview', 'label': 'what', 'format': 'badge'},
        {'id': 'where-it-runs', 'where': 'worker', 'label': 'Runs', 'format': 'badge'},
        {'id': 'shown-as', 'where': 'worker', 'label': 'shown-as', 'format': 'text'}]
    dispatcher.tend_run(run_id)
    found = ui_of(run_id)
    assert found['defs'] == before['defs']
    assert found['values'] == {
        'overview': {'left': 2, 'what': 'UI items on host1'},
        # t2 has no reviewer, no ticket, and its pages are not a number: those items are left out for it
        'task': {'t1': {'reviewer': 'alex', 'pages': 12, 'ticket': {'url': 'https://tickets.example.com/A-1', 'text': 'A-1 (pending)'}}},
        'worker': {'w1': {'where-it-runs': 'shell@host1', 'shown-as': 'First'}, 'w2': {'where-it-runs': 'shell@host1'}}}
    assert (tmp_path / '.fleet-state/agent-fleet/ui' / f'{run_id}.json').is_file()   # kept in the state folder of this machine
    # the page gets them in the base part
    public = status.public_status(dispatcher.snapshot_data(run_id)[1])
    assert json.loads(parts.cut(public, lambda name: None)['base'])['ui_items'] == found


def test_a_changed_value_marks_the_page_for_rewrite_without_being_an_event(tmp_path, monkeypatch):
    run_id = start(tmp_path, monkeypatch, plugin=None)
    dispatcher.tend_run(run_id)
    q = Queue(run_id, host='host1')
    mark, old = page._ledger_mark(q), changes.digests(status.public_status(dispatcher.snapshot_data(run_id)[1]))
    assert dispatcher.tend_run(run_id) and page._ledger_mark(q) == mark              # nothing changed: nothing is written
    use_pc(tmp_path, monkeypatch, 'host1', own=False, ui_items=[dict(FROM_SETTINGS[0], value='by {reviewer}')] + FROM_SETTINGS[1:])
    dispatcher.tend_run(run_id)
    new = changes.digests(status.public_status(dispatcher.snapshot_data(run_id)[1]))
    assert page._ledger_mark(q) != mark                                             # the board reads the status again
    assert new['whole'] != old['whole'] and new['core'] == old['core']              # the page is rewritten; no event is raised
    assert ui_of(run_id)['values']['task']['t1']['reviewer'] == 'by alex'


def tool(tmp_path, body):
    path = tmp_path / 'tools' / 'values'
    path.parent.mkdir(exist_ok=True)
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_values_from_a_command(tmp_path, monkeypatch, capsys):
    answer = {'overview': {'url': 'https://board.example.com/ui', 'text': 'Board'}, 'task': {'t1': 92, 't2': '37.5%', 'gone': 1}, 'worker': {'w1': 'busy'}}
    script = tool(tmp_path, f'echo "$AGENT_FLEET_RUN_ID $AGENT_FLEET_UI_ITEM" >> "$(dirname "$0")/calls"\ncat <<\'END\'\n{json.dumps(answer)}\nEND\n')
    items = [{'id': 'score', 'where': 'task', 'format': 'percent', 'command': str(script), 'every': 3600},
             {'id': 'board', 'where': 'overview', 'format': 'link', 'command': [str(script), '--overview']},
             {'id': 'mood', 'where': 'worker', 'command': str(script)}]
    run_id = start(tmp_path, monkeypatch, settings=items, plugin=None)
    dispatcher.tend_run(run_id)
    found = ui_of(run_id)['values']
    assert found == {'overview': {'board': {'url': 'https://board.example.com/ui', 'text': 'Board'}},
                     'task': {'t1': {'score': 92}, 't2': {'score': 37.5}}, 'worker': {'w1': {'mood': 'busy'}}}      # a task the run does not have is left out
    calls = (tmp_path / 'tools' / 'calls').read_text().splitlines()
    assert sorted(calls) == sorted(f'{run_id} {name}' for name in ('score', 'board', 'mood'))
    # within `every` the command is not run again; a failing command keeps the last values and warns
    capsys.readouterr()
    script.write_text('#!/bin/sh\necho again >> "$(dirname "$0")/calls"\nexit 4\n')
    dispatcher.tend_run(run_id)
    assert (tmp_path / 'tools' / 'calls').read_text().splitlines() == calls and capsys.readouterr().err == ''
    stored = tmp_path / '.fleet-state/agent-fleet/ui' / f'{run_id}.json'
    data = json.loads(stored.read_text())
    for item in data['commands'].values():
        item['at'] = 0                                                              # as if the interval had passed
    stored.write_text(json.dumps(data))
    dispatcher.tend_run(run_id)
    err = capsys.readouterr().err
    assert all(f'the UI item {name} failed (exit code 4)' in err for name in ('score', 'board', 'mood'))
    assert ui_of(run_id)['values'] == found
    # a command that does not end is stopped at its time limit
    script.write_text('#!/bin/sh\nsleep 5\n')
    use_pc(tmp_path, monkeypatch, 'host1', own=False, ui_items=[dict(items[0], timeout=0.5, every=0.001)])
    dispatcher.tend_run(run_id)
    assert 'no answer within 0.5 seconds' in capsys.readouterr().err
    assert ui_of(run_id)['values'] == {'overview': {}, 'task': found['task'], 'worker': {}}      # only the items that are still defined


def test_values_that_do_not_fit_the_format_are_left_out():
    link = {'id': 'x', 'format': 'link'}
    assert uiitems.shape(link, 'http://plain.example.com') is None and uiitems.shape(link, 'javascript:alert(1)') is None
    assert uiitems.shape(link, {'url': 'https://a.example.com/x'}) == {'url': 'https://a.example.com/x', 'text': 'https://a.example.com/x'}
    number = {'id': 'x', 'format': 'number'}
    assert (uiitems.shape(number, '12'), uiitems.shape(number, 1.5), uiitems.shape(number, 'x'), uiitems.shape(number, True), uiitems.shape(number, '')) == (12, 1.5, None, None, None)
    assert uiitems.shape({'id': 'x', 'format': 'text'}, {'a': 1}) is None and uiitems.shape({'id': 'x', 'format': 'badge'}, 0) == 0


@pytest.mark.parametrize('item,why', [
    ({'id': 'bad id', 'where': 'task', 'value': 'x'}, 'id must'),
    ({'id': 'a', 'where': 'page', 'value': 'x'}, 'where must'),
    ({'id': 'a', 'where': 'task', 'value': 'x', 'format': 'html'}, 'format must'),
    ({'id': 'a', 'where': 'task'}, 'either value or command'),
    ({'id': 'a', 'where': 'task', 'value': 'x', 'command': 'y'}, 'either value or command'),
    ({'id': 'a', 'where': 'task', 'value': 'x', 'label': {'en': 1}}, 'label must'),
    ({'id': 'a', 'where': 'task', 'value': 'x', 'script': 'y'}, 'unknown keys: script'),
    ({'id': 'a', 'where': 'task', 'command': 'x', 'timeout': 0}, 'timeout must'),
])
def test_unusable_definitions_are_refused(item, why):
    with pytest.raises(ValueError, match=why):
        uiitems.check(item)


def test_unusable_and_repeated_items_are_skipped_with_a_warning(tmp_path, monkeypatch, capsys):
    run_id = start(tmp_path, monkeypatch, settings=[FROM_SETTINGS[0], {'id': 'broken'}, dict(FROM_SETTINGS[1], id='reviewer')],
                   plugin=[dict(FROM_PLUGIN[0], id='reviewer'), FROM_PLUGIN[1]])
    assert [(row['id'], row['source'] == 'settings') for row in uiitems.listing()] == [('reviewer', True), ('shown-as', False)]
    err = capsys.readouterr().err
    assert err.count('ignored a UI item') == 3 and 'used twice' in err and 'where must' in err
    assert [d['id'] for d in ui_of(run_id)['defs']] == ['reviewer', 'shown-as']


def call(*args):
    return subprocess.run([sys.executable, '-B', str(SCRIPTS / 'agent-fleet'), 'ui', *args], capture_output=True, text=True)


def test_ui_list_add_and_remove(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch, settings=FROM_SETTINGS[:1], plugin=None)
    folder = tmp_path / '.fleet-config' / 'plugins' / 'ui'
    source = tmp_path / 'my items.yaml'
    source.write_text(yaml.safe_dump(FROM_PLUGIN))
    done = call('add', str(source))
    assert done.returncode == 0 and json.loads(done.stdout) == {'added': ['where-it-runs', 'shown-as'], 'file': str(folder / 'my items.yaml')}
    rows = json.loads(call('list', '--json').stdout)
    assert rows == [{'id': 'reviewer', 'where': 'task', 'format': 'text', 'kind': 'value', 'source': 'settings'},
                    {'id': 'where-it-runs', 'where': 'worker', 'format': 'badge', 'kind': 'value', 'source': str(folder / 'my items.yaml')},
                    {'id': 'shown-as', 'where': 'worker', 'format': 'text', 'kind': 'value', 'source': str(folder / 'my items.yaml')}]
    assert call('add', str(source)).returncode == 0                                 # the same file again replaces it
    # refused: an id that is taken, a file that is not usable
    other = tmp_path / 'other.yaml'
    other.write_text(yaml.safe_dump({'id': 'reviewer', 'where': 'task', 'value': 'x'}))
    done = call('add', str(other))
    assert done.returncode == 1 and 'reviewer is already used (settings)' in done.stderr and not (folder / 'other.yaml').exists()
    other.write_text(yaml.safe_dump({'id': 'new', 'where': 'nowhere', 'value': 'x'}))
    assert call('add', str(other)).returncode == 1 and 'where must' in call('add', str(other)).stderr
    # remove: one item of a file, then the last one (the file goes), then what is in the settings or unknown
    assert json.loads(call('remove', 'where-it-runs').stdout)['removed'] == 'where-it-runs'
    assert [row['id'] for row in yaml.safe_load((folder / 'my items.yaml').read_text())] == ['shown-as']
    assert call('remove', 'shown-as').returncode == 0 and not (folder / 'my items.yaml').exists()
    done = call('remove', 'reviewer')
    assert done.returncode == 1 and 'defined in the settings' in done.stderr
    assert call('remove', 'nothing').returncode == 1 and [row['id'] for row in json.loads(call('list', '--json').stdout)] == ['reviewer']


def test_items_of_a_folder_with_runs_apply_only_to_matching_jobs(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    folders = []
    for name, runs, items in (
            ('sum', ['sum-*'], [{'id': 'score', 'where': 'overview', 'label': 'Summary score', 'value': 'sum'}]),
            ('ocr', ['ocr-*'], [{'id': 'score', 'where': 'overview', 'label': 'OCR score', 'value': 'ocr'}]),
            ('all', None, [{'id': 'everywhere', 'where': 'overview', 'value': 'all'}])):
        folder = tmp_path / name
        (folder / 'ui').mkdir(parents=True)
        (folder / 'ui' / 'items.yaml').write_text(yaml.safe_dump(items))
        if runs:
            (folder / 'plugin.yaml').write_text(yaml.safe_dump({'name': name, 'requires': '>=0.1', 'runs': runs}))
        folders.append(str(folder))
    use_pc(tmp_path, monkeypatch, 'host1', own=False, plugin_dirs=folders)
    found = {}
    for job in ('sum-a', 'ocr-a', 'other'):
        run_id = dispatcher.start(write_def(shared, f'defs/{job}', **{**JOB, 'name': job}))['run_id']
        dispatcher.tend_run(run_id)
        shown = ui_of(run_id)
        found[job] = ({d['id']: d['label'] for d in shown['defs']}, shown['values']['overview'])
    assert found == {
        'sum-a': ({'score': 'Summary score', 'everywhere': 'everywhere'}, {'score': 'sum', 'everywhere': 'all'}),
        'ocr-a': ({'score': 'OCR score', 'everywhere': 'everywhere'}, {'score': 'ocr', 'everywhere': 'all'}),
        'other': ({'everywhere': 'everywhere'}, {'everywhere': 'all'})}
    # the machine-wide list keeps both: they never meet on one run
    assert [row['id'] for row in uiitems.listing()] == ['score', 'score', 'everywhere']


# ---- tabs ----

def table(rows, columns=({'label': 'Author'}, {'label': 'Score', 'format': 'number'}, {'label': 'Page', 'format': 'link'})):
    return {'columns': list(columns), 'rows': rows}


TAB = {'id': 'quality', 'where': 'tab', 'label': {'en': 'Quality'}, 'icon': 'BadgeCheck', 'blocks': [
    {'kind': 'values', 'items': ['left']},
    {'kind': 'table', 'rows': 'task', 'columns': ['id', 'state', 'reviewer']},
    {'kind': 'table', 'rows': 'command', 'id': 'by_author'},
    {'kind': 'markdown', 'id': 'summary'},
    {'kind': 'action', 'label': 'Re-check', 'text': 'Re-run the check'}]}


def answer(tmp_path, part):
    (tmp_path / 'tools').mkdir(exist_ok=True)
    (tmp_path / 'tools' / 'answer.json').write_text(json.dumps({'tab': part}))
    return str(tool(tmp_path, 'cat "$(dirname "$0")/answer.json"\n'))


def test_a_tab_with_each_kind_of_block(tmp_path, monkeypatch):
    script = answer(tmp_path, {'by_author': table([['alex', '4', 'https://a.example.com/x'], ['sam', 'no', 'http://plain.example.com'], ['kim']]), 'summary': '# Good', 'other': 'x'})
    run_id = start(tmp_path, monkeypatch, settings=[FROM_SETTINGS[3], dict(TAB, command=script)], plugin=None)
    before = ui_of(run_id)
    assert before['values'] == {'overview': {}, 'task': {}, 'worker': {}, 'tab': {}}
    assert before['tabs'] == [{'id': 'quality', 'label': {'en': 'Quality'}, 'icon': 'BadgeCheck', 'blocks': TAB['blocks']}]
    assert [d['id'] for d in before['defs']] == ['left']
    dispatcher.tend_run(run_id)
    found = ui_of(run_id)
    assert found['values']['tab'] == {'quality': {
        'by_author': {'columns': [{'label': 'Author', 'format': 'text'}, {'label': 'Score', 'format': 'number'}, {'label': 'Page', 'format': 'link'}],
                      'rows': [['alex', 4, {'url': 'https://a.example.com/x', 'text': 'https://a.example.com/x'}], ['sam', None, None], ['kim', None, None]]},
        'summary': {'text': '# Good'}}}
    assert [(row['id'], row['kind']) for row in uiitems.listing()] == [('left', 'value'), ('quality', 'command')]
    # a failing command keeps the last values
    (tmp_path / 'tools' / 'answer.json').write_text('not json')
    stored = tmp_path / '.fleet-state/agent-fleet/ui' / f'{run_id}.json'
    data = json.loads(stored.read_text())
    data['commands']['quality']['at'] = 0
    stored.write_text(json.dumps(data))
    dispatcher.tend_run(run_id)
    assert ui_of(run_id) == found


def test_what_is_beyond_the_limits_of_a_tab_is_cut_with_a_mark(tmp_path, monkeypatch, capsys):
    script = answer(tmp_path, {'many': table([['a', 1]] * 501), 'wide': table([['y' * 400, 1]] * 300), 'long': '\u3042' * 40000})
    blocks = [{'kind': 'table', 'rows': 'command', 'id': 'many'}, {'kind': 'table', 'rows': 'command', 'id': 'wide'}, {'kind': 'markdown', 'id': 'long'}]
    blocks += [{'kind': 'values', 'items': ['left']}] * 10
    tabs = [{'id': f'tab{n}', 'where': 'tab', 'blocks': [{'kind': 'values', 'items': ['left']}]} for n in range(8)]
    run_id = start(tmp_path, monkeypatch, settings=[{'id': 'big', 'where': 'tab', 'blocks': blocks, 'command': script}, *tabs], plugin=None)
    dispatcher.tend_run(run_id)
    assert 'the tab tab7 is left out' in capsys.readouterr().err
    found = ui_of(run_id)
    assert [tab['id'] for tab in found['tabs']] == ['big'] + [f'tab{n}' for n in range(7)]
    assert len(found['tabs'][0]['blocks']) == 12 and found['tabs'][0]['cut'] and 'cut' not in found['tabs'][1]
    values = found['values']['tab']['big']
    assert len(values['many']['rows']) == 500 and values['many']['cut']
    assert values['wide']['cut'] and 100 < len(values['wide']['rows']) < 300
    assert values['long']['cut'] and values['long']['text']
    assert all(uiitems._size(v) <= uiitems.BLOCK_BYTES for v in values.values())


@pytest.mark.parametrize('change,why', [
    ({'blocks': []}, 'at least one block'),
    ({'blocks': [{'kind': 'html'}]}, 'kind must'),
    ({'blocks': [{'kind': 'markdown', 'id': 'a'}]}, 'give command exactly when'),
    ({'command': 'x', 'blocks': [{'kind': 'values', 'items': ['a']}]}, 'give command exactly when'),
    ({'command': 'x', 'blocks': [{'kind': 'markdown', 'id': 'a'}] * 2}, 'used twice'),
    ({'blocks': [{'kind': 'table', 'rows': 'run', 'columns': ['id']}]}, 'rows must'),
    ({'blocks': [{'kind': 'action', 'label': 'Go', 'text': 'x' * 4001}]}, 'at most 4000'),
    ({'value': 'x'}, 'unknown keys: value'),
])
def test_unusable_tabs_are_refused(change, why):
    with pytest.raises(ValueError, match=why):
        uiitems.check({'id': 'a', 'where': 'tab', 'blocks': [{'kind': 'values', 'items': ['a']}], **change})


def test_a_job_definition_cannot_define_a_tab_and_a_status_without_tabs_is_as_before(tmp_path, monkeypatch):
    shared = setup_env(tmp_path, monkeypatch)
    use_pc(tmp_path, monkeypatch, 'host1', own=False, ui_items=FROM_SETTINGS[3:4])
    path = write_def(shared, 'defs/tabs', **JOB)
    (path / 'ui').mkdir()
    (path / 'ui' / 'tab.yaml').write_text(yaml.safe_dump(TAB))
    job = yaml.safe_load((path / 'job.yaml').read_text())
    (path / 'job.yaml').write_text(yaml.safe_dump({**job, 'ui_items': [TAB]}))
    try:
        run_id = dispatcher.start(path)['run_id']
    except ValueError:                                  # a definition with keys it does not know may be refused
        (path / 'job.yaml').write_text(yaml.safe_dump(job))
        run_id = dispatcher.start(path)['run_id']
    dispatcher.tend_run(run_id)
    found = ui_of(run_id)
    assert json.dumps(found) == json.dumps({'defs': [{'id': 'left', 'where': 'overview', 'label': 'left', 'format': 'number'}],
                                            'values': {'overview': {'left': 2}, 'task': {}, 'worker': {}}})
    assert set(json.loads((tmp_path / '.fleet-state/agent-fleet/ui' / f'{run_id}.json').read_text())['values']) == {'overview', 'task', 'worker'}
