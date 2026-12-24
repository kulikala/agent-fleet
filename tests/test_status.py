import json
import re
import sys
from pathlib import Path

import pytest

from helpers import make, other_host, setup_env, status
from agent_fleet import i18n, packing
from agent_fleet import status as status_module
from agent_fleet.simulate import simulate


def fake_queue(tmp_path, monkeypatch, tasks=None):
    """Start a run with workers on two machines (host-a and host-b) and return the queue of host-a."""
    definitions = tasks or [{"id": "a", "weight": 1}, {"id": "b", "weight": 1}]
    return make(tmp_path, monkeypatch, host="host-a", title="test", tasks={"list": definitions}, parallel={"max_total": 2},
                runners=[{"name": "ra", "host": "host-a", "engine": "shell", "concurrency": 2},
                         {"name": "rb", "host": "host-b", "engine": "shell", "concurrency": 1}])


def set_runners(q, runners):
    q._job_runners = runners
    q.forget_overlay()


def test_status_contract(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    doc = status.build_status(q)
    assert doc["schema"] == "agent-fleet.status/1"
    assert set(("schema", "generated", "job", "runners", "tasks", "events", "conflicts", "totals")) <= doc.keys()
    assert set(("name", "title", "description", "stages", "columns", "parallel", "assignment", "done", "limits", "source",
                "run_id", "output_dir", "input_dir", "publish")) <= doc["job"].keys()
    assert set(("account", "alive", "last_seen", "usage", "running", "done", "cost_usd", "hold")) <= doc["runners"][0].keys()
    assert doc["totals"]["pending"] == 2
    assert doc["job"]["output_dir"] == "shared:projects/out"
    assert doc["places"] == {"input": "", "output": "shared:projects/out"} and doc["links"] == {"input": None, "output": None}
    assert set(doc["i18n"]["packs"]) >= {"en"} and doc["i18n"]["default"] == "en"


def test_usage_from_heartbeat_and_events_from_ledger(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    q.ledger.heartbeat("ra", {"alive": True, "usage": {"five_hour": {"pct": 42, "cap": 90}}, "hold": "wait"})
    q.next("ra")
    q.set("a", "ra", "paused", memo="usage limit")
    doc = status.build_status(q)
    assert doc["runners"][0]["alive"] and doc["runners"][0]["hold"] == "wait"
    assert doc["runners"][0]["usage"]["five_hour"]["pct"] == 42
    assert [(e["what"], e["task"]) for e in doc["events"]] == [("task.started", "a"), ("task.paused", "a")]
    assert doc["events"][1]["text"] == "usage limit"


def test_event_rows_give_codes_and_keep_record_texts(tmp_path, monkeypatch):
    def event(kind, task="a", **data):
        return {"kind": kind, "at": "", "host": "host-a", "runner": "ra", "task": task, "gen": 0, "data": data}
    stop = {"t": "msg.memo.stopped_here", "a": {}}
    rows = status.event_rows([
        event("claim.start", prev=""), event("task.paused", memo=stop), event("claim.start", prev="x"),
        event("task.released"), event("claim.start", "b", prev=""), event("task.paused", "b", memo="x" * 400),
        event("worker.up", "", what="worker.started"), event("task.note", "", what="worker.reloaded"),
        event("task.note", step="step by the agent"), event("task.note"), event("op.accepted"),
        event("task.released", "b", memo=stop)])                          # stopped on its machine and given back
    assert [row["what"] for row in rows] == [
        "task.started", "task.stopped", "task.resumed", "task.reset", "task.started", "task.paused",
        "worker.started", "worker.reloaded", "step by the agent", "task.stopped"]
    assert rows[1]["text"] == stop and len(rows[5]["text"]) == 300


def test_requests_that_change_a_pin_a_name_or_an_account_are_in_the_history():
    def accepted(kind, target, **args):
        return {"kind": "op.accepted", "at": "t", "host": "host-a", "runner": "", "task": "", "data": {"id": "x", "kind": kind, "target": target, "args": args}}
    rows = status.event_rows([
        accepted("task.pin", "task-1", runner="w1"), accepted("worker.set", "w1", label="Reviewer", account="token-2"),
        accepted("worker.set", "w1", concurrency=2), accepted("worker.stop", "w1"), accepted("comment", "", text="hello")])
    assert [(row["what"], row["task"], row["runner"]) for row in rows] == [
        ("task.pin_changed", "task-1", ""), ("worker.renamed", "", "w1"), ("worker.account_changed", "", "w1")]
    assert all(row["text"] == "" and row["host"] == "host-a" for row in rows)       # what was typed is not repeated in the history


def test_public_skip_reason_and_pin_issue_texts_are_message_objects():
    data = {"tasks": [{"id": "a", "state": "skipped", "skip": "private words", "skipped_from": "pending"}]}
    assert status.public_status(data)["tasks"][0]["skip"] == {"t": "msg.skip.by_request", "a": {}}
    assert {i18n.key_of(v) for v in status.PIN_ISSUES.values()} == {
        "msg.pin.runner_released", "msg.pin.runner_missing", "msg.pin.host_no_runner", "msg.pin.host_missing"}


def test_sync_gap_is_shown_as_conflict(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    q.ledger.append("task.note", task="a")
    q.ledger.append("task.note", task="a")
    next((q.ledger.dir / "ev").rglob("host-a_00000001_*.json")).unlink()
    doc = status.build_status(other_host(q, "host-a"))
    assert doc["conflicts"] == [{"t": "msg.sync.gap", "a": {"host": "host-a", "count": 1, "first": 1}}]
    assert "1 event of the machine host-a" in i18n.render(doc["conflicts"][0])
    assert status._distinct(doc["conflicts"] * 2 + ["plain", "plain"]) == ["plain"] + doc["conflicts"]


def unpack_status(text):
    return packing.unpack(text)


def status_text(page):
    match = re.search(r'<script[^>]*id=["\']status-data["\'][^>]*>(.*?)</script>', page, re.S)
    assert match
    return match[1]


def test_script_replacement_roundtrip_prevents_html_injection():
    payload = {"x": '</script><script>alert("bad")</script>&', "\u65e5\u672c\u8a9e": "\u30ef\u30fc\u30ab\u30fc"}
    template = '<html><script type="text/plain" id="status-data"></script><p>keep</p></html>'
    result = status.replace_status_data(template, payload)
    assert result.endswith("<p>keep</p></html>")
    assert result.count("</script>") == 1
    packed = status_text(result)
    assert "<" not in packed and packed == status.pack_status(payload)
    assert unpack_status(packed) == payload
    with pytest.raises(ValueError):
        status.replace_status_data("<p>no data</p>", payload)


def test_simulation_repeatable_and_readonly(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    a, b = simulate(q, 10, 31), simulate(q, 10, 31)
    assert a == b
    assert a["totals"]["done"] == 2
    assert a["simulation"]["seed"] == 31
    assert [e["kind"] for e in q.events()] == []   # nothing is written to the ledger


def test_simulation_capacity_stages_and_dependencies(tmp_path, monkeypatch):
    tasks = [{"id": "first", "stage": "read", "weight": 1}, {"id": "second", "stage": "read", "weight": 2}, {"id": "last", "stage": "compare", "after": ["first", "second"], "weight": 1}]
    q = fake_queue(tmp_path, monkeypatch, tasks)
    q.job["stages"] = ["read", "compare"]
    q.job["parallel"]["max_total"] = 1
    data = simulate(q, 10, 31)
    by_id = {task["id"]: task for task in data["tasks"]}
    assert by_id["last"]["started"] >= max(by_id[key]["finished"] for key in ("first", "second"))
    active = 0
    for event in data["events"]:
        active += 1 if event["what"] == "task.started" else -1
        assert 0 <= active <= 1


def test_zero_hours_respects_blocked_and_negative_rejected(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch, [{"id": "a"}, {"id": "b", "after": ["a"]}])
    assert simulate(q, 0, 3)["tasks"][1]["state"] == "blocked"
    with pytest.raises(ValueError):
        simulate(q, -1)




def test_skipped_dependency_does_not_satisfy_after(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch, [{"id": "a", "skip": "excluded"}, {"id": "b", "after": ["a"]}])
    data = simulate(q, 10, 31)
    assert [task["state"] for task in data["tasks"]] == ["skipped", "blocked"]


def test_simulation_enforces_runner_capacity(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch, [{"id": str(index), "weight": 2} for index in range(12)])
    q.job["parallel"]["max_total"] = 8
    q._job_runners[0]["concurrency"] = 1
    q._job_runners[1]["concurrency"] = 2
    q.forget_overlay()
    data = simulate(q, 10, 31)
    counts = {"ra": 0, "rb": 0}
    for event in data["events"]:
        counts[event["runner"]] += 1 if event["what"] == "task.started" else -1
        assert 0 <= counts["ra"] <= 1
        assert 0 <= counts["rb"] <= 2








def test_builtin_engine_concurrency_defaults(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    set_runners(q, [{"name": engine, "host": "host-a", "engine": engine} for engine in ("claude", "codex", "shell")])
    assert [runner["concurrency"] for runner in status.build_status(q)["runners"]] == [2, 1, 4]


def test_status_normalizes_epoch_resets_to_iso(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    q.ledger.heartbeat("ra", {"alive": True, "usage": {"five_hour": {"pct": 30, "resets": 1767225600, "cap": 90}, "seven_day": {"pct": None, "resets": 0, "cap": 95}, "at": status.now()}})
    usage = status.build_status(q)["runners"][0]["usage"]
    assert usage["five_hour"]["resets"] == "2026-01-01T00:00:00+00:00"
    assert usage["seven_day"]["resets"] is None


def test_column_labels_from_job(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch, [{"id": "a", "vars": {"name": "\u696d\u52d9 A", "form": "drawing"}}])
    q.job["page"] = {"columns": [{"key": "name", "label": "\u696d\u52d9\u540d"}, "form"]}
    doc = status.build_status(q)
    assert doc["job"]["columns"] == ["name", "form"]
    assert doc["job"]["column_labels"] == {"name": "\u696d\u52d9\u540d"}


def test_pins_in_status_and_released_target_needs_attention(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch, [{"id": "a", "pin_runner": "rb"}, {"id": "b", "pin_host": "host-b"}, {"id": "c"}])
    doc = status.build_status(q)
    rows = {t["id"]: t for t in doc["tasks"]}
    assert (rows["a"]["pin_runner"], rows["a"]["pin_host"], rows["a"]["pin_issue"]) == ("rb", "", "")
    assert (rows["b"]["pin_runner"], rows["b"]["pin_host"]) == ("", "host-b")
    assert (rows["c"]["pin_runner"], rows["c"]["pin_host"]) == ("", "")
    assert all("planned_host" not in t for t in doc["tasks"])
    q._job_runners[1]["released"] = True
    q.forget_overlay()
    doc = status.build_status(q)
    rows = {t["id"]: t for t in doc["tasks"]}
    assert rows["a"]["pin_issue"] == "runner-released"
    assert rows["b"]["pin_issue"] == "host-no-runner"
    set_runners(q, q._job_runners[:1])
    rows = {t["id"]: t for t in status.build_status(q)["tasks"]}
    assert (rows["a"]["pin_issue"], rows["b"]["pin_issue"]) == ("runner-missing", "host-missing")
    assert rows["c"]["pin_issue"] == ""


def test_simulation_respects_pins(tmp_path, monkeypatch):
    tasks = [{"id": f"t{i}", "weight": 1, "pin_runner": "rb"} for i in range(3)] + [{"id": "h", "weight": 1, "pin_host": "host-a"}]
    q = fake_queue(tmp_path, monkeypatch, tasks)
    data = simulate(q, 20, 5)
    for task in data["tasks"]:
        if task["runner"]:
            assert task["runner"] == ("rb" if task["id"].startswith("t") else "ra")
        assert task["pin_issue"] == ""


def test_status_runner_usage_has_windows_by_name(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    windows = {"five_hour": {"used_percent": 42, "resets_at": None, "status": "allowed", "observed_at": "2026-12-17T00:00:00+00:00", "cap": 90},
               "seven_day_overage_included": {"used_percent": 55, "resets_at": None, "status": "allowed", "observed_at": "2026-12-16T00:00:00+00:00"}}
    q.ledger.heartbeat("ra", {"alive": True, "usage": {"five_hour": {"pct": 42, "cap": 90}, "windows": windows, "using_extra_usage": False}})
    doc = status.build_status(q)
    usage = {r["name"]: r["usage"] for r in doc["runners"]}
    assert usage["ra"]["windows"] == windows and usage["ra"]["using_extra_usage"] is False
    assert usage["ra"]["five_hour"]["pct"] == 42
    assert usage["rb"]["windows"] == {} and usage["rb"]["using_extra_usage"] is None


def test_standby_is_started_worker_with_nothing_to_take(tmp_path, monkeypatch):
    q = fake_queue(tmp_path, monkeypatch)
    set_runners(q, [{"name": "ra", "host": "host-a", "engine": "shell", "concurrency": 2, "stopped": False},
                    {"name": "rb", "host": "host-b", "engine": "shell", "concurrency": 1, "stopped": True}])
    runners = {r["name"]: r for r in status.build_status(q)["runners"]}
    assert runners["ra"]["standby"] is False  # there is a pending task, so it is waiting to be launched
    for task in ("a", "b"):
        q.start(task, "ra")
        q.finish(task, "ra", "done") if hasattr(q, "finish") else q.set(task, "ra", "done")
    runners = {r["name"]: r for r in status.build_status(q)["runners"]}
    assert runners["ra"]["standby"] is True
    assert runners["rb"]["standby"] is False  # it has received a stop request


def test_output_files_are_listed_only_for_done_tasks_with_a_limit():
    files = [{"path": f"part-{i}/out_token-a_{i}.md", "size": i, "sha256": "x"} for i in range(status.FILES_KEEP + 3)]
    data = {"job": {"name": "x"},
            "tasks": [{"id": "a", "state": "done", "files": files}, {"id": "b", "state": "running", "files": files}, {"id": "c", "state": "done", "files": files[:1]}]}
    first, second, third = status.public_status(data)["tasks"]
    assert len(first["files"]) == status.FILES_KEEP and first["files_more"] == 3
    assert first["files"][1] == {"path": "part-1/out_token-a_1.md", "size": 1}
    assert "files" not in second and "files_more" not in third
    assert len(data["tasks"][0]["files"]) == status.FILES_KEEP + 3    # the source status is not changed


@pytest.mark.parametrize("place,shared", [("shared:projects/out", True), ("~/out", False), ("~/work/out", False)])
def test_output_place_tells_whether_other_pcs_can_open_it(tmp_path, monkeypatch, place, shared):
    q = make(tmp_path, monkeypatch, output={"dir": place}, runners=[{"name": "r1", "host": "host1", "engine": "shell"}])
    job = status.public_status(status.build_status(q))["job"]
    assert job["output_dir"] == place and job["output_shared"] is shared


def test_the_page_starts_in_the_language_of_the_run(tmp_path, monkeypatch, capsys):
    """The language comes from start --language, else the job definition, else this machine; a request changes it later."""
    from agent_fleet import dispatcher, ops
    from helpers import write_def
    shared = setup_env(tmp_path, monkeypatch, 'host1')
    default = lambda run_id: status_module.build_status(dispatcher.open_queue(run_id))['i18n']['default']
    plain = dispatcher.start(write_def(shared, 'defs/plain'))
    assert 'language' not in plain and default(plain['run_id']) == 'en'                       # the machine's language
    monkeypatch.setenv('AGENT_FLEET_LANG', 'ja')
    assert default(plain['run_id']) == 'ja'
    monkeypatch.setenv('AGENT_FLEET_LANG', 'en')
    folder = write_def(shared, 'defs/japanese', name='japanese', language='ja')
    first = dispatcher.start(folder)
    run_id = first['run_id']
    assert first['language'] == 'ja' and default(run_id) == 'ja'
    assert dispatcher.main(['start', str(folder), '--language', 'en']) == 0                    # the one who starts it chooses
    out = json.loads(capsys.readouterr().out)
    assert out['language'] == 'en' and out['changed'] and default(run_id) == 'en'
    for wrong in ('xx', '../ja'):
        with pytest.raises(ValueError, match='not registered'):
            dispatcher.start(folder, language=wrong)
    with pytest.raises(ValueError, match='language'):
        dispatcher.start(write_def(shared, 'defs/wrong', name='wrong', language=5))
    with pytest.raises(ValueError, match='not registered'):
        dispatcher.start(write_def(shared, 'defs/unknown', name='unknown', language='xx'))
    done = dispatcher.operate(run_id, 'run.set', ['language=ja'])['ops'][0]
    assert done['state'] == 'applied' and default(run_id) == 'ja'
    refused = dispatcher.operate(run_id, 'run.set', ['language=xx'])['ops'][0]
    assert refused['state'] == 'rejected' and 'xx' in refused['result'] and default(run_id) == 'ja'
    i18n_of = lambda: status_module.build_status(dispatcher.open_queue(run_id))['i18n']
    assert i18n_of()['run'] == 'ja'                                                          # what run.set chose, for the page's menu
    for clear in ('language=', 'language=default'):
        dispatcher.operate(run_id, 'run.set', ['language=ja'])
        assert dispatcher.operate(run_id, 'run.set', [clear])['ops'][0]['state'] == 'applied'
        assert i18n_of()['run'] is None and i18n_of()['default'] == 'en'                     # back to the language of the job definition
    assert status_module.build_status(dispatcher.open_queue(plain['run_id']))['i18n']['run'] is None
    assert status_module.build_status(dispatcher.open_queue(run_id))['job']['def_dir'] == 'shared:defs/japanese'   # where the job folder is
    for doc in ({'language': 'ja', 'other': 1}, {}, {'language': 5}, {'language': '../ja'}):
        with pytest.raises(ops.Rejected):
            ops.normalize({'id': 'op-00000001', 'kind': 'run.set', 'args': doc})
    with pytest.raises(ops.Rejected):
        ops.normalize({'id': 'op-00000001', 'kind': 'run.set', 'target': 'w1', 'args': {'language': 'ja'}})
    with pytest.raises(ValueError):
        dispatcher.operate(run_id, 'run.set', ['w1', 'language=ja'])


def test_a_run_language_without_a_pack_here_gives_way_to_the_next_choice(tmp_path, monkeypatch, capsys):
    """Set by a request, then the job definition, then this machine, then en: the first one registered on the machine that builds the status."""
    from agent_fleet import config, dispatcher
    from helpers import write_def
    shared = setup_env(tmp_path, monkeypatch, 'host1')
    pack = i18n.template('fr')
    pack['meta']['name'] = 'Fran\u00e7ais'
    (tmp_path / 'fr.json').write_text(json.dumps(pack), encoding='utf-8')
    assert dispatcher.main(['lang', 'add', str(tmp_path / 'fr.json')]) == 0
    run_id = dispatcher.start(write_def(shared, 'defs/japanese', name='japanese', language='ja'))['run_id']
    assert dispatcher.operate(run_id, 'run.set', ['language=fr'])['ops'][0]['state'] == 'applied'
    default = lambda: status_module.build_status(dispatcher.open_queue(run_id))['i18n']['default']
    assert default() == 'fr'
    (config.config_dir() / 'lang' / 'fr.json').unlink()                  # as on a machine that never got the pack
    monkeypatch.setenv('AGENT_FLEET_LANG', 'en')
    assert dispatcher.open_queue(run_id).languages() == ['fr', 'ja'] and default() == 'ja'   # the job's language, not this machine's
    assert i18n.status_i18n(['fr', 'de'])['default'] == 'en' and i18n.status_i18n(['de', 'ja'])['default'] == 'ja'
