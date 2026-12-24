# Running agent-fleet with commands

The skills do these steps for you when you ask your coding agent. Use these commands to run agent-fleet without an agent, or to see what the skills do.

## Set up and start a run

Create the launcher, unless you did so with method 3. `--dir` is optional: it puts an `agent-fleet` command, which runs the launcher, in a folder on your `PATH`. The commands below use that command; without it, type the launcher's path. The skill folder is `dispatch-tasks` in your agent's skills folder (for Claude Code, `~/.claude/skills`), or `~/.claude/plugins/cache/agent-fleet/agent-fleet/<version>/skills/dispatch-tasks` for the plugin. For example:

```bash
~/.claude/skills/dispatch-tasks/scripts/agent-fleet shim --dir ~/.local/bin
```

First read [Who can run what](../README.md#who-can-run-what). Then register your synced folder (`~/Synced` here; with one machine, any local folder) under the name `shared`, put the ledger in it, name this machine and check the setup:

```bash
agent-fleet config set roots.shared ~/Synced
agent-fleet config set ledger shared:agent-fleet/ledger
agent-fleet config set host desk
agent-fleet doctor
```

`doctor` prints `"ok": true` when the setup is right. Settings are saved in `~/.config/agent-fleet/config.yaml`.

Start the timer that keeps workers going. Every 2 minutes, it restarts workers that stopped while tasks remained (for example, after a reboot) and applies requests from other machines. A first try can skip it, because `start --go` starts this machine's workers. The timer is a LaunchAgent on macOS or a systemd user timer on Linux (without systemd, a background `tend --loop`):

```bash
agent-fleet timer install
```

Without a timer, run `agent-fleet tend` (one round of the timer's work) when needed, or leave `agent-fleet tend --loop` running.

You can describe the tasks to Claude Code, which writes the job, checks it and starts the run. To do it yourself, make a folder for the job anywhere under your home folder, here `~/jobs/summarize-docs`, with `job.yaml`:

```yaml
schema: agent-fleet.job/1
name: summarize-docs
input: {dir: shared:summaries/in}
output: {dir: shared:summaries/out}
tasks:
  glob: {pattern: '*.md', id: 'sum-{stem}'}
parallel: {max_total: 2}
done: {files: [summary.md]}
runners:
  - {name: main, host: desk, engine: claude, usage_cap: {five_hour: 90, seven_day: 95}}
```

`shared:<path>` is a path in the synced folder, wherever each machine keeps it, and `host: desk` means the machine named `desk`. `glob` makes one task per input file (`a.md` becomes task `sum-a`). `runners` lists the workers (the job calls a worker a runner). `max_total` limits running tasks across all workers; each worker also has its own limit, `concurrency`, which defaults to 2 for Claude Code. A task is done when it has written the files in `done.files`. `usage_cap` sets percentages of the five-hour and seven-day usage limits. By default a worker takes no new task within 3 percentage points of the five-hour cap or 1 of the seven-day cap.

In the same folder, write `prompt.md`, the instruction for one task:

```markdown
Summarize `{in_dir}/{path}` into `{out_dir}/summary.md`.
```

`{in_dir}` is the input folder, `{path}` the task's file, and `{out_dir}` the task's own output folder, `summaries/out/<task id>/`.

Create `summaries/in` in the synced folder and put some Markdown files in it. Then check the job and start a run. `--go` starts this machine's workers right away (other machines start theirs at their next timer run), which spends your plan's usage. Without `--go`, workers wait until you send a start request with `agent-fleet op <run-id> fleet.start` (`op` sends a request) or from the progress page; this machine's workers then launch at once. Workers run unattended, with the access that [Who can run what](../README.md#who-can-run-what) describes.

Below, `run <job folder> validate` checks the job, and `start` prints the run id that later commands take.

```bash
agent-fleet run ~/jobs/summarize-docs validate
agent-fleet start ~/jobs/summarize-docs --go
```

After taking a task, a worker waits 3 minutes for the folder to sync, then runs it. Check progress with the command below, or on the progress page: ask Claude Code to publish it ("publish the agent-fleet page for run `<run id>`"). Results appear in `summaries/out/<task id>/summary.md`. The work is finished when every task is `done` or `skipped`. To give up on a task, such as a failed one, skip it with `agent-fleet op <run-id> task.skip <task>`.

```bash
agent-fleet run <run-id> status
```

Workers exit when no task is left, but the run stays open: you can still retry or rerun tasks, and the timer keeps applying requests to it. When you are done, close the run with `agent-fleet op <run-id> fleet.close`. A closed run cannot be reopened.

If a task fails, ask Claude Code why, or read the reason with `agent-fleet run <run-id> show <task>`; [requests.md](../skills/dispatch-tasks/references/requests.md#logs) says where the logs are. Retry it with `agent-fleet op <run-id> task.retry <task>`.

To stop everything on this machine, run the command below. Unfinished tasks taken here become free for other workers, and nothing starts here until `agent-fleet resume --all`.

```bash
agent-fleet stop --all
```

More job definitions are in the `dispatch-tasks` skill's `scripts/agent_fleet/examples/` folder, and every field is described in [job.md](../skills/dispatch-tasks/references/job.md).

## Join from another machine

Follow these steps on the joining machine. First read [Who can run what](../README.md#who-can-run-what).

1. Install agent-fleet with one of the [installation](../README.md#installation) methods, and log in to each engine this machine will use. Its workers spend the usage of those accounts. To cap that usage for every worker on this machine, set a local [`usage_cap`](../skills/setup-fleet/references/settings.md#settings). To limit concurrent tasks per account here, create [`slots.json`](../skills/setup-fleet/references/settings.md#settings), `{"<engine>:<account>": <number>}`, next to the settings file.
2. Put the `agent-fleet` command on your `PATH` with `shim --dir`, as in [Set up and start a run](#set-up-and-start-a-run).
3. Get the synced folder onto this machine. Set the same ledger and the same `roots.<name>` names as the person who starts runs, with this machine's own path for each root:

   ```bash
   agent-fleet config set roots.shared ~/Synced
   agent-fleet config set ledger shared:agent-fleet/ledger
   ```

4. Choose a name for this machine that no other machine uses, set it, and tell it to the person who starts runs:

   ```bash
   agent-fleet config set host laptop
   ```

5. Wait for the folder to sync, then check the setup and start the timer:

   ```bash
   agent-fleet doctor
   agent-fleet timer install
   ```

6. Check what this machine sees. `runs` lists the runs in the ledger with their ids.

   ```bash
   agent-fleet runs
   agent-fleet run <run-id> status
   ```

The person who starts runs decides which workers this machine has, with an entry under `runners` in `job.yaml` that names this `host`, or by adding one later with a `worker.add` request. A worker takes no task until it gets a start request, normally from that person, on the page or with `agent-fleet op`. `fleet.start`, which `start --go` sends, covers the workers on every machine except those stopped with `worker.stop`. `worker.start` covers one worker, and a worker added with `worker.add` needs its own start request. Workers on this machine then launch at its next timer run. You can also send requests from this machine, such as `agent-fleet op <run-id> worker.stop <worker>`.

To leave for good, follow [Uninstalling](../README.md#uninstalling); you can keep the skills.
