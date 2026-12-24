import json
import subprocess
import time

from helpers import make, status
from agent_fleet import dispatcher, probe
from agent_fleet.supervisor import supervise


def stream(now):
    info = {'rateLimitType': 'five_hour', 'isUsingOverage': False, 'unifiedWindows': {
        'five_hour': {'utilization': 0.45, 'resetsAt': int(now) + 3600, 'status': 'allowed'},
        'seven_day': {'utilization': 0.4, 'resetsAt': int(now) + 86400, 'status': 'allowed'}}}
    return json.dumps({'type': 'rate_limit_event', 'rate_limit_info': info}) + '\n' + json.dumps({'type': 'result', 'is_error': False})


def fake(stdout='', stderr='', code=0):
    calls = []
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    run.calls = calls
    return run


def test_probe_reads_login_stream(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    now = time.time()
    run = fake(stream(now))
    usage, error = probe.probe({'engine': 'claude', 'account': 'login'}, run=run, now=now)
    assert error == '' and usage['five_hour']['pct'] == 45 and usage['seven_day']['pct'] == 40
    assert run.calls[0][0][:2] == ['claude', '-p'] and 'haiku' in run.calls[0][0]


def test_probe_reads_sidecar_limits(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    now = time.time()
    out = json.dumps({'status': 'ok', 'limits': {'observed_at': '2026-12-18T16:31:29+09:00', 'windows': {
        'five_hour': {'used_percent': 31.0, 'resets_at': '2099-01-01T00:00:00+09:00', 'status': 'allowed'}}, 'using_extra_usage': False}})
    run = fake(out)
    usage, error = probe.probe({'engine': 'sidecar', 'account': 'jiro'}, run=run, now=now)
    assert error == '' and usage['five_hour']['pct'] == 31.0
    assert run.calls[0][0][0].endswith('sidecar-agent') and '--account' in run.calls[0][0] and 'jiro' in run.calls[0][0]


def test_probe_reports_reason(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    usage, error = probe.probe({'engine': 'claude', 'account': 'login'}, run=fake('', 'boom\nlogin required', 1), now=time.time())
    assert usage is None and error == 'login required'
    def slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)
    usage, error = probe.probe({'engine': 'claude', 'account': 'login'}, run=slow, now=time.time())
    assert usage is None and error == {'t': 'msg.usage.probe_timeout', 'a': {}}
    assert probe.probe({'engine': 'shell'}) == (None, '')


def test_supervisor_probes_at_start_and_records_failure(tmp_path, monkeypatch):
    q = make(tmp_path, monkeypatch, name='probe-test', tasks={'list': [{'id': 't1'}]}, assignment={'claim_settle_seconds': 0},
             runners=[{'name': 'w', 'host': 'host1', 'engine': 'shell', 'usage_cap': 'none'}], engine_command='true', done={})
    calls = []
    def prober(runner):
        calls.append(time.time())
        return None, 'login required'
    supervise(q, 'w', usage_reader=lambda r: None, prober=prober, poll_seconds=.001, max_cycles=3)
    assert len(calls) == 1                       # once at the start; not read again within the interval
    data = status.build_status(q)
    usage = [r for r in data['runners'] if r['name'] == 'w'][0]['usage']
    assert usage['error'] == 'login required' and usage['read_at']


def test_session_reads_pretty_printed_json_from_sidecar():
    from agent_fleet.plugins import engines
    _session = engines.get('sidecar').collect
    text = 'log\n' + json.dumps({'status': 'ok', 'session_id': 'abc', 'cost_usd': 0.0097, 'limits': {'w': [{'x': 1}]}}, indent=2) + '\n'
    assert _session(text) == {'session': 'abc', 'cost_usd': 0.0097}
    assert _session('{"type":"result","total_cost_usd":0.5,"session_id":"x"}\n"s"\n12\n{"usage":{"a":1}}') == {'session': 'x', 'cost_usd': 0.5, 'tokens': {'a': 1}}
