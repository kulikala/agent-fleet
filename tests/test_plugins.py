"""Plugin folders: the manifest, registration by name, and what `plugins list` and `doctor` say about them."""
import json

import pytest
import yaml

from agent_fleet import config, dispatcher, doctor, plugins, uiitems
from agent_fleet.plugins import engines as registry
from agent_fleet.plugins import manifest

ENGINE = 'name: acme\ncommand: acme {prompt}\n'


def make(base, files=None, **fields):
    base.mkdir(parents=True, exist_ok=True)
    if fields:
        (base / 'plugin.yaml').write_text(yaml.safe_dump(fields), encoding='utf-8')
    for name, text in (files or {}).items():
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_text(text, encoding='utf-8')
    return base


def listed(capsys, *args):
    assert dispatcher.main(['plugins', *args]) == 0
    return json.loads(capsys.readouterr().out)


def test_a_plain_path_entry_is_loaded_as_before(tmp_path):
    folder = make(tmp_path / 'p', {'engines/acme.yaml': ENGINE})
    config.set_value('plugin_dirs', [str(folder)])
    assert plugins.folders() == [folder]
    assert registry.get('acme').source == str(folder / 'engines' / 'acme.yaml')
    config.set_value('plugin_dirs', str(folder))   # one path, not a list
    assert plugins.folders() == [folder]


def test_add_by_name_twice_replaces_the_path_and_keeps_the_default_folder(tmp_path, capsys):
    old = make(tmp_path / 'v1' / 'fleet', name='sum')
    new = make(tmp_path / 'v2' / 'fleet', name='sum')
    listed(capsys, 'add', str(old))
    out = listed(capsys, 'add', str(new), '--name', 'sum')
    assert out['replaced'] == [str(old)] and not out['new']
    assert listed(capsys, 'add', str(new))['replaced'] == []
    assert plugins.folders() == [manifest.default_folder(), new]
    assert uiitems.folder() == manifest.default_folder() / 'ui'
    assert listed(capsys, 'remove', 'sum') == {'removed': [str(new)]}
    assert plugins.folders() == [manifest.default_folder()]
    assert dispatcher.main(['plugins', 'remove', 'sum']) == 1
    assert dispatcher.main(['plugins', 'add', str(tmp_path / 'none')]) == 1


def test_a_folder_with_an_unmet_requires_loads_nothing(tmp_path, capsys):
    files = {'engines/acme.yaml': ENGINE, 'ui/x.yaml': 'id: x\nwhere: task\nvalue: "{id}"\n', 'mod.py': 'raise SystemExit(3)\n',
             'lang/fr.json': '{}', 'templates/t/job.yaml': ''}
    for requires in ('>=999', 'soon'):
        config.set_value('plugin_dirs', [str(make(tmp_path / 'p', files, name='sum', requires=requires))])
        assert registry.get('acme') is None and uiitems.definitions() == [] and plugins.files('*.py') == []
        shown = listed(capsys, 'list', '--json')
        assert shown['lang'] == [] and {r['folder'] for r in shown['templates']} == {'built-in'}
        assert shown['plugin_dirs'][0]['skipped'] and not shown['plugin_dirs'][0]['loaded']
        assert doctor.run()['warnings'][-1]['check'] == 'plugins.folder'


@pytest.mark.parametrize('requires, met', [('>=0.1', True), ('>=0.2', False), ('<1,>0', True), ('0.1.0', True), ('!=0.1', False)])
def test_version_ranges(requires, met):
    assert manifest.satisfies(requires, '0.1.0') is met


def test_a_gone_path_is_reported_and_stops_nothing(tmp_path, capsys):
    config.set_value('host', 'host1')
    config.set_value('ledger', '~/ledger')
    config.set_value('plugin_dirs', [{'name': 'sum', 'path': str(tmp_path / 'gone')}])
    assert plugins.files('*.py') == [] and registry.get('shell')
    assert dispatcher.main(['tend']) == 0
    capsys.readouterr()
    shown = listed(capsys, 'list', '--json')
    assert shown['plugin_dirs'] == [{'path': str(tmp_path / 'gone'), 'name': 'sum', 'manifest_name': '', 'loaded': False,
                                     'missing': True, 'skipped': '', 'requires': '', 'runs': []}]
    assert any(str(tmp_path / 'gone') in w['detail'] for w in doctor.run()['warnings'])


def test_list_shows_new_kinds_runs_and_replaced_names(tmp_path, capsys):
    files = {'engines/acme.yaml': ENGINE, 'lang/fr.json': '{}', 'openers/office.yaml': 'id: office\n',
             'events/chat.yaml': 'command: x\n', 'templates/sum/job.yaml': 'name: s\n'}
    one = make(tmp_path / 'one', files)
    two = make(tmp_path / 'two', {k: files[k] for k in ('engines/acme.yaml', 'templates/sum/job.yaml')}, name='two', runs=['sum-*'])
    config.set_value('plugin_dirs', [str(one), {'name': 'two', 'path': str(two)}])
    shown = listed(capsys, 'list', '--json')
    assert [r['name'] for r in shown['lang'] + shown['openers'] + shown['events']] == ['fr', 'office', 'chat']
    assert [r for r in shown['templates'] if r['folder'] != 'built-in'] == [{'name': 'sum', 'path': str(two / 'templates' / 'sum'), 'folder': str(two), 'runs': ['sum-*'],
                                   'replaced': [str(one / 'templates' / 'sum')]}]
    acme = next(r for r in shown['engines'] if r['name'] == 'acme')
    assert acme['source'] == str(two / 'engines' / 'acme.yaml') and acme['replaced'] == [str(one / 'engines' / 'acme.yaml')]
    assert [f.runs for f in plugins.active()] == [[], ['sum-*']]
    assert sum(w['check'] == 'plugins.replaced' for w in doctor.run()['warnings']) == 2


def test_list_is_readable_without_json(tmp_path, capsys):
    one = make(tmp_path / 'one', {'engines/acme.yaml': ENGINE, 'templates/file-check/job.yaml': 'name: s\n'}, name='one')
    late = make(tmp_path / 'late', name='late', requires='>=999')
    config.set_value('plugin_dirs', [str(one), str(late), {'name': 'gone', 'path': str(tmp_path / 'gone')}])
    assert dispatcher.main(['plugins', 'list']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line and not line.startswith(' ')] == ['Engines', 'Link providers', 'Job templates', 'Plugin folders']

    def line(start):
        return next(text for text in lines if text.startswith(f'  {start} '))
    assert 'acme.yaml' in line('acme') and 'built-in' in line('shell') and 'replaces' in line('file-check')
    assert '  loaded ' in line('one') and '>=999' in line('late') and 'folder not found' in line('gone')
