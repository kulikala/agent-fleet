"""Advance tasks on a virtual clock without starting agents."""
from __future__ import annotations

import copy
import heapq
import random
from collections import Counter
from datetime import datetime, timedelta, timezone

from .i18n import msg, t
from .status import build_status, mark_pins, totals


def simulate(q, hours, seed=0):
    if hours < 0:
        raise ValueError(t('cli.simulate.hours'))
    rng = random.Random(seed)
    # the same seed and hours give the same JSON, times included.
    origin = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp = lambda minute: (origin + timedelta(minutes=minute)).isoformat()
    data = build_status(q)
    tasks = []
    for definition in q.definitions:
        task = {"vars": {}, "weight": 1, "priority": 0, "after": [], "stage": "", "skip": "", **copy.deepcopy(definition)}
        task.setdefault("pin_runner", "")
        task.setdefault("pin_host", "")
        task.update(state="skipped" if task.get("skip") else "pending", runner="", host="", started="", finished="", step="", attempt=0, cost_usd=0, questions=0, result="", history=[], updated=stamp(0))
        tasks.append(task)
    runners = [dict(runner) for runner in data["runners"] if not runner.get("released")]
    assignment = q.job.get("assignment", {})
    settle = assignment.get("claim_settle_seconds", 180) / 60
    by_id = {task["id"]: task for task in tasks}
    stages = q.job.get("stages", [])
    events, active, ready_at = [], [], {}
    end_steps = {"done": msg('msg.step.simulated_done'), "paused": msg('msg.step.simulated_paused'), "failed": msg('msg.step.simulated_failed')}
    current, serial = 0.0, 0
    horizon = hours * 60
    maximum = q.job.get("parallel", {}).get("max_total", 1)
    retries = q.job.get("limits", {}).get("retries", 1)

    def stage_number(task):
        return stages.index(task["stage"]) if task.get("stage") in stages else 0

    # unfinished tasks per stage: a later stage does not start while an earlier one has some
    unfinished = Counter(stage_number(task) for task in tasks if task["state"] not in ("done", "skipped"))

    def eligible(task):
        if task["state"] not in ("pending", "paused") or ready_at.get(task["id"], 0) > current:
            return False
        if any(by_id[dep]["state"] != "done" for dep in task["after"]):
            return False
        return not any(unfinished[stage] for stage in range(stage_number(task)))

    def allowed(task, runner):
        if task.get("pin_runner"):
            return task["pin_runner"] == runner["name"]
        if task.get("pin_host"):
            return task["pin_host"] == runner["host"]
        return True

    # the order of taking (order.sort and stage) does not change during the simulation, so sort once
    ordered = sorted(tasks, key=lambda task: task["id"])
    for rule in reversed(q.job.get("order", {}).get("sort", ["priority desc", "weight asc"])):
        key, *direction = rule.split()
        ordered.sort(key=lambda task: task.get(key, 0), reverse=direction == ["desc"])
    ordered.sort(key=stage_number)
    rank = {task["id"]: index for index, task in enumerate(ordered)}
    waiting, paused = [task for task in ordered if task["state"] == "pending"], {}

    def take(runner):
        """Take the next task from the pool: own paused tasks first, the rest in order.sort order; nothing outside the pin."""
        own = sorted((task for task in paused.values() if task["runner"] == runner["name"]), key=lambda task: rank[task["id"]])
        task = next((task for task in own if eligible(task) and allowed(task, runner)), None)
        if task:
            return paused.pop(task["id"])
        index = next((i for i, task in enumerate(waiting) if eligible(task) and allowed(task, runner)), None)
        return None if index is None else waiting.pop(index)

    while current <= horizon:
        for runner in runners:
            count = sum(entry[3] == runner["name"] for entry in active)
            while len(active) < maximum and count < runner["concurrency"]:
                task = take(runner)
                if task is None:
                    break
                duration = max(0.1, task["weight"] * 15 * rng.uniform(0.65, 1.35))
                task.update(state="running", runner=runner["name"], host=runner["host"], started=stamp(current + settle), updated=stamp(current), attempt=task["attempt"] + 1, step=msg('msg.step.simulated_start'))
                task["history"].append({"at": stamp(current), "text": msg('msg.step.simulated_start')})
                events.append({"at": stamp(current), "runner": runner["name"], "what": "task.started", "task": task["id"], "text": msg('msg.step.simulated_start')})
                serial += 1
                outcome = rng.random()
                heapq.heappush(active, (current + duration + settle, serial, task["id"], runner["name"], outcome))
                count += 1
        future = [entry[0] for entry in active] + [at for key, at in ready_at.items() if at > current and by_id[key]["state"] == "paused"]
        if not future or min(future) > horizon:
            break
        current = min(future)
        while active and active[0][0] <= current:
            _, _, task_id, runner_name, outcome = heapq.heappop(active)
            task = by_id[task_id]
            state = "done"
            if outcome < 0.08:
                state = "paused" if task["attempt"] <= retries else "failed"
                ready_at[task_id] = current + rng.uniform(5, 20)
            elif outcome < 0.11:
                state = "failed"
            if state == "paused":
                paused[task_id] = task
            elif state == "done":
                unfinished[stage_number(task)] -= 1
            task.update(state=state, updated=stamp(current), finished=stamp(current) if state in ("done", "failed") else "", step=end_steps[state])
            task["history"].append({"at": stamp(current), "text": task["step"]})
            events.append({"at": stamp(current), "runner": runner_name, "what": "task." + state, "task": task_id, "text": task["step"]})
    current = horizon
    mark_pins(tasks, data["runners"])
    for task in tasks:
        if task["state"] == "pending" and not eligible(task):
            task["state"] = "blocked"
    for runner in data["runners"]:
        own = [task for task in tasks if task["runner"] == runner["name"]]
        runner.update(alive=not runner.get("released"), last_seen=stamp(horizon), running=[task["id"] for task in own if task["state"] == "running"], done=sum(task["state"] == "done" for task in own), cost_usd=0, hold="")
        runner["usage"] = {"five_hour": {"pct": round(rng.uniform(5, 75), 1), "resets": stamp(horizon + 120), "cap": 90}, "seven_day": {"pct": round(rng.uniform(5, 65), 1), "resets": stamp(horizon + 2880), "cap": 95}, "at": stamp(horizon)}
    data.update(generated=stamp(horizon), host="simulation", tasks=tasks, events=events, conflicts=[], totals=totals(tasks), simulation={"hours": hours, "seed": seed, "minutes_per_weight": 15, "interruption_probability": 0.08, "failure_probability": 0.03})
    return data
