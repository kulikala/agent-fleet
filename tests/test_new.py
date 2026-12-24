"""`new`: a job folder made from a built-in template or from one of a plugin folder."""
import json
import shutil

import yaml
from helpers import SOURCE

from agent_fleet import config, dispatcher, places


def call(capsys, *args):
    code = dispatcher.main(list(args))
    out = capsys.readouterr()
    return code, json.loads(out.out) if code == 0 else out.err


def valid(capsys, folder):
    job = yaml.safe_load((folder / 'job.yaml').read_text(encoding='utf-8'))
    if job.get('input', {}).get('dir'):
        source = places.resolve(job['input']['dir'])
        source.mkdir(parents=True, exist_ok=True)
        (source / 'guide.md').write_text('# example')
    return call(capsys, 'run', str(folder), 'validate')


def plugin(tmp_path, name):
    folder = tmp_path / 'plugin' / 'templates' / name
    shutil.copytree(SOURCE / 'examples' / 'staged-documents', folder)
    config.set_value('plugin_dirs', [str(tmp_path / 'plugin')])
    return folder


def test_new_copies_a_built_in_and_a_plugin_template(tmp_path, capsys):
    config.set_value('host', 'host-a')
    config.set_value('roots.shared', str(tmp_path / 'shared'))
    plugin(tmp_path, 'review')
    code, rows = call(capsys, 'new', '--list', '--json')
    sources = {r['name']: r['source'] for r in rows}
    assert code == 0 and sources['review'] == str(tmp_path / 'plugin') and sources['file-check'] == 'built-in'
    for template in ('document-summary', 'review'):
        target = tmp_path / 'jobs' / template
        code, out = call(capsys, 'new', template, str(target))
        assert code == 0 and out['files'] == ['job.yaml', 'prompt.md'] and str(target / 'job.yaml') in out['next']
        code, out = valid(capsys, target)
        assert code == 0 and out['valid'] and out['tasks']


def test_a_plugin_template_replaces_the_built_in_one_of_its_name(tmp_path, capsys):
    mine = plugin(tmp_path, 'file-check')
    row = next(r for r in call(capsys, 'plugins', 'list', '--json')[1]['templates'] if r['name'] == 'file-check')
    assert row['path'] == str(mine) and row['replaced'] == [str(SOURCE / 'examples' / 'file-check')]


def test_new_refuses_an_existing_folder_and_an_unknown_template(tmp_path, capsys):
    (tmp_path / 'there').mkdir()
    code, err = call(capsys, 'new', 'file-check', str(tmp_path / 'there'))
    assert code == 1 and str(tmp_path / 'there') in err and not list((tmp_path / 'there').iterdir())
    code, err = call(capsys, 'new', 'nothing', str(tmp_path / 'x'))
    assert code == 1 and 'file-check' in err and not (tmp_path / 'x').exists()
    assert call(capsys, 'new', 'file-check')[0] == 1
