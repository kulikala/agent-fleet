"""Texts by key: resolving, the singular form, and the language packs a person adds."""
import json

import pytest

from agent_fleet import config, dispatcher, i18n, status


def cli(capsys, *args, code=0):
    capsys.readouterr()
    assert dispatcher.main([str(a) for a in args]) == code
    out = capsys.readouterr()
    return json.loads(out.out) if out.out.strip() else out.err


def french(**messages):
    """A complete pack: every English text, with some replaced."""
    pack = i18n.template('fr')
    pack['meta']['name'] = 'Fran\u00e7ais'
    pack['messages'].update(messages)
    return pack


def write(path, pack):
    path.write_text(json.dumps(pack, ensure_ascii=False), encoding='utf-8')
    return path


def test_text_comes_from_the_language_then_english_then_the_key(monkeypatch):
    assert i18n.t('cli.doctor.sampled', seen=3) == 'looked at 3 existing files'
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')
    assert i18n.t('cli.config.help') == i18n.packs()['ja']['messages']['cli.config.help'] != i18n.packs()['en']['messages']['cli.config.help']
    monkeypatch.setenv('AGENT_FLEET_LANG', 'fr')                          # no such pack: English
    assert i18n.t('cli.doctor.sampled', seen=3) == 'looked at 3 existing files'
    assert i18n.t('no.such.key', x=1) == 'no.such.key'
    assert i18n.t('cli.doctor.sampled') == 'looked at {seen} existing files'     # a missing argument stays visible


def test_message_objects_are_language_neutral_and_nest():
    value = i18n.msg('cli.doctor.no_folder', path=i18n.msg('cli.doctor.no_file'))
    assert value == {'t': 'cli.doctor.no_folder', 'a': {'path': {'t': 'cli.doctor.no_file', 'a': {}}}}
    assert i18n.render(value, 'en') == 'the folder does not exist: (no settings file yet)'
    assert i18n.render(value, 'ja') != i18n.render(value, 'en')
    assert i18n.render('plain text') == 'plain text' and i18n.render(None) == '' and i18n.render(5) == '5'


def test_the_one_form_is_used_only_for_a_count_of_one(monkeypatch):
    assert i18n.t('cli.doctor.placeholders', count=1, seen=9).startswith('1 of 9 files looked at is an online-only placeholder')
    assert i18n.t('cli.doctor.placeholders', count=2, seen=9).startswith('2 of 9 files looked at are online-only placeholders')
    assert i18n.t('cli.doctor.placeholders', count=True, seen=9).startswith('True of 9 files')
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')                           # a language without the form uses its base text
    assert i18n.t('cli.doctor.placeholders', count=1, seen=9) == i18n.t('cli.doctor.placeholders', count=1.5, seen=9).replace('1.5', '1')


def test_shipped_languages_have_the_same_cli_keys():
    shipped = {code: json.loads((i18n.SHIPPED / code / 'cli.json').read_text(encoding='utf-8')) for code in ('en', 'ja')}
    plain = lambda pack: {key for key in pack if not key.endswith('.one') and not i18n.agent_only(key)}
    assert plain(shipped['en']) == plain(shipped['ja'])
    for key in plain(shipped['en']):
        assert set(i18n.PLACEHOLDER.findall(shipped['en'][key])) == set(i18n.PLACEHOLDER.findall(shipped['ja'][key])), key


def test_init_check_add_list_remove(tmp_path, capsys):
    file = tmp_path / 'fr.json'
    cli(capsys, 'lang', 'init', 'fr', '-o', file)
    pack = json.loads(file.read_text())
    assert pack['meta'] == {'code': 'fr', 'name': ''} and pack['messages']['cli.config.help'] == i18n.packs()['en']['messages']['cli.config.help']
    assert 'lang.name' not in pack['messages']
    out = cli(capsys, 'lang', 'check', file, code=1)                         # the name of the language is still empty
    assert [e['key'] for e in out['errors']] == ['meta.name']
    assert 'fr.json' in cli(capsys, 'lang', 'init', 'fr', '-o', file, code=1)   # an existing file is not overwritten
    pack['meta']['name'] = 'Fran\u00e7ais'
    pack['messages']['cli.config.help'] = 'afficher ou modifier les r\u00e9glages'
    write(file, pack)
    assert cli(capsys, 'lang', 'check', file)['errors'] == []
    out = cli(capsys, 'lang', 'add', file)
    assert out['installed'] and out['file'] == str(config.config_dir() / 'lang' / 'fr.json')
    rows = {row['code']: row for row in cli(capsys, 'lang', 'list', '--json')}
    assert rows['fr'] == {'code': 'fr', 'name': 'Fran\u00e7ais', 'source': 'user', 'keys': len(pack['messages']), 'missing': 0}
    assert rows['en']['source'] == rows['ja']['source'] == 'shipped'
    assert i18n.render(i18n.msg('cli.config.help'), 'fr') == 'afficher ou modifier les r\u00e9glages'
    cli(capsys, 'lang', 'remove', 'fr')
    assert 'fr' not in i18n.packs()
    assert 'ja' in cli(capsys, 'lang', 'remove', 'ja', code=1) and 'ja' in i18n.packs()   # a shipped language stays


@pytest.mark.parametrize('change, kind, key', [
    (lambda p: p['messages'].pop('cli.config.help'), 'missing', 'cli.config.help'),
    (lambda p: p['messages'].update({'cli.no.such': 'x'}), 'extra', 'cli.no.such'),
    (lambda p: p['messages'].update({'cli.doctor.sampled': 'vu {count} fichiers'}), 'placeholder', 'cli.doctor.sampled'),
    (lambda p: p['messages'].update({'cli.doctor.sampled': 'vu des fichiers'}), 'placeholder', 'cli.doctor.sampled'),
    (lambda p: (p['messages'].pop('cli.doctor.sampled'), p['messages'].update({'cli.doctor.sampled.one': 'vu un fichier'})), 'one-without-base', 'cli.doctor.sampled.one'),
    (lambda p: p['messages'].update({'cli.no.such.one': 'x'}), 'extra', 'cli.no.such.one'),
    (lambda p: p['meta'].update(code='../fr'), 'form', 'meta.code'),
    (lambda p: p.update(messages=['x']), 'form', 'messages'),
    (lambda p: p['messages'].update({'cli.config.help': 5}), 'form', 'messages'),
])
def test_check_names_what_is_wrong_and_add_installs_nothing(tmp_path, capsys, change, kind, key):
    pack = french()
    change(pack)
    file = write(tmp_path / 'pack.json', pack)
    out = cli(capsys, 'lang', 'check', file, code=1)
    assert {'kind': kind, 'key': key} in [{'kind': e['kind'], 'key': e['key']} for e in out['errors']]
    assert cli(capsys, 'lang', 'add', file, code=1)['installed'] is False
    assert not (config.config_dir() / 'lang').exists()


def test_a_one_form_may_leave_out_the_count_and_needs_no_english_twin(tmp_path, capsys):
    pack = french(**{'cli.doctor.sampled.one': 'un fichier existant vu'})
    assert cli(capsys, 'lang', 'add', write(tmp_path / 'fr.json', pack))['installed']
    assert i18n.render(i18n.msg('cli.doctor.sampled', seen=4, count=1), 'fr') == 'un fichier existant vu'
    assert i18n.render(i18n.msg('cli.doctor.sampled', seen=4, count=3), 'fr') == 'looked at 4 existing files'


def test_a_pack_for_a_shipped_language_may_replace_only_some_texts(tmp_path, capsys):
    pack = {'meta': {'code': 'ja', 'name': 'Nihongo'}, 'messages': {'cli.config.help': 'replaced'}}
    out = cli(capsys, 'lang', 'add', write(tmp_path / 'ja.json', pack))
    assert out['installed'] and out['errors'] == [] and out['warnings']
    assert i18n.packs()['ja']['source'] == 'shipped+user' and i18n.render(i18n.msg('cli.config.help'), 'ja') == 'replaced'
    assert i18n.render(i18n.msg('cli.where.help'), 'ja') == json.loads((i18n.SHIPPED / 'ja' / 'cli.json').read_text(encoding='utf-8'))['cli.where.help']


def test_unreadable_files_are_reported(tmp_path, capsys):
    assert 'missing.json' in cli(capsys, 'lang', 'check', tmp_path / 'missing.json', code=1)
    (tmp_path / 'broken.json').write_text('{')
    assert 'broken.json' in cli(capsys, 'lang', 'add', tmp_path / 'broken.json', code=1)


def test_status_carries_the_page_texts_of_every_registered_language(tmp_path, monkeypatch, capsys):
    cli(capsys, 'lang', 'add', write(tmp_path / 'fr.json', french()))
    monkeypatch.setenv('AGENT_FLEET_LANG', 'fr')
    found = i18n.status_i18n()
    assert found['default'] == 'fr' and {'en', 'ja', 'fr'} <= set(found['packs']) and found['packs']['fr']['name'] == 'Fran\u00e7ais'
    assert all(key.startswith(('ui.', 'msg.')) for pack in found['packs'].values() for key in pack['messages'])   # command texts stay out of the page
    assert i18n.status_i18n('ja')['default'] == 'ja' and i18n.status_i18n('de')['default'] == 'fr'   # the run's language, when it is registered here
    monkeypatch.setenv('AGENT_FLEET_LANG', 'de')
    assert i18n.status_i18n()['default'] == 'en'


def test_texts_that_instruct_an_agent_are_english_in_every_language(monkeypatch):
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')
    english = i18n.packs()['en']['messages']
    assert i18n.t('cli.config.help') == i18n.packs()['ja']['messages']['cli.config.help'] != english['cli.config.help']
    for key in ('cli.page.brief.rules', 'cli.prompt.resume.how', 'cli.changes.failed_tasks', 'cli.live.notice.start', 'cli.notify.quote_note', 'cli.page.stop.idle.report', 'cli.page.stop.restart', 'cli.page.take.agent'):
        assert i18n.agent_only(key) and i18n.t(key) == english[key].replace('{tool}', 'agent-fleet'), key
    assert not i18n.agent_only('cli.page.brief.help') and not i18n.agent_only('cli.page.stop.idle.reason')
    assert not [key for key in i18n.template('fr')['messages'] if i18n.agent_only(key)]            # not given to translate
    from agent_fleet import page
    assert 'Use only the commands below' in page._brief_text('page-1', 'agent-fleet')


def test_a_pack_made_before_the_tool_gained_texts_shows_english_and_takes_only_the_new_texts(tmp_path, capsys):
    """The registered pack lacks two texts and holds one of a key the tool no longer has."""
    old = french(**{'cli.config.help': 'afficher'})
    for key in ('cli.doctor.help', 'cli.lang.list.update', 'cli.lang.list.update.one'):
        old['messages'].pop(key)
    old['messages']['cli.gone.text'] = 'disparu'
    folder = config.config_dir() / 'lang'
    folder.mkdir(parents=True)
    write(folder / 'fr.json', old)
    english = i18n.packs()['en']['messages']
    assert i18n.render(i18n.msg('cli.doctor.help'), 'fr') == english['cli.doctor.help']            # shown in English meanwhile
    row = {r['code']: r for r in cli(capsys, 'lang', 'list', '--json')}['fr']
    assert row['missing'] == 2 and 'lang init fr --missing' in row['next']
    file = tmp_path / 'fr-new.json'
    out = cli(capsys, 'lang', 'init', 'fr', '--missing', '-o', file)
    assert out['keys'] == 3 and f'lang check {file}' in out['next'] and out['next'].index('lang check') < out['next'].index('lang add')
    new = json.loads(file.read_text())
    assert new['meta'] == {'code': 'fr', 'name': 'Fran\u00e7ais'} and set(new['messages']) == {'cli.doctor.help', 'cli.lang.list.update', 'cli.lang.list.update.one'}
    new['messages']['cli.doctor.help'] = 'diagnostic'
    new['messages']['cli.page.brief.rules'] = 'r\u00e8gles'                        # a text for agents from an older pack is left out, not an error
    write(file, new)
    checked = cli(capsys, 'lang', 'check', file)
    assert checked['errors'] == [] and checked['merged'] == {'kept': len(old['messages']) - 1, 'dropped': ['cli.gone.text']}
    assert cli(capsys, 'lang', 'add', file)['installed']
    now = json.loads((folder / 'fr.json').read_text())['messages']
    assert now['cli.doctor.help'] == 'diagnostic' and now['cli.config.help'] == 'afficher' and 'cli.gone.text' not in now and 'cli.page.brief.rules' not in now
    row = {r['code']: r for r in cli(capsys, 'lang', 'list', '--json')}['fr']
    assert row['missing'] == 0 and 'next' not in row
    again = cli(capsys, 'lang', 'init', 'fr', '--missing', '-o', tmp_path / 'none.json')
    assert again['keys'] == 0 and not (tmp_path / 'none.json').exists()
    assert 'de' in cli(capsys, 'lang', 'init', 'de', '--missing', '-o', tmp_path / 'de.json', code=1)   # nothing registered to compare with


def test_init_tells_to_check_before_adding(tmp_path, capsys):
    out = cli(capsys, 'lang', 'init', 'fr', '-o', tmp_path / 'fr.json')
    assert out['next'].index('lang check') < out['next'].index('lang add')


def plugin_folder(tmp_path, monkeypatch, name='acme', **langs):
    """A registered plugin folder with a pack for each language: {code: messages}."""
    folder = tmp_path / name
    (folder / 'lang').mkdir(parents=True)
    (folder / 'plugin.yaml').write_text(f'name: {name}\n')
    for code, messages in langs.items():
        write(folder / 'lang' / f'{code}.json', {'meta': {'code': code, 'name': code.upper()}, 'messages': messages})
    assert dispatcher.main(['plugins', 'add', str(folder)]) == 0
    return folder


def test_a_later_pack_wins_shipped_then_plugins_in_order_then_the_user(tmp_path, monkeypatch, capsys):
    plugin_folder(tmp_path, monkeypatch, 'one', en={'cli.config.help': 'one', 'cli.doctor.help': 'one', 'cli.where.help': 'one'})
    plugin_folder(tmp_path, monkeypatch, 'two', en={'cli.doctor.help': 'two', 'cli.where.help': 'two'})
    shipped = json.loads((i18n.SHIPPED / 'en' / 'cli.json').read_text(encoding='utf-8'))
    assert [i18n.t(k) for k in ('cli.config.help', 'cli.doctor.help', 'cli.where.help')] == ['one', 'two', 'two']
    pack = {'meta': {'code': 'en', 'name': 'English'}, 'messages': {'cli.where.help': 'mine'}}
    assert cli(capsys, 'lang', 'add', write(tmp_path / 'en.json', pack))['installed']
    assert [i18n.t(k) for k in ('cli.doctor.help', 'cli.where.help', 'cli.lang.help')] == ['two', 'mine', shipped['cli.lang.help']]
    row = {r['code']: r for r in cli(capsys, 'lang', 'list', '--json')}['en']
    assert row['source'] == 'shipped+plugin+user' and len(row['plugins']) == 2


def test_the_keys_of_a_plugin_reach_the_status_and_agent_texts_stay_english(tmp_path, monkeypatch, capsys):
    plugin_folder(tmp_path, monkeypatch, en={'x.acme.tab': 'Quality', 'cli.notify.quote_note': 'replaced', 'cli.prompt.resume.how': 'replaced'},
                  ja={'x.acme.tab': 'hinshitsu'})
    found = i18n.status_i18n()['packs']
    assert found['en']['messages']['x.acme.tab'] == 'Quality' and found['ja']['messages']['x.acme.tab'] == 'hinshitsu'
    assert 'replaced' not in (i18n.t('cli.notify.quote_note'), i18n.t('cli.prompt.resume.how'))
    assert 'x.acme.tab' not in i18n.template('fr')['messages']


def test_a_user_pack_may_replace_and_keeps_the_texts_of_a_plugin(tmp_path, monkeypatch, capsys):
    plugin_folder(tmp_path, monkeypatch, en={'x.acme.count': '{count} pages'})
    pack = {'meta': {'code': 'ja', 'name': 'Nihongo'}, 'messages': {'x.acme.count': '{pages}'}}
    out = cli(capsys, 'lang', 'check', write(tmp_path / 'ja.json', pack), code=1)
    assert [(e['kind'], e['key']) for e in out['errors']] == [('placeholder', 'x.acme.count')]
    pack['messages'] = {'x.acme.count': '{count}', 'x.gone.text': 'kept'}
    out = cli(capsys, 'lang', 'add', write(tmp_path / 'ja.json', pack))
    assert out['installed'] and {'kind': 'extra', 'key': 'x.gone.text', 'detail': ''} in out['warnings']
    assert i18n.render(i18n.msg('x.acme.count', count=2), 'ja') == '2'


def test_the_status_names_the_page_labels_that_a_pack_replaces(tmp_path, monkeypatch, capsys):
    assert 'overrides' not in i18n.status_i18n()
    plugin_folder(tmp_path, monkeypatch, en={'ui.common.list_sep': '; ', 'msg.list.join': '{first} / {rest}', 'x.acme.tab': 'Quality'},
                  ja={'ui.common.list_sep': '/'})
    pack = {'meta': {'code': 'ja', 'name': 'Nihongo'}, 'messages': {'ui.common.list_sep': '+'}}
    assert cli(capsys, 'lang', 'add', write(tmp_path / 'ja.json', pack))['installed']
    assert i18n.status_i18n()['overrides'] == {'en': {'ui.common.list_sep': '; '}, 'ja': {'ui.common.list_sep': '+'}}


def test_check_of_the_packs_of_a_plugin_folder(tmp_path, monkeypatch, capsys):
    folder = plugin_folder(tmp_path, monkeypatch, en={'x.acme.count': '{count} pages', 'x.acme.tab': 'Quality'}, ja={'x.acme.count': '{count}'})
    out = cli(capsys, 'lang', 'check', '--plugin', folder)
    assert [p['errors'] for p in out['packs']] == [[], []]                       # a partial pack of a complete language
    assert [w['key'] for w in out['packs'][1]['warnings']] == ['x.acme.tab']
    write(folder / 'lang' / 'ja.json', {'meta': {'code': 'ja', 'name': 'JA'}, 'messages': {
        'x.acme.count': '{pages}', 'x.acme.only': 'x', 'x.other.tab': 'x', 'cli.notify.quote_note': 'x'}})
    out = cli(capsys, 'lang', 'check', '--plugin', folder, code=1)
    assert {(e['kind'], e['key']) for e in out['packs'][1]['errors']} == {
        ('placeholder', 'x.acme.count'), ('missing', 'x.acme.only'), ('extra', 'x.other.tab'), ('extra', 'cli.notify.quote_note')}
    write(folder / 'lang' / 'fr.json', {'meta': {'code': 'fr', 'name': 'FR'}, 'messages': {'x.acme.tab': 'Qualite'}})
    out = cli(capsys, 'lang', 'check', '--plugin', folder, code=1)               # a language only a plugin has needs every text
    assert any(e['key'] == 'cli.config.help' for e in out['packs'][1]['errors'] if e['kind'] == 'missing')


def test_an_unusable_manifest_is_said_without_looping(tmp_path, monkeypatch, capsys):
    folder = plugin_folder(tmp_path, monkeypatch, en={'x.acme.tab': 'Quality'})
    (folder / 'plugin.yaml').write_text('requires: nonsense\n')
    assert 'x.acme.tab' not in i18n.packs()['en']['messages']


def test_a_pack_gives_the_tool_another_name_everywhere(monkeypatch):
    refused = i18n.msg('msg.op.worker_version', name='w', needed='1.0.0', host='pc')
    assert 'agent-fleet' in i18n.render(refused, 'en') and 'agent-fleet' in i18n.render(refused, 'ja')
    i18n.user_dir().mkdir(parents=True, exist_ok=True)
    pack = {'meta': {'code': 'en', 'name': 'English'}, 'messages': {'ui.app.name': 'My Fleet'}}
    assert i18n.check(pack, merge=False)['errors'] == []
    write(i18n.user_dir() / 'en.json', pack)
    assert 'Update My Fleet on pc' in i18n.render(refused, 'en') and 'agent-fleet' not in i18n.render(refused, 'en')
    assert 'agent-fleet' in i18n.render(refused, 'ja')                       # each shipped language has its own name
    assert i18n.t('cli.dispatcher.tend.stopped_here').endswith('run agent-fleet resume --all')      # commands keep theirs
    assert i18n.status_i18n()['overrides'] == {'en': {'ui.app.name': 'My Fleet'}}
    assert i18n.render({'t': 'msg.op.worker_version', 'a': {'app': 'given'}}, 'en').count('given') == 2


def test_no_text_writes_the_name_of_the_tool_out():
    for path in sorted(i18n.SHIPPED.glob('*/*.json')):
        texts = json.loads(path.read_text(encoding='utf-8'))
        # the mark a session recognizes a notice by stays the same under any name
        assert not [k for k, v in texts.items() if 'agent-fleet' in v and k != i18n.APP_KEY and not k.startswith('cli.live.notice.header')], path


def test_a_translation_may_write_the_name_out():
    pack = french(**{'ui.worker_panel.version_old': 'Ancienne version : {host}'})
    assert i18n.check(pack, merge=False)['errors'] == []
