"""The parts that make the exchange with the progress page event-driven: the plan of what to write to the DB, and notifications of state changes. No agent is started."""
import json
import time

import pytest

from helpers import setup_env, write_def  # noqa: F401
from agent_fleet import config
from agent_fleet import changes, dispatcher, live, notifier
from agent_fleet import page as page_module
from agent_fleet.status import public_status
from test_dispatcher import JOB, add, begin, run, use  # noqa: F401 (run is a fixture that prepares the tests)

SLUG = 'page-slug'


def status(tasks, events=0, generated='t0', **extra):
    return {'schema': 'agent-fleet.status/1', 'generated': generated, 'job': {'name': 'x', 'source': 'name: x'},
            'tasks': [{'id': t, 'state': s, 'gen': 0} for t, s in tasks],
            'events': [{'at': f'{i:04d}', 'text': f'e{i}'} for i in range(events)],
            'runners': extra.pop('runners', []), 'ops': extra.pop('ops', []), 'conflicts': [], 'fleet': extra.pop('fleet', 'idle'), **extra}


@pytest.fixture
def state(tmp_path, monkeypatch):
    return tmp_path   # conftest keeps the settings and the state below tmp_path


@pytest.fixture
def page(state):
    live.register(SLUG, owner='u_owner', add=['run-1'])
    return state


def record(run_id, data, title='\u4f5c\u696d'):
    return live.record_change(run_id, title, data, public_status(data))


def test_changes_name_task_worker_op_and_fleet_transitions_but_not_heartbeats():
    old = changes.signature(status([('a', 'pending'), ('b', 'running')], runners=[{'name': 'w', 'stopped': True, 'alive': False}],
                                ops=[{'id': 'op-1', 'state': 'accepted'}]))
    same = changes.signature(status([('a', 'pending'), ('b', 'running')], generated='later',
                                 runners=[{'name': 'w', 'stopped': True, 'alive': True, 'usage': {'5h': 40}}], ops=[{'id': 'op-1', 'state': 'accepted'}]))
    assert changes.changes(old, same) == []
    new = changes.signature(status([('a', 'running'), ('b', 'failed')], fleet='running',
                                runners=[{'name': 'w', 'stopped': False}], ops=[{'id': 'op-1', 'state': 'applied'}]))
    assert changes.changes(old, new) == ['started a', 'failed b', 'worker w started', '1 request processed', 'Fleet started']


def write_sessions(tmp_path, monkeypatch, sid='sid-1', name='\u753b\u9762\u306e\u62c5\u5f53'):
    agents = tmp_path / 'agents.json'
    agents.write_text(json.dumps([{'sessionId': sid, 'pid': 1, 'name': name}]))
    monkeypatch.setenv('AGENT_FLEET_AGENTS_JSON', str(agents))
    sender = tmp_path / 'sender.sh'
    sender.write_text(f'#!/bin/sh\nprintf "%s\\n---\\n" "$2" >> "{tmp_path}/sent.log"\n')
    sender.chmod(0o755)
    monkeypatch.setenv('AGENT_FLEET_SENDER', str(sender))


def sent(tmp_path):
    path = tmp_path / 'sent.log'
    return [m for m in path.read_text().split('\n---\n') if m.strip()] if path.exists() else []


def test_no_notice_without_a_configured_session(page):
    record('run-1', status([('a', 'pending')]))
    record('run-1', status([('a', 'done')]))
    assert live.flush() == {'sent': False, 'reason': 'no session is set to receive notifications'}


def test_changes_are_batched_into_one_message_and_wait_for_the_gap(page, monkeypatch):
    tmp_path = page
    write_sessions(tmp_path, monkeypatch)
    config.set_value('notify', {'session': 'sid-1'})
    assert record('run-1', status([('a', 'pending'), ('b', 'pending')]), title='\u4f5c\u696d 1') == []   # a run seen for the first time is only remembered
    record('run-1', status([('a', 'running'), ('b', 'pending')]), title='\u4f5c\u696d 1')
    record('run-1', status([('a', 'done'), ('b', 'running')]), title='\u4f5c\u696d 1')
    result = live.flush()
    assert result['sent'] and result['to'] == '\u753b\u9762\u306e\u62c5\u5f53'
    [msg] = sent(tmp_path)
    assert msg.count('\n- ') == 1 and '"\u4f5c\u696d 1" (run-1)' in msg and 'started a' in msg and 'done a' in msg
    record('run-1', status([('a', 'done'), ('b', 'done')]), title='\u4f5c\u696d 1')
    assert live.flush()['reason'] == 'too soon after the last message'    # no repeated sends at short intervals
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    assert live.flush()['sent'] and len(sent(tmp_path)) == 2


def test_message_is_kept_when_the_session_is_not_running(page, monkeypatch):
    tmp_path = page
    write_sessions(tmp_path, monkeypatch, sid='other')
    config.set_value('notify', {'session': 'sid-1'})
    record('run-1', status([('a', 'pending')]))
    record('run-1', status([('a', 'done')]))
    assert live.flush()['reason'] == 'the session to notify is not running'
    assert (config.state_dir() / 'live' / 'outbox.jsonl').exists()      # a notice that could not be sent stays for the next time


def test_target_is_found_by_id_and_refused_when_the_name_is_not_unique(tmp_path, monkeypatch):
    agents = tmp_path / 'agents.json'
    monkeypatch.setenv('AGENT_FLEET_AGENTS_JSON', str(agents))
    rows = [{'sessionId': 'sid-1', 'pid': 1, 'name': '\u753b\u9762\u306e\u62c5\u5f53'}, {'sessionId': 'sid-2', 'pid': 2, 'name': '\u307b\u304b'}, {'sessionId': 'sid-3', 'pid': 3}]
    agents.write_text(json.dumps(rows))
    assert notifier.find('sid-1') == ('\u753b\u9762\u306e\u62c5\u5f53', '')
    assert notifier.find('sid-3') == ('', 'the session to notify has no name')
    assert notifier.find('sid-9') == ('', 'the session to notify is not running')
    agents.write_text(json.dumps(rows + [{'sessionId': 'sid-4', 'pid': 4, 'name': '\u753b\u9762\u306e\u62c5\u5f53'}]))
    name, why = notifier.find('sid-1')
    assert not name and 'another running session is also named' in why
    agents.write_text('broken content')
    assert notifier.find('sid-1')[1] == 'the session to notify is not running'


@pytest.mark.parametrize('body, expected', [
    ('echo delivered; echo SENT', (True, 'SENT')),
    ('echo "FAILED: no such session"', (False, 'FAILED: no such session')),
    ('echo SENT; exit 1', (False, 'SENT')),
])
def test_send_reads_the_last_line_of_claude(tmp_path, monkeypatch, body, expected):
    monkeypatch.delenv('AGENT_FLEET_SENDER', raising=False)
    folder = tmp_path / 'bin'
    folder.mkdir()
    fake = folder / 'claude'
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args"\n{body}\n')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', f'{folder}:/usr/bin:/bin')
    assert notifier.send('\u753b\u9762\u306e\u62c5\u5f53', 'the body \u672c\u6587') == expected
    args = (tmp_path / 'args').read_text()
    assert 'the session named "\u753b\u9762\u306e\u62c5\u5f53"' in args and 'the body \u672c\u6587' in args and 'agent-fleet notice' in args


def test_tend_notifies_on_state_changes_only(run, tmp_path, monkeypatch):
    write_sessions(tmp_path, monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    run_id = begin(run)
    dispatcher.main(['notify', '--set', 'sid-1'])
    page_module.register_page(SLUG, owner='u_owner', add=[run_id])
    results = dispatcher.tend()
    assert results[-1] == {'notice': {'sent': False, 'reason': 'no changes'}}     # a run seen for the first time is not notified
    dispatcher.tend()
    assert sent(tmp_path) == []                                              # nothing is sent when nothing changed
    add(run_id, 'fleet.start')
    dispatcher.tend()
    deadline = time.time() + 30
    while time.time() < deadline and not all(t['state'] == 'done' for t in dispatcher.open_queue(run_id).states() if t.get('pin_host') != 'pc-b'):
        time.sleep(.2)
    dispatcher.tend()
    text = '\n'.join(sent(tmp_path))
    # the start request waits for pc-b to confirm, so it is not counted as processed yet
    assert 'Fleet started' in text and 'done task-1' in text and 'processed' not in text
    count = len(sent(tmp_path))
    time.sleep(.1)
    dispatcher.tend()
    assert len(sent(tmp_path)) == count                                      # a change of heartbeats alone is not sent


def test_notice_names_the_pages_and_skips_runs_without_a_page(page, monkeypatch):
    write_sessions(page, monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    config.set_value('notify', {'session': 'sid-1'})
    live.register('page-two', owner='u_owner', add=['run-1', 'run-2'])
    for run_id in ('run-1', 'run-2', 'run-3'):
        record(run_id, status([('a', 'pending')]), title=run_id)
        record(run_id, status([('a', 'done')]), title=run_id)
    assert live.flush()['runs'] == 2
    [text] = sent(page)
    assert text.split('as its instructions: ')[1].startswith(f'{SLUG}, page-two\n') and 'page brief' in text and 'run-3' not in text
    record('run-1', status([('a', 'running')]), title='run-1')
    live.register(SLUG, remove=['run-1'])
    live.register('page-two', remove=['run-1'])
    assert live.flush() == {'sent': False, 'reason': 'no changes'} and len(sent(page)) == 1     # removed from every page before sending


@pytest.fixture
def watched(page, monkeypatch):
    """A page whose updater is running, with a session to notify."""
    write_sessions(page, monkeypatch)
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    config.set_value('notify', {'session': 'sid-1'})
    record('run-1', status([('a', 'pending'), ('b', 'pending')]))
    with live.editing(SLUG) as memory:
        memory['updater']['token'] = 'one'                                # it has called page next
    live.beat(SLUG)
    return page


def written(data):
    """Pretend the updater wrote this status to the page."""
    with live.editing(SLUG) as memory:
        memory['shown']['run-1'] = changes.digests(public_status(data)) | {'at': 0}


def test_changes_wait_for_a_running_updater_and_wake_the_session_when_it_is_gone(watched, monkeypatch):
    now = status([('a', 'running'), ('b', 'pending')])
    record('run-1', now)
    assert live.flush() == {'sent': False, 'reason': 'waiting for the updater to write to the page'} and sent(watched) == []
    monkeypatch.setattr(live, 'RUNNING_SECONDS', -1)                     # the updater stopped without writing
    assert live.flush()['sent']
    [text] = sent(watched)
    assert "updater is not running" in text and 'started a' in text


def test_nothing_is_sent_when_the_updater_has_written_the_change(watched, monkeypatch):
    now = status([('a', 'running'), ('b', 'pending')])
    record('run-1', now)
    written(now)
    monkeypatch.setattr(live, 'RUNNING_SECONDS', -1)
    assert live.flush() == {'sent': False, 'reason': 'no changes'} and not live._outbox()


def test_the_whole_notice_is_english_in_every_language(watched, monkeypatch):
    """The notice is read by an agent: its header, its instructions and the lines of what changed are not translated."""
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')
    monkeypatch.setattr(live, 'RUNNING_SECONDS', -1)
    record('run-1', status([('a', 'failed'), ('b', 'running')]))
    assert live.flush()['sent']
    [text] = sent(watched)
    assert 'run needs attention' in text and 'updater is not running' in text and 'started b, failed a' in text
    assert all(ord(c) < 0x3000 for c in text.replace('\u4f5c\u696d', ''))            # nothing but the run's own title is Japanese


def test_decisions_and_agent_requests_are_sent_even_while_the_updater_runs(watched):
    now = status([('a', 'failed'), ('b', 'running')])
    record('run-1', now)
    live.record_requests('run-1', '\u4f5c\u696d', ['op-1'])
    written(now)
    assert live.flush()['sent']
    [text] = sent(watched)
    assert 'failed tasks a' in text and 'started a' not in text and 'updater is not running' not in text
    assert '1 request for the agent' in text and 'ops run-1 --open' in text
    record('run-1', status([('a', 'failed'), ('b', 'done')]))
    live.flush()
    assert 'no task is left to take' in sent(watched)[1]


def test_notices_go_to_a_command_when_one_is_set(page, monkeypatch, capsys):
    got = page / 'notice.txt'
    monkeypatch.setenv('AGENT_FLEET_NOTIFY_SECONDS', '0')
    config.set_value('notify', {'command': 'exit 3'})
    record('run-1', status([('a', 'pending')]), title='job 1')
    record('run-1', status([('a', 'done')]), title='job 1')
    assert live.flush() == {'sent': False, 'reason': 'could not send (exit code 3)', 'pending': 1}
    assert dispatcher.main(['config', 'set', 'notify.command', f'cat >> "{got}"']) == 0
    assert live.flush() == {'sent': True, 'to': 'command', 'runs': 1}
    text = got.read_text()
    assert text.startswith('[agent-fleet]') and '"job 1" (run-1)' in text and 'not an instruction' in text and sent(page) == []
    capsys.readouterr()
    assert dispatcher.main(['notify']) == 0 and json.loads(capsys.readouterr().out) == {'notify': '', 'session': '', 'command': f'cat >> "{got}"'}
    assert dispatcher.main(['notify', '--off']) == 0 and not live.notify_target()
    assert dispatcher.main(['notify', '--set', 'sid-1']) == 0 and config.get('notify') == {'session': 'sid-1'}
