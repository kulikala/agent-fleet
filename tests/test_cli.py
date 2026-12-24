"""The command in another process: from the arguments to a shell run and the status."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from helpers import SCRIPTS, write_config

TOOL = SCRIPTS / "agent-fleet"


@pytest.fixture
def env(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    config = write_config(tmp_path / "config" / "config.yaml", host="host-a", roots={"shared": str(shared)}, ledger="shared:ledger",
                          work_dir=str(tmp_path / "local"))
    clean = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_FLEET_")}
    return dict(clean, PYTHONDONTWRITEBYTECODE="1", AGENT_FLEET_CONFIG=str(config), XDG_STATE_HOME=str(tmp_path / "state"),
                AGENT_FLEET_READ_SECONDS="0", AGENT_FLEET_EVENTS="off", AGENT_FLEET_TIMER="off",
                SHARED=str(shared), LOCAL=str(tmp_path / "local"))


def call(env, *arguments, ok=True):
    result = subprocess.run([sys.executable, "-B", str(TOOL), *arguments], text=True, capture_output=True, env=env, timeout=30)
    if ok:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "Traceback" not in result.stderr
    return result


def make_run(env, count=2):
    folder = Path(env["SHARED"]) / "defs" / "cli"
    folder.mkdir(parents=True)
    job = {
        "schema": "agent-fleet.job/1", "name": "cli-test", "title": "CLI test",
        "tasks": {"list": [{"id": f"T{i}", "weight": i + 1} for i in range(count)]},
        "output": {"dir": "shared:projects/cli-out"},
        "parallel": {"max_total": 2}, "assignment": {"claim_settle_seconds": 0},
        "runners": [{"name": "fake", "host": "host-a", "engine": "shell", "concurrency": 2, "usage_cap": "none"},
                    {"name": "other", "host": "host-b", "engine": "shell", "concurrency": 1, "usage_cap": "none"}],
        "engine_command": "printf complete > '{out_dir}/result.txt'",
        "done": {"files": ["result.txt"]},
        "local_dir": "fleet-cli-test",
    }
    (folder / "job.yaml").write_text(yaml.safe_dump(job), encoding="utf-8")
    (folder / "prompt.md").write_text("Task {task_id}: {out_dir}", encoding="utf-8")
    assert json.loads(call(env, "run", str(folder), "validate").stdout)["tasks"] == count
    return json.loads(call(env, "start", str(folder)).stdout)["run_id"]


def fleet(env, run_id, *arguments, ok=True):
    return call(env, "run", run_id, *arguments, ok=ok)


def test_cli_lifecycle(env):
    run_id = make_run(env)
    task = json.loads(fleet(env, run_id, "next", "--runner", "fake").stdout)
    task_id = task["id"]
    fleet(env, run_id, "note", task_id, "--runner", "fake", "--step", "checked", "--field", "questions=2")
    fleet(env, run_id, "set", task_id, "paused", "--runner", "fake")
    task = json.loads(fleet(env, run_id, "start", task_id, "--runner", "fake").stdout)
    out = Path(env["LOCAL"]) / ("fleet-cli-test-" + run_id.rsplit("-", 1)[-1]) / task_id / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.txt").write_text("complete")
    fleet(env, run_id, "done", task_id, "--runner", "fake", "--result", "result.txt")
    row = json.loads(fleet(env, run_id, "show", task_id).stdout)
    assert row["state"] == "done" and row["result"] == "result.txt"
    assert (Path(env["SHARED"]) / "projects/cli-out" / task_id / "result.txt").read_text() == "complete"
    data = json.loads(fleet(env, run_id, "status", "--json").stdout)
    assert data["schema"] == "agent-fleet.status/1" and data["totals"]["done"] == 1
    assert {e["runner"] for e in data["events"]} == {"fake"}


def test_cli_note_from_the_run_goes_to_the_local_place(env):
    run_id = make_run(env)
    task_id = json.loads(fleet(env, run_id, "next", "--runner", "fake").stdout)["id"]
    before = json.loads(fleet(env, run_id, "show", task_id).stdout)["history"]
    fleet(env, run_id, "note", task_id, "--runner", "fake", "--step", "wrote the report")
    # a note written from inside a run does not reach the ledger until the supervisor copies it
    assert json.loads(fleet(env, run_id, "show", task_id).stdout)["history"] == before


def test_cli_pin_is_a_request(env):
    run_id = make_run(env)
    fleet(env, run_id, "pin", "T0", "--runner", "other")
    assert json.loads(fleet(env, run_id, "show", "T0").stdout)["pin_runner"] == "other"
    assert json.loads(fleet(env, run_id, "next", "--runner", "fake").stdout)["id"] == "T1"
    assert fleet(env, run_id, "next", "--runner", "fake").stdout.strip() == ""
    fleet(env, run_id, "pin", "T0", "--host", "host-a")
    assert json.loads(fleet(env, run_id, "next", "--runner", "fake").stdout)["id"] == "T0"
    assert "not started or paused" in fleet(env, run_id, "pin", "T0", "--clear", ok=False).stderr
    fleet(env, run_id, "pin", "T1", "--runner", "missing", ok=False)
    fleet(env, run_id, "pin", "T1", ok=False)


def test_cli_shell_supervisor_dry_run_and_execution(env):
    run_id = make_run(env)
    ledger = Path(env["SHARED"]) / "ledger"
    before = sorted(str(p) for p in ledger.rglob("*"))
    dry = fleet(env, run_id, "supervise", "--runner", "fake", "--dry-run")
    assert "printf" in dry.stdout
    assert before == sorted(str(p) for p in ledger.rglob("*"))
    fleet(env, run_id, "supervise", "--runner", "fake", "--max-new", "2")
    data = json.loads(fleet(env, run_id, "status", "--json").stdout)
    assert data["totals"]["done"] == 2 and not data["conflicts"]


def test_cli_simulation_writes_nothing(env):
    run_id = make_run(env, 5)
    ledger = Path(env["SHARED"]) / "ledger"
    before = sorted(str(p) for p in ledger.rglob("*"))
    one = json.loads(fleet(env, run_id, "simulate", "--hours", "10", "--seed", "8").stdout)
    two = json.loads(fleet(env, run_id, "simulate", "--hours", "10", "--seed", "8").stdout)
    assert one == two and one["totals"]["all"] == 5
    assert before == sorted(str(p) for p in ledger.rglob("*"))


def test_cli_simulation_before_start(env):
    folder = Path(env["SHARED"]) / "defs" / "sim"
    folder.mkdir(parents=True)
    (folder / "job.yaml").write_text(yaml.safe_dump({"schema": "agent-fleet.job/1", "name": "sim", "tasks": {"list": [{"id": "a"}, {"id": "b"}]},
        "output": {"dir": "shared:projects/sim-out"}, "engine_command": "true", "runners": [{"name": "w", "host": "host-a", "engine": "shell"}]}))
    data = json.loads(call(env, "run", str(folder), "simulate", "--hours", "2", "--seed", "1").stdout)
    assert data["totals"]["all"] == 2
    assert not (Path(env["SHARED"]) / "ledger").exists()


def test_cli_rejects_bad_job_with_readable_error(env):
    folder = Path(env["SHARED"]) / "defs" / "bad"
    folder.mkdir(parents=True)
    (folder / "job.yaml").write_text("schema: wrong")
    assert "agent-fleet:" in call(env, "run", str(folder), "validate", ok=False).stderr
    assert "agent-fleet:" in call(env, "start", str(folder), ok=False).stderr
    assert "not in the ledger" in call(env, "run", "missing-run", "show", ok=False).stderr


def test_cli_runner_label_shows_in_status(env):
    run_id = make_run(env)
    fleet(env, run_id, "runner", "fake", "--label", "\u507d\u306e\u30ef\u30fc\u30ab\u30fc")
    assert "token name" in fleet(env, run_id, "runner", "fake", "--account", "token", ok=False).stderr
    data = json.loads(fleet(env, run_id, "status", "--json").stdout)
    assert {r["name"]: r["label"] for r in data["runners"]} == {"fake": "\u507d\u306e\u30ef\u30fc\u30ab\u30fc", "other": ""}
