"""The per-run commands: agent-fleet run <run> <command>. <run> is a run id, or the folder of a job definition (the folder with job.yaml)."""
import argparse
import json
from pathlib import Path
import os
import subprocess
import sys

from . import job as job_module
from . import config, i18n, names, versions
from .i18n import t
from .queue import Queue


def parser():
    p = argparse.ArgumentParser(prog=names.TOOL + " run", description=t('cli.runcli.description'))
    p.add_argument("run", help=t('cli.runcli.run.help'))
    p.add_argument("--host", help=t('cli.runcli.host.help'))
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("validate", help=t('cli.run.validate.help'))
    worker = commands.add_parser("runner", help=t('cli.run.runner.help'))
    worker.add_argument("name", help=t('cli.run.runner.name.help'))
    worker.add_argument("--label", help=t('cli.run.runner.label.help'))
    worker.add_argument("--account", help=t('cli.run.runner.account.help'))
    pin = commands.add_parser("pin", help=t('cli.run.pin.help'))
    pin.add_argument("task", help=t('cli.run.task.help'))
    target = pin.add_mutually_exclusive_group(required=True)
    target.add_argument("--runner", dest="pin_runner", help=t('cli.run.pin.runner.help'))
    # received under another name so it is not mistaken for --host above (this machine)
    target.add_argument("--host", dest="pin_host", help=t('cli.run.pin.host.help'))
    target.add_argument("--clear", action="store_true", help=t('cli.run.pin.clear.help'))
    show = commands.add_parser("show", help=t('cli.run.show.help'))
    show.add_argument("task", nargs="?", help=t('cli.run.task.help'))
    texts = {"next": 'cli.run.next.help', "start": 'cli.run.start.help', "note": 'cli.run.note.help',
             "done": 'cli.run.done.help', "set": 'cli.run.set.help'}
    for name in ("next", "start", "note", "done", "set"):
        sub = commands.add_parser(name, help=t(texts[name]))
        if name in ("start", "note", "done", "set"):
            sub.add_argument("task", help=t('cli.run.task.help'))
        sub.add_argument("--runner", required=True, help=t('cli.run.runner_option.help'))
        if name == "next":
            sub.add_argument("--only", help=t('cli.run.only.help'))
        if name == "note":
            sub.add_argument("text", nargs="?", default="", help=t('cli.run.note.text.help'))
        if name == "set":
            sub.add_argument("state", choices=["pending", "paused", "failed", "done"], help=t('cli.run.set.state.help'))
        if name in ("note", "done", "set"):
            sub.add_argument("--field", action="append", default=[], metavar="KEY=JSON",
                             help=t('cli.run.field.help'))
            sub.add_argument("--reported", action="store_true", help=t('cli.run.reported.help'))
            sub.add_argument("--result", help=t('cli.run.result.help'))
            sub.add_argument("--session", help=t('cli.run.session.help'))
            sub.add_argument("--cost-usd", type=float, help=t('cli.run.cost.help'))
            sub.add_argument("--questions", type=int, help=t('cli.run.questions.help'))
            sub.add_argument("--memo", help=t('cli.run.memo.help'))
        if name == "note":
            sub.add_argument("--step", help=t('cli.run.note.step.help'))
    supervisor = commands.add_parser("supervise", help=t('cli.run.supervise.help'))
    supervisor.add_argument("--runner", required=True, help=t('cli.run.runner_option.help'))
    supervisor.add_argument("--dry-run", action="store_true", help=t('cli.run.supervise.dry_run.help'))
    supervisor.add_argument("--only", help=t('cli.run.only.help'))
    supervisor.add_argument("--max-new", type=int, help=t('cli.run.supervise.max_new.help'))
    supervisor.add_argument("--until", help=t('cli.run.supervise.until.help'))
    supervisor.add_argument("--selfcheck", action="store_true", help=argparse.SUPPRESS)
    status = commands.add_parser("status", help=t('cli.run.status.help'))
    status.add_argument("--json", action="store_true", help=t('cli.run.status.json.help'))
    sim = commands.add_parser("simulate", help=t('cli.run.simulate.help'))
    sim.add_argument("--hours", type=float, required=True, help=t('cli.run.simulate.hours.help'))
    sim.add_argument("--seed", type=int, default=0, help=t('cli.run.simulate.seed.help'))
    return p


def fields(args):
    result = {}
    for pair in args.field:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ValueError(t('cli.runcli.field_form'))
        try:
            result[key] = json.loads(value)
        except json.JSONDecodeError:
            result[key] = value
    if args.reported:
        result["reported"] = True
    if args.result is not None:
        result["result"] = args.result
    for key in ("session", "cost_usd", "questions", "memo"):
        if getattr(args, key, None) is not None:
            result[key] = getattr(args, key)
    return result


def emit(value):
    if value is not None:
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def simulate_definition(def_dir, host, hours, seed):
    """Simulate a job definition before it is started. Nothing is written to the shared ledger: a temporary ledger is made in the
    work folder of this machine and thrown away."""
    import tempfile
    from .ledger import Ledger
    from .simulate import simulate
    host = host or os.environ.get("AGENT_FLEET_HOST") or "planner"
    definition = job_module.freeze(def_dir, host) | {"version": 1}
    root = config.work_dir()
    root.mkdir(parents=True, exist_ok=True)
    saved = os.environ.get("XDG_STATE_HOME")
    with tempfile.TemporaryDirectory(prefix=".simulate-", dir=root) as temp:
        os.environ["XDG_STATE_HOME"] = str(Path(temp) / "state")
        try:
            Ledger(definition["run_id"], host, root=Path(temp) / "ledger").write_def(definition)
            return simulate(Queue(definition["run_id"], host=host, root=Path(temp) / "ledger"), hours, seed=seed)
        finally:
            if saved is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = saved


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        cmd = args.command
        if cmd == "validate":
            found = []
            definition = job_module.freeze(args.run, config.host(), found)
            warnings = [i18n.render(item) for item in found]
            emit({"valid": True, "run_id": definition["run_id"], "tasks": len(definition["tasks"])} | ({"warnings": warnings} if warnings else {}))
            return 0
        if cmd == "simulate" and (Path(args.run).expanduser() / "job.yaml").is_file():
            emit(simulate_definition(args.run, args.host, args.hours, args.seed))
            return 0
        q = Queue(args.run, host=args.host or config.host())
        if cmd == "runner":
            emit(q.set_runner(args.name, label=args.label, account=args.account))
        elif cmd == "pin":
            emit(q.pin(args.task, runner=args.pin_runner, host=args.pin_host))
        elif cmd == "show":
            tasks = q.states()
            if args.task:
                matches = [t for t in tasks if t["id"] == args.task]
                if not matches:
                    raise ValueError(t('cli.runcli.no_task', task=args.task))
                emit(matches[0])
            else:
                emit(tasks)
        elif cmd == "next":
            emit(q.next(args.runner, only=args.only))
        elif cmd == "start":
            emit(q.start(args.task, args.runner))
        elif cmd == "note":
            emit(q.note(args.task, args.runner, args.step or args.text, **fields(args)))
        elif cmd == "done":
            emit(q.done(args.task, args.runner, **fields(args)))
        elif cmd == "set":
            emit(q.set(args.task, args.runner, args.state, **fields(args)))
        elif cmd == "supervise":
            from .supervisor import supervise, selfcheck
            if args.selfcheck:
                emit(selfcheck(q, args.runner))
            else:
                # interval of the usage check in seconds, 10 minutes by default; the environment variable is only for shortening it in tests
                emit(supervise(q, args.runner, dry_run=args.dry_run, only=args.only,
                               max_new=args.max_new, until=args.until,
                               usage_every=float(os.environ.get('AGENT_FLEET_USAGE_EVERY', '600'))))
        elif cmd == "status":
            from .status import build_status
            value = build_status(q)
            if args.json:
                emit(value)
            else:
                print(f"{value['job']['title'] or value['job']['name']}: " + " ".join(
                    f"{key}={val}" for key, val in value["totals"].items()))
                for row in versions.outdated(value["runners"], value["old_machines"]):
                    print(f"{versions.where(row)}: {row['note']}")
        elif cmd == "simulate":
            from .simulate import simulate
            if args.hours < 0:
                raise ValueError(t('cli.runcli.hours_negative'))
            emit(simulate(q, args.hours, seed=args.seed))
        return 0
    except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"{names.TOOL}: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
