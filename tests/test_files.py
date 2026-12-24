"""The listings of the input and output folders and the contents of files seen on the page: only what changed is sent, and only files in the allowed places are sent, only at the request of the owner."""
import json
import os
import time

import pytest

from helpers import Artifact, idle_updater, page_waits, write_def
from agent_fleet import config, dispatcher, files, i18n, live, names, ops, page, parts
from agent_fleet.i18n import t
from test_dispatcher import JOB, begin, run  # noqa: F401 (run is the test setup)
from test_page import GUEST, OWNER, PAGE, item, row


@pytest.fixture
def shown(run, tmp_path, monkeypatch):
    """Register a run with input and output on the page. Scans run in the same process with no interval."""
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN_MODE', 'inline')
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN', '0')
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN_CHANGED', '0')
    monkeypatch.setattr(files, 'SCAN_REST', 0)
    monkeypatch.setattr(files, 'SCAN_REST_CHANGED', 0)
    shared = tmp_path / 'shared'
    source = shared / 'projects/in'
    (source / 'sub').mkdir(parents=True)
    (source / 'a.md').write_text('# \u898b\u51fa\u3057\n')
    (source / 'sub/b.txt').write_text('\u672c\u6587')
    run_id = begin(write_def(shared, 'projects/run-files', **dict(JOB, name='files-test', input={'dir': 'shared:projects/in'})))
    page.register_page(PAGE, owner=OWNER, add=[run_id])
    return run_id, source, shared / 'projects/dispatcher-out'


def tree(db, run_id, root='in'):
    """Build the listing the same way as lib/files.ts of the page does."""
    ids = db.data('runs/' + run_id)['parts']
    rows = {r[0]: r for r in db.assets[ids['f' + root]]['rows']}
    head = db.assets[ids[f'f{root}d']]
    for path in head['del']:
        del rows[path]
    rows |= {r[0]: r for r in head['set']}
    assert len(rows) == head['count']
    return head, dict(sorted(rows.items()))


def open_(run_id, target, **fields):
    return item(run_id, 'file.open', target, **fields)


def reply(db, op_id='op-open-000001', viewer=OWNER):
    return (db.data(f'status/{viewer}') or {}).get(op_id)


def show(db, run_id, target, op_id='op_open_000001', viewer=OWNER):
    """Open a file on the page and return the reply and the content."""
    db.apply(PAGE, row(viewer, **{op_id: open_(run_id, target)}))
    db.apply(PAGE)
    found = reply(db, op_id.replace('_', '-'), viewer)
    return found, db.assets.get((found or {}).get('asset'))


def later(path, text, seconds=5):
    path.write_text(text)
    os.utime(path, (time.time() + seconds,) * 2)


# ---- listing ----

def test_tree_lists_names_without_reading_contents(shown, monkeypatch):
    run_id, source, out = shown
    (source / 'empty').mkdir()
    (source / '.git').mkdir()
    (source / '.git/config').write_text('secret')
    (source / '.env').write_text('TOKEN=x')
    (source / 'link').symlink_to('/etc')
    (source / 'locked.txt').write_text('x')
    (source / 'locked.txt').chmod(0)          # an unreadable file is listed too
    db = Artifact()
    db.apply(PAGE)
    head, rows = tree(db, run_id)
    assert list(rows) == ['.env', '.git/', 'a.md', 'empty/', 'link', 'locked.txt', 'sub/b.txt']
    assert [r[3] if len(r) > 3 else '' for r in rows.values()] == ['h', 'h', '', 'e', 'l', '', '']
    assert rows['sub/b.txt'][1] == len('\u672c\u6587'.encode()) and head['state'] == 'ok' and head['more'] is False
    assert tree(db, run_id, 'out')[0]['state'] in ('ok', 'missing')


def test_only_changes_are_uploaded(shown):
    run_id, source, _ = shown
    for i in range(500):
        (source / f'f{i:04d}.txt').write_text('x')
    db = Artifact()
    db.apply(PAGE)
    before = db.data('runs/' + run_id)['parts']
    (source / 'new.txt').write_text('new')
    (source / 'f0001.txt').unlink()
    later(source / 'f0002.txt', 'xy')
    db.apply(PAGE)
    after = db.data('runs/' + run_id)['parts']
    assert after['fin'] == before['fin'] and after['find'] != before['find']
    head, rows = tree(db, run_id)
    assert len(db.assets[after['find']]['set']) == 2 and head['del'] == ['f0001.txt']
    assert 'new.txt' in rows and rows['f0002.txt'][1] == 2 and len(rows) == 502
    count = len(db.assets)
    assert db.apply(PAGE) == [] and len(db.assets) == count      # with no change, a scan sends nothing


def test_many_changes_rebuild_the_whole_tree(shown):
    run_id, source, _ = shown
    db = Artifact()
    db.apply(PAGE)
    before = db.data('runs/' + run_id)['parts']
    for i in range(parts.TREE_LOOSE + 1):
        (source / f'n{i:04d}.txt').write_text('x')
    db.apply(PAGE)
    after = db.data('runs/' + run_id)['parts']
    assert after['fin'] != before['fin'] and len(tree(db, run_id)[1]) == parts.TREE_LOOSE + 3


def test_size_changes_wait_longer_than_added_files(shown, monkeypatch):
    run_id, source, _ = shown
    db = Artifact()
    db.apply(PAGE)
    page_waits(monkeypatch, GAP=0, LOOSE_GAP=1000)
    later(source / 'a.md', '# \u5909\u66f4\u5f8c\u306e\u898b\u51fa\u3057\n')
    assert db.apply(PAGE) == []
    (source / 'added.md').write_text('x')
    assert db.apply(PAGE) == ['runs/' + run_id]


def test_tree_is_kept_while_the_cache_is_missing(shown, monkeypatch):
    run_id, source, _ = shown
    db = Artifact()
    db.apply(PAGE)
    before = db.data('runs/' + run_id)['parts']
    files.forget(run_id)
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN_MODE', 'off')
    page_waits(monkeypatch, LOOSE_GAP=0)
    db.apply(PAGE)
    after = db.data('runs/' + run_id)['parts']
    assert [after[n] for n in ('fin', 'find')] == [before[n] for n in ('fin', 'find')]


def test_walk_stops_at_the_limit_and_says_so(tmp_path):
    for i in range(5):
        (tmp_path / f'd{i}').mkdir()
        (tmp_path / f'd{i}/x.txt').write_text('x')
    (tmp_path / 'top.txt').write_text('x')
    found = files.walk(tmp_path, limit=3)
    assert found['more'] and len(found['lines']) == 3 and any('top.txt' in line for line in found['lines'])
    assert files.walk(tmp_path / 'none')['state'] == 'missing'


def test_scan_interval_follows_the_time_it_took(shown, monkeypatch):
    run_id, _, _ = shown
    q, calls, now = dispatcher.open_queue(run_id), [], time.time()
    monkeypatch.setattr(files, 'SCAN_REST', 20)
    monkeypatch.setattr(files, 'SCAN_REST_CHANGED', 5)
    monkeypatch.setattr(files, 'scan', lambda q: calls.append(1))
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN', '30')
    monkeypatch.setenv('AGENT_FLEET_PAGE_SCAN_CHANGED', '10')
    files.forget(run_id)
    for ago, took, changed, expected in ((200, 15, False, 0), (301, 15, False, 1), (60, 15, True, 0), (76, 15, True, 1), (29, 0, False, 0), (11, 0, True, 1)):
        calls.clear()
        files.refresh(q, now - ago, took, changed, [])
        assert len(calls) == expected, (ago, took, changed)
        files.forget(run_id)


# ---- contents ----

def test_owner_opens_a_file_in_two_rounds(shown):
    run_id, _, _ = shown
    db = Artifact()
    db.apply(PAGE)
    db.round(PAGE, row(OWNER, op_open_000001=open_(run_id, 'in:a.md')))
    assert reply(db)['state'] == 'accepted' and not reply(db)['asset']
    out = db.round(PAGE)
    assert out['why'][0] == t('cli.live.why.files') and len(out['upload']) == 1
    found = reply(db)
    assert found['state'] == 'applied' and db.assets[found['asset']] == {'text': '# \u898b\u51fa\u3057\n', 'encoding': 'UTF-8'}
    assert ops.Store(dispatcher.open_queue(run_id)).accepted() == []      # nothing is left in the ledger


def test_same_content_is_not_sent_again_and_old_assets_go_away(shown):
    run_id, source, _ = shown
    db = Artifact()
    first, content = show(db, run_id, 'in:a.md')
    again, _ = show(db, run_id, 'in:a.md', 'op_open_000002')
    assert again['asset'] == first['asset'] and reply(db) is None       # reopening drops the previous reply
    later(source / 'a.md', '# \u65b0\u3057\u3044\u5185\u5bb9\n')
    new, content = show(db, run_id, 'in:a.md', 'op_open_000003')
    assert new['asset'] != first['asset'] and content['text'] == '# \u65b0\u3057\u3044\u5185\u5bb9\n' and new['mtime'] > first['mtime']
    idle_updater(live, PAGE)
    db.apply(PAGE)
    assert first['asset'] not in db.assets and new['asset'] in db.assets


def test_update_of_an_opened_file_is_shown_without_waiting(shown, monkeypatch):
    run_id, source, _ = shown
    db = Artifact()
    show(db, run_id, 'in:a.md')
    page_waits(monkeypatch, GAP=1000, LOOSE_GAP=1000)
    later(source / 'sub/b.txt', '\u958b\u3044\u3066\u3044\u306a\u3044\u30d5\u30a1\u30a4\u30eb')
    assert db.apply(PAGE) == []
    later(source / 'a.md', '\u66f4\u65b0')
    assert db.apply(PAGE) == ['runs/' + run_id]
    assert tree(db, run_id)[1]['a.md'][1] == len('\u66f4\u65b0'.encode())
    assert db.apply(PAGE) == []          # one update is told only once


def test_only_the_owner_gets_contents(shown):
    run_id, _, _ = shown
    db = Artifact()
    found, content = show(db, run_id, 'in:a.md', viewer=GUEST)
    assert found['state'] == 'rejected' and i18n.key_of(found['result']) == 'msg.page.reject.owner_only' and content is None
    found, content = show(db, run_id, 'in:a.md', 'op_open_000002')
    assert content and found['asset'] not in json.dumps([db.data('runs/' + run_id), db.data(f'status/{GUEST}')])


def test_pasted_text_cannot_open_files(shown):
    run_id, _, _ = shown
    page.paste(PAGE, json.dumps({'id': 'op-paste-00001', 'data': open_(run_id, 'in:a.md')}, ensure_ascii=False))
    assert live.load_memory(PAGE)['opens'] == {}


@pytest.mark.parametrize('target', ['in:../run-files/job.yaml', 'in:sub/../../run-files/job.yaml', 'in:/etc/passwd', 'in:', 'in:./a.md', 'in:sub//b.txt', 'etc:passwd',
                                    'a.md', 'in:a.md\x00', 'in:' + 'x' * 1100, None, ['in:a.md']])
def test_targets_outside_the_folders_are_refused(shown, target):
    run_id, _, _ = shown
    with pytest.raises(files.Unreadable) as caught:
        files.read(dispatcher.open_queue(run_id), target)
    assert caught.value.why == 'denied'


def test_links_are_not_followed(shown, tmp_path):
    run_id, source, _ = shown
    (tmp_path / 'outside').mkdir()
    (tmp_path / 'outside/x.txt').write_text('\u5916\u306e\u30d5\u30a1\u30a4\u30eb')
    (source / 'file-link.txt').symlink_to(tmp_path / 'outside/x.txt')
    (source / 'dir-link').symlink_to(tmp_path / 'outside')
    os.mkfifo(source / 'pipe.txt')
    q = dispatcher.open_queue(run_id)
    for target in ('in:file-link.txt', 'in:dir-link/x.txt', 'in:pipe.txt'):
        with pytest.raises(files.Unreadable) as caught:
            files.read(q, target)
        assert caught.value.why in ('denied', 'gone'), target
    db = Artifact()
    found, content = show(db, run_id, 'in:dir-link/x.txt')
    assert found['state'] == 'failed' and content is None and '\u5916\u306e\u30d5\u30a1\u30a4\u30eb' not in json.dumps(db.assets, ensure_ascii=False)


@pytest.mark.parametrize('name', ['.env', '.env.local', 'prod.env', '.ssh/config', '.git/config', 'server.pem', 'SERVER.KEY', 'id_rsa', 'credentials.json', 'secrets.yaml', 'auth.json'])
def test_files_that_may_hold_secrets_are_withheld(shown, name):
    run_id, source, _ = shown
    path = source / name
    path.parent.mkdir(exist_ok=True)
    path.write_text('SECRET=1')
    db = Artifact()
    found, content = show(db, run_id, 'in:' + name)
    assert (found['state'], found['why']) == ('failed', 'withheld') and content is None and 'SECRET=1' not in json.dumps(db.assets)


def test_private_key_in_an_ordinary_file_is_withheld(shown):
    run_id, source, _ = shown
    (source / 'note.txt').write_text('\u30e1\u30e2\n-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\nxxxx')
    with pytest.raises(files.Unreadable) as caught:
        files.read(dispatcher.open_queue(run_id), 'in:note.txt')
    assert caught.value.why == 'withheld'


def test_reasons_are_told_apart(shown):
    run_id, source, _ = shown
    (source / 'big.txt').write_bytes(b'x' * (files.MAX_BYTES + 1))
    (source / 'zip.txt').write_bytes(b'PK\x03\x04' + bytes(100))
    (source / 'locked.txt').write_text('x')
    (source / 'locked.txt').chmod(0)
    q, found = dispatcher.open_queue(run_id), {}
    for name in ('big.txt', 'zip.txt', 'none.txt', 'sub', 'a.md/x', 'locked.txt'):
        with pytest.raises(files.Unreadable) as caught:
            files.read(q, 'in:' + name)
        found[name] = caught.value.why
        assert str(source) not in str(caught.value)
    expected = {'big.txt': 'large', 'zip.txt': 'binary', 'none.txt': 'gone', 'sub': 'dir', 'a.md/x': 'gone', 'locked.txt': 'error'}
    assert found == expected or os.geteuid() == 0


@pytest.mark.parametrize('data,encoding', [
    ('\u65e5\u672c\u8a9e\u3001\u30ab\u30ca'.encode(), 'UTF-8'), ('\u65e5\u672c\u8a9e'.encode('utf-8-sig'), 'UTF-8 (BOM)'), ('\u65e5\u672c\u8a9e'.encode('utf-16'), 'UTF-16'),
    ('\u65e5\u672c\u8a9e\u3001\u30ab\u30bf\u30ab\u30ca\u306e\u6587\u3002\u2460'.encode('cp932'), 'Shift_JIS (CP932)'), ('\u65e5\u672c\u8a9e\u3001\u30ab\u30bf\u30ab\u30ca\u306e\u6587\u3002'.encode('euc_jp'), 'EUC-JP'), ('\u65e5\u672c\u8a9e'.encode('iso2022_jp'), 'ISO-2022-JP'), (b'', 'UTF-8')])
def test_encodings(data, encoding):
    text, label = files.decode(data)
    assert label == encoding and (not data or text.startswith('\u65e5\u672c\u8a9e'))


def test_display_can_be_turned_off(shown, tmp_path):
    run_id, _, _ = shown
    db = Artifact()
    folder = write_def(tmp_path / 'shared', 'projects/run-off', **dict(JOB, name='off-test', input={'dir': 'shared:projects/in'}, page={'files': False}))
    off = begin(folder)
    page.register_page(PAGE, add=[off])
    found, content = show(db, off, 'in:a.md')
    assert (found['why'] if found else 'off') == 'off' and content is None
    assert not {'fin', 'find', 'fout', 'foutd'} & set(db.data('runs/' + off)['parts']) and db.status_job(off)['files'] is False
    assert db.status_job(run_id)['files'] is True
    with pytest.raises(ValueError, match='page.files'):
        begin(write_def(tmp_path / 'shared', 'projects/run-bad', **dict(JOB, page={'files': 'no'})))


def test_number_of_kept_files_is_limited(shown, monkeypatch):
    run_id, source, _ = shown
    monkeypatch.setattr(live, 'OPEN_KEEP', 3)
    db = Artifact()
    for i in range(5):
        (source / f'k{i}.txt').write_text(f'\u4e2d\u8eab {i}')
        show(db, run_id, f'in:k{i}.txt', f'op_keep_00000{i}')
        db.apply(PAGE, row(OWNER))
    memory = live.load_memory(PAGE)
    assert len(memory['opens']) == 3 and len(memory['files']) == 3 and set(db.data(f'status/{OWNER}')) == {f'op-keep-00000{i}' for i in (2, 3, 4)}


def test_removed_run_takes_opened_files_away(shown):
    run_id, _, _ = shown
    db = Artifact()
    found, _ = show(db, run_id, 'in:a.md')
    page.register_page(PAGE, remove=[run_id])
    db.apply(PAGE)
    with live.editing(PAGE) as memory:
        assert memory['files'] == {} and memory['opens'] == {}
    idle_updater(live, PAGE)
    db.apply(PAGE)
    assert found['asset'] not in db.assets


def test_a_lost_upload_file_fails_instead_of_waiting_forever(shown):
    run_id, _, _ = shown
    db = Artifact()
    db.apply(PAGE)
    db.round(PAGE, row(OWNER, op_open_000001=open_(run_id, 'in:a.md')))
    for path in page._folder(PAGE).glob('*.txt'):   # the packed files that are uploaded
        path.unlink()
    db.apply(PAGE)
    assert (reply(db)['state'], reply(db)['why']) == ('failed', 'error')


def test_session_is_woken_only_by_changes_after_the_updater_ended(shown, monkeypatch, tmp_path):
    """Sending folder listings does not count a written status as "not yet on the page". A change after the updater ended sends a notification asking to start it."""
    run_id, _, _ = shown
    monkeypatch.setattr(live, 'notify_target', lambda: 'sid-1')
    monkeypatch.setattr(live.notifier, 'find', lambda target: ('lead', ''))
    sent = []
    monkeypatch.setattr(live.notifier, 'send', lambda name, text: sent.append(text) or (True, ''))
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    dispatcher.tend(run_id)
    q = dispatcher.open_queue(run_id)
    first = q.view()[0]['id']
    q.ledger.heartbeat('w-a', {'alive': True, 'usage': {}, 'hold': '', 'running': {}})
    q.start(first, 'w-a')
    db = Artifact()
    db.apply(PAGE)
    with live.editing(PAGE) as memory:
        memory['updater']['stopped'] = {'reason': 'no change', 'report': ''}
    dispatcher.tend(run_id)
    assert sent == []                                    # the start is already on the page
    q.set(first, 'w-a', 'paused', memo='x')
    dispatcher.tend(run_id)
    assert len(sent) == 1 and t('cli.live.notice.start', tool=names.TOOL, pages=PAGE) in sent[0] and PAGE in sent[0]


# ---- openers ----

DOCX = b'PK\x03\x04' + bytes(100)


def opener(tmp_path, body, name='office', runs=None, **keys):
    """A plugin folder with one declared opener whose command is a shell script."""
    folder = tmp_path / f'plugin-{name}'
    (folder / 'openers').mkdir(parents=True, exist_ok=True)
    (folder / 'convert').write_text('#!/bin/sh\n' + body + '\n')
    (folder / 'convert').chmod(0o755)
    given = {'id': name, 'match': ['*.docx', '*.txt'], 'command': './convert', 'as': 'markdown'} | keys
    (folder / f'openers/{name}.yaml').write_text(json.dumps(given))
    if runs:
        (folder / 'plugin.yaml').write_text(json.dumps({'runs': runs}))
    config.set_value('plugin_dirs', [*(config.get('plugin_dirs') or []), str(folder)])
    return folder


def why_of(run_id, target, **kwargs):
    with pytest.raises(files.Unreadable) as caught:
        files.read(dispatcher.open_queue(run_id), target, **kwargs)
    return caught.value.why


def test_an_opener_turns_a_binary_file_into_text(shown, tmp_path):
    run_id, source, _ = shown
    opener(tmp_path, 'echo "# $(basename "$1")"', label='Office documents')
    (source / 'R.DOCX').write_bytes(DOCX)
    db = Artifact()
    found, content = show(db, run_id, 'in:R.DOCX')
    assert (found['state'], found['via'], found['format'], found['size']) == ('applied', 'office', 'markdown', len(DOCX))
    assert content == {'text': '# R.DOCX\n', 'encoding': 'UTF-8'}
    assert db.status_job(run_id)['openers'] == [{'id': 'office', 'label': 'Office documents', 'match': ['*.docx', '*.txt'], 'text_too': False}]
    found, content = show(db, run_id, 'in:sub/b.txt', 'op_open_000002')      # a text file is shown as it is
    assert (found['via'], found['format']) == ('', '') and content['text'] == '\u672c\u6587'


def test_text_too_large_files_and_python_openers(shown, tmp_path):
    run_id, source, _ = shown
    folder = tmp_path / 'py'
    folder.mkdir()
    (folder / 'up.py').write_text(
        'from agent_fleet.plugins.openers import Opener\n'
        'class Up(Opener):\n'
        "    id, patterns, text_too = 'up', ('*.txt',), True\n"
        '    def open(self, path):\n'
        "        return {'text': open(path, 'rb').read(8).decode().upper(), 'format': 'text'}\n"
        'OPENERS = [Up()]\n')
    config.set_value('plugin_dirs', [str(folder)])
    (source / 'n.txt').write_text('abc')
    (source / 'big.txt').write_bytes(b'a\n' * files.MAX_BYTES)
    q = dispatcher.open_queue(run_id)
    assert files.read(q, 'in:n.txt')['text'] == 'ABC'
    assert files.read(q, 'in:big.txt')['via'] == 'up'
    opener(tmp_path, 'echo converted', match=['*.pdf', '*.log'])
    (source / 'big.pdf').write_bytes(b'%PDF-' + bytes(files.MAX_BYTES))
    (source / 'big.log').write_bytes(b'a\n' * files.MAX_BYTES)
    assert files.read(q, 'in:big.pdf')['text'] == 'converted\n'
    assert why_of(run_id, 'in:big.log') == 'large'       # text: not what an opener without text_too is for


def test_an_opener_is_not_run_for_withheld_names_or_links(shown, tmp_path):
    run_id, source, _ = shown
    opener(tmp_path, f'touch {tmp_path}/ran', match=['*'], text_too=True)
    (source / '.env').write_text('A=1')
    (source / 'key.pem').write_text('x')
    (tmp_path / 'outside.docx').write_bytes(DOCX)
    (source / 'link.docx').symlink_to(tmp_path / 'outside.docx')
    (source / 'note.docx').write_text('-----BEGIN ' + 'PRIVATE KEY-----')
    assert [why_of(run_id, 'in:' + n) for n in ('.env', 'key.pem', 'link.docx', 'note.docx')] == ['withheld', 'withheld', 'denied', 'withheld']
    assert not (tmp_path / 'ran').exists()


@pytest.mark.parametrize('body,keys,why', [
    ('sleep 30', {'timeout': 0.5}, 'error'),
    ('head -c 1100000 /dev/zero | tr "\\0" a', {}, 'large'),
    ('echo "-----BEGIN RSA PRIVATE" "KEY-----"', {}, 'withheld'),
    ('exit 3', {}, 'error'),
    ('true', {'command': 'no-such-command-here'}, 'error'),
])
def test_opener_failures(shown, tmp_path, body, keys, why):
    run_id, source, _ = shown
    opener(tmp_path, body, **keys)
    (source / 'a.docx').write_bytes(DOCX)
    begun = time.monotonic()
    assert why_of(run_id, 'in:a.docx') == why
    assert time.monotonic() - begun < 10


def test_openers_apply_to_matching_runs_and_are_listed(shown, tmp_path):
    run_id, source, _ = shown
    opener(tmp_path, 'echo other', name='other', runs=['other-*'])
    (source / 'a.docx').write_bytes(DOCX)
    assert why_of(run_id, 'in:a.docx') == 'binary'
    db = Artifact()
    db.apply(PAGE)
    assert 'openers' not in db.status_job(run_id)
    opener(tmp_path, 'echo one')
    later_one = tmp_path / 'again'
    opener(later_one, 'echo two')
    assert files.read(dispatcher.open_queue(run_id), 'in:a.docx')['text'] == 'two\n'
    rows = dispatcher.plugins_listing()['openers']
    assert [r['name'] for r in rows] == ['other', 'office', 'office']
    assert rows[2]['replaced'] == [rows[1]['path']] and 'replaced' not in rows[1]
