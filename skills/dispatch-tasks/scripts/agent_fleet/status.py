"""Build the status of a run (agent-fleet.status/1) from the ledger, and embed it in the page."""
from __future__ import annotations

import copy
import html
import json
import re
from datetime import datetime, timezone

from . import engines, i18n, names, packing, places, uiitems, versions
from .i18n import msg, t
from .plugins import links, openers
from .files import enabled as files_enabled
from .job import local_place
from .ops import OPEN_STATES

SCHEMA = names.STATUS_SCHEMA
STATES = ("done", "running", "pending", "paused", "failed", "skipped", "blocked")


def now():
    return datetime.now(timezone.utc).isoformat()


def totals(tasks):
    result = {"all": len(tasks), **{state: 0 for state in STATES}, "cost_usd": 0}
    for task in tasks:
        state = task.get("state", "pending")
        result[state] = result.get(state, 0) + 1
        result["cost_usd"] += task.get("cost_usd") or 0
    return result


PIN_ISSUES = {
    "runner-released": msg('msg.pin.runner_released'),
    "runner-missing": msg('msg.pin.runner_missing'),
    "host-no-runner": msg('msg.pin.host_no_runner'),
    "host-missing": msg('msg.pin.host_missing'),
}


def pin_issue(task, runners):
    """The reason code (a key of PIN_ISSUES) for a task that no worker can take because of its pin; '' when fine."""
    if task.get("state") not in ("pending", "paused", "blocked"):
        return ""
    name, host = task.get("pin_runner") or "", task.get("pin_host") or ""
    if name:
        runner = next((r for r in runners if r.get("name") == name), None)
        if runner is None:
            return "runner-missing"
        if runner.get("released"):
            return "runner-released"
    if host:
        on_host = [r for r in runners if r.get("host") == host]
        if not on_host:
            return "host-missing"
        if all(r.get("released") for r in on_host):
            return "host-no-runner"
    return ""


def mark_pins(tasks, runners):
    """Give every state row pin_runner, pin_host ('' when not pinned) and pin_issue."""
    for task in tasks:
        task.pop("planned_host", None)
        task["pin_runner"] = task.get("pin_runner") or ""
        task["pin_host"] = task.get("pin_host") or ""
        task["pin_issue"] = pin_issue(task, runners)


# The ledger kinds that the history shows as they are (claim.start, task.paused and task.note need more care)
EVENT_CODES = {
    'task.failed': 'task.failed', 'task.released': 'task.reset', 'task.done': 'task.done',
    'claim.yield': 'task.yielded', 'worker.up': 'worker.started', 'worker.down': 'worker.stopped',
}
# memo keys that mean a person's stop request interrupted the task
STOP_KEYS = {'msg.memo.stopped_here', 'msg.memo.supervisor_ending'}


def event_rows(events):
    """The ledger events as rows of the page's history (at, runner, host, what, task, text). Requests and offers are
    left out. A claim.start is a resume when it follows an earlier claim or pause of the task, or a retry."""
    rows, begun = [], set()
    for event in events:
        kind, data, task = event['kind'], event.get('data') or {}, event.get('task', '')
        if kind == 'claim.start':
            resumed = task in begun or bool(data.get('prev')) or bool(event.get('gen'))
            what = 'task.resumed' if resumed else 'task.started'
            begun.add(task)
        elif kind == 'task.paused':
            what = 'task.stopped' if i18n.key_of(data.get('memo')) in STOP_KEYS else 'task.paused'
            begun.add(task)
        elif kind == 'op.accepted':
            # a person's request that changes who takes a task or how a worker is shown: the history tells when
            args, target = data.get('args') if isinstance(data.get('args'), dict) else {}, str(data.get('target') or '')
            whats = (['task.pin_changed'] if data.get('kind') == 'task.pin' else
                     [code for key, code in (('label', 'worker.renamed'), ('account', 'worker.account_changed')) if key in args]
                     if data.get('kind') == 'worker.set' else [])
            for what in whats:
                rows.append({'at': event['at'], 'runner': target if what != 'task.pin_changed' else '', 'host': event['host'], 'what': what,
                             'task': target if what == 'task.pin_changed' else '', 'text': ''})
            continue
        elif kind == 'task.released' and i18n.key_of(data.get('memo')) in STOP_KEYS:
            what = 'task.stopped'       # stopped on its machine: the task went back so that any machine can take it
        elif kind == 'task.note':
            what = data.get('what') or data.get('step')
            if not what:
                continue
        elif kind in EVENT_CODES:
            what = EVENT_CODES[kind]
        else:
            continue
        rows.append({'at': event['at'], 'runner': event.get('runner', ''), 'host': event['host'], 'what': what,
                     'task': task, 'text': i18n.clip(data.get('memo') or data.get('text') or '', 300)})
    return rows


def _distinct(texts):
    """Record texts (message objects or plain texts) without repeats, in a fixed order."""
    found = {json.dumps(text, ensure_ascii=False, sort_keys=True): text for text in texts}
    return [found[key] for key in sorted(found)]


def _iso(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc).isoformat() if value > 0 else None
    return value


def build_status(q):
    """Aggregate the ledger into one status of all machines (agent-fleet.status/1). The same ledger gives the same
    content on every machine (only liveness is judged by when this machine saw a heartbeat change)."""
    job = q.job
    tasks = q.states()
    for task in tasks:
        task['stale'] = q.stale(task)
        task.pop('reset_ops', None)
    conflicts = list(q.conflicts())
    beats = q.ledger.heartbeats()
    # whether a task is left to take (the same test as the side that launches supervisors: pending, paused or blocked)
    waiting = any(task.get("state") in ("pending", "paused", "blocked") for task in tasks)
    by_runner, runners, tools = {}, [], versions.survey(q)
    for task in tasks:
        by_runner.setdefault(task.get("runner"), []).append(task)
    engine_list = engines.union(q)
    engine_fields = {item['name']: {'fields': {f.get('key') for f in item['fields']},
                                    'default_account': getattr(engines.registry.get(item['name']), 'default_account', '')} for item in engine_list}
    for runner in q.runners():
        runner = dict(runner)
        runner["label"] = runner.get("label") or ""
        known = engine_fields.get(runner["engine"]) or {}
        runner.setdefault("account", known.get("default_account", ""))
        runner.setdefault("released", False)
        runner.setdefault("stopped", None)   # true: stopped, false: started, null: never started
        runner.setdefault("stopped_by", "")  # worker: by its own worker.stop (fleet.start leaves it); fleet: by fleet.stop; version: by versions.enforce
        runner.setdefault("usage_cap", "none")
        beat = beats.get((runner["host"], runner["name"])) or {}
        metadata = (beat.get("data") or {}).get("usage") or {}
        # the ceiling the worker's own machine puts on it: computed here for this machine, else as that machine last reported
        try:
            runner["usage_cap_local"] = engines.machine_cap(runner) if runner["host"] == q.host else metadata.get("cap_local", "none")
        except ValueError:
            runner["usage_cap_local"] = metadata.get("cap_local", "none")
        runner["usage"] = {key: copy.deepcopy(metadata[key]) for key in ("five_hour", "seven_day", "at", "windows", "using_extra_usage", "read_at", "error") if key in metadata}
        runner["usage"].setdefault("windows", {})
        runner["usage"].setdefault("using_extra_usage", None)
        for window in ("five_hour", "seven_day"):
            value = runner["usage"].get(window)
            if isinstance(value, dict):
                value["resets"] = _iso(value.get("resets"))
        runner["tool_version"] = tools[runner["name"]]
        runner["last_seen"] = beat.get("at", "")
        runner["alive"] = q.worker_alive(runner["host"], runner["name"])
        runner["hold"] = (beat.get("data") or {}).get("hold", "")
        running_metrics = (beat.get("data") or {}).get("running") or {}
        own = by_runner.get(runner["name"], [])
        for task in own:
            if task.get("state") == "running" and isinstance(running_metrics.get(task["id"]), dict):
                task.update({k: v for k, v in running_metrics[task["id"]].items() if k in ("cost_usd", "tokens")})
        runner["running"] = [task["id"] for task in own if task.get("state") == "running"]
        # Standby: asked to start, but with no task to take and none of its own, so its supervisor ended by itself
        # (the machine's periodic step starts it again when a task appears). Not the same as waiting to be launched
        runner["standby"] = runner.get("stopped") is False and not runner["released"] and not runner["alive"] and not waiting and not runner["running"]
        runner["done"] = sum(task.get("state") == "done" for task in own)
        runner["cost_usd"] = sum(task.get("cost_usd") or 0 for task in own)
        runners.append(runner)
    mark_pins(tasks, runners)
    q.save_seen()
    return {
        "schema": SCHEMA, "generated": now(), "host": q.host,
        "job": {key: copy.deepcopy(job.get(key, default)) for key, default in (
            ("name", ""), ("title", ""), ("description", ""), ("stages", []),
            ("parallel", {}), ("assignment", {}), ("done", {}), ("limits", {}))}
        | {"run_id": q.run_id, "run_fixed": True, "version": q.version,
           "input_dir": (job.get("input") or {}).get("dir", ""), "output_dir": job["output"]["dir"],
           "output_shared": not local_place(job["output"]["dir"]),   # whether other machines can open the place too
           "publish": job["output"].get("publish", "on_done"),
           "columns": [c["key"] if isinstance(c, dict) else c for c in job.get("page", {}).get("columns", [])],
           "column_labels": {c["key"]: c.get("label") or c["key"] for c in job.get("page", {}).get("columns", []) if isinstance(c, dict)},
           "source": q.definition.get("source", ""),
           "def_dir": q.definition.get("def_dir", "")}   # the job folder as a place, for a session that takes the run over
        | {"files": files_enabled(job), "in_vars": ["path"] if "glob" in job.get("tasks", {}) else []}   # in_vars: the task variables holding a path relative to the input folder
        | ({"openers": found} if files_enabled(job) and (found := openers.public(job["name"])) else {}),
        # Shared with the page (plan/contract.md): language packs, the places as written, and links that open them
        "i18n": i18n.status_i18n(q.languages()) | {"run": q._fold()["overlay"].get("run", {}).get("language") or None},
        "places": {"input": (job.get("input") or {}).get("dir", ""), "output": job["output"]["dir"]},
        "links": links.for_job(job),
        "engines": engine_list,
        "ui_items": uiitems.status(q),
        "runners": runners, "tasks": tasks,
        "events": event_rows(q.events()),
        "conflicts": _distinct(conflicts), "totals": totals(tasks),
        "hosts": sorted({r["host"] for r in runners}),
        "old_machines": versions.old_machines(q, tools),
    }


# ---- the published status ----

APPLIED_KEEP = 30
FILES_KEEP = 50      # how many of a task's output files are listed
# items of a task row that the page does not use (token breakdown, claim mark, session, exit code, memo and so on)
TASK_UNUSED = {"tokens", "claim", "session", "exit_code", "updated", "memo", "retries_used", "skipped_from"}
RUNNER_UNUSED = {"account", "account_aliases"}


def _public_runner(runner, fields=()):
    """A worker's row without the values the page does not use. The values of the engine's own fields stay (fields:
    their keys), so a worker on an account token keeps its token name. Of the usage windows (usage.windows), the
    five-hour and seven-day ones lose the percentage and the reset time when usage.five_hour and usage.seven_day hold
    the same values: the page then uses those."""
    runner = {k: v for k, v in runner.items() if k not in RUNNER_UNUSED or k in fields}
    usage = runner.get("usage")
    if isinstance(usage, dict):
        usage = dict(usage)
        windows = {}
        for key, win in (usage.get("windows") or {}).items():
            win = {k: v for k, v in (win or {}).items() if k not in ("status", "cap")}
            base = usage.get(key) if isinstance(usage.get(key), dict) else None
            if base:
                if win.get("used_percent") == base.get("pct"):
                    win.pop("used_percent", None)
                if win.get("resets_at") == base.get("resets"):
                    win.pop("resets_at", None)
            windows[key] = win
        usage["windows"] = windows
        runner["usage"] = usage
    return runner


def _public_task(task):
    task = {k: v for k, v in task.items() if k not in TASK_UNUSED} | (
        # the text of a skip request goes back only to the person who asked
        {"skip": msg('msg.skip.by_request')} if task.get("skip") and task.get("skipped_from") else {})
    files = task.pop("files", None)
    if files and task.get("state") == "done":   # output files are shown only for done tasks
        task["files"] = [{"path": f.get("path", ""), "size": f.get("size", 0)} for f in files[:FILES_KEEP]]
        if len(files) > FILES_KEEP:
            task["files_more"] = len(files) - FILES_KEEP
    return task


def public_status(data):
    """The status shown to everyone who can see the page. Both the status put into the artifact's assets (parts.py
    splits it into parts) and the copy embedded in the page have this content.
    Request texts, results and requesters are left out; only the IDs of processed requests (applied) are included, so
    the page can tell whether what it shows has caught up with a request.
    A sidecar token name is a name the user gave the token, not a secret value, so it is included. The token itself is
    neither in the ledger nor in the status."""
    closed = sorted((o for o in data.get("ops") or [] if o.get("state") not in OPEN_STATES), key=lambda o: o.get("closed_at") or "")
    public = {k: v for k, v in data.items() if k != "ops"}
    public["applied"] = [o["id"] for o in closed[-APPLIED_KEEP:]]
    fields = {e.get("name"): {f.get("key") for f in e.get("fields") or []} for e in data.get("engines") or [] if isinstance(e, dict)}
    public["runners"] = [_public_runner(r, fields.get(r.get("engine"), ())) for r in data.get("runners") or []]
    public["tasks"] = [_public_task(t) for t in data.get("tasks") or []]
    public["events"] = list(data.get("events") or [])
    public["job"] = dict(data.get("job") or {})
    return public


# ---- embedding into the page ----

def dumps(data, indent=None):
    """The status as JSON text, with this machine's paths replaced (places.scrub). Every status that leaves this
    machine is written through here or through parts.dump, which does the same."""
    return places.scrub(places.json_text(data, indent))


def pack_status(data):
    """The status as the packed text that goes into the page's id="status-data" element (packing.py).
    The text has no "<", so it cannot close the script element it sits in."""
    return packing.pack_text(dumps(data))


def replace_status_data(template, data):
    pattern = re.compile(r'(<script\b(?=[^>]*\bid=[\"\']status-data[\"\'])[^>]*>)(.*?)(</script\s*>)', re.I | re.S)
    encoded = pack_status(data)
    result, count = pattern.subn(lambda match: match[1] + encoded + match[3], template)
    if count != 1:
        raise ValueError(t('cli.status.one_script', id='status-data'))
    return result


def replace_status_sets(template, items):
    """Replace the template's script with id="status-data" by one script (class="status-data") per run.
    items are (data, label of the choice) pairs. The page treats each script as one run and switches between them with
    the selector at the top right."""
    pattern = re.compile(r'<script\b(?=[^>]*\bid=[\"\']status-data[\"\'])[^>]*>.*?</script\s*>', re.I | re.S)
    blocks = []
    for data, label in items:
        run = (data.get("job") or {}).get("run_id") or ""
        blocks.append('<script type="text/plain" class="status-data" data-run="' + html.escape(run, quote=True)
                      + '" data-label="' + html.escape(label, quote=True) + '">' + pack_status(data) + "</script>")
    result, count = pattern.subn(lambda match: "\n".join(blocks), template)
    if count != 1:
        raise ValueError(t('cli.status.one_script', id='status-data'))
    return result


def replace_page_config(template, **values):
    """Replace the given values in the page's JSON with id="page-config" (the page's slug and wait times)."""
    pattern = re.compile(r'(<script\b(?=[^>]*\bid=[\"\']page-config[\"\'])[^>]*>)(.*?)(</script\s*>)', re.I | re.S)
    result, count = pattern.subn(lambda m: m[1] + json.dumps(json.loads(m[2]) | values, ensure_ascii=False).replace("<", "\\u003c") + m[3], template)
    if count != 1:
        raise ValueError(t('cli.status.one_script', id='page-config'))
    return result
