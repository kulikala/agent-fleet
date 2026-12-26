---
name: setup-fleet
description: Set up a machine for agent-fleet, to start runs or to lend it workers, join or leave a shared ledger, register a plugin folder on it, and repair its timer, launcher or settings. Use when the user says to set up agent-fleet on this machine, to join or leave, when `agent-fleet doctor` fails, when the `agent-fleet` command cannot be found, or for who can run what on a shared ledger, what leaves a machine, and the machine's own usage cap. Not for driving a run (use the `dispatch-tasks` skill) or for writing extensions of agent-fleet (use the `customize-fleet` skill).
---

# agent-fleet setup

A job is a folder with a job definition (`job.yaml`) and the instructions for its tasks, and a run is one job's whole execution. An engine is the program that does a task: Claude Code, Codex, OpenCode, sidecar-agent or a shell command. A worker (an entry under `runners` in a job definition; commands call it `runner`) is an engine on one machine that takes the run's tasks. The ledger is the shared record of all runs, a folder that every machine of a run sees. The progress page is a claude.ai artifact that shows runs, and a request is anything sent with `op` or from that page. The periodic step (`agent-fleet tend`) is what each machine repeats to start its workers and apply requests.

The tool is in the `dispatch-tasks` skill, and needs [uv](https://docs.astral.sh/uv/). `agent-fleet` here and in messages is the command on `PATH`, else the launcher `${XDG_STATE_HOME:-~/.local/state}/agent-fleet/bin/agent-fleet`. Without a launcher, it is `scripts/agent-fleet` in the folder of the installed `dispatch-tasks` skill, usually beside this skill's folder. If that skill is not installed, tell the user that it is missing.

## Contract

- Goal: this machine can start runs or take tasks of runs on a shared ledger, or stops doing so, as the user wants.
- Constraints:
  - Before this machine joins a ledger that anyone but the user can write to (ask when unsure), tell the user [who can run what](#who-can-run-what) and let them decide.
  - The user names this machine and the synced folder. The person who runs this machine chooses which engine accounts are signed in on it and its [machine limits](#machine-limits); the person who starts a run picks one of those accounts for each worker in the job's `runners`.
  - Set up only the machine you are on; another machine is for whoever runs it.
  - A plugin folder's code runs as the user, so tell the user what a folder adds before registering it for the first time.
  - [Leave](#stop-or-leave) a ledger for good only when the user says so.
- Completion of a setup or repair: `agent-fleet doctor` prints `"ok": true`, and the detail of its `timer` check ends with `timer` or `loop`, or the user chose to do without a [timer](#launcher-and-timer). `ok` covers neither the timer nor the engines' logins. `agent-fleet plugins list` shows only whether each engine's command is found, so check the login of each engine in use with that engine's own tool, and ask the person who runs the machine to log in where it is missing.
- Completion of leaving: `agent-fleet timer remove` prints an empty `kept` and, under `stop`, neither `ledger_error` nor `not_released`. `kept` lists a launcher that remains because a command made by `shim --dir` still uses it ([Stop or leave](#stop-or-leave)). The other two mean the ledger could not be read or written and may still hold tasks for this machine: remove the cause they report, then run `agent-fleet stop --all` again until neither appears.

## What a machine needs

The machine that starts runs and each machine with workers need:

- the `dispatch-tasks` skill
- the settings `host` (a name no other machine of the ledger uses), `ledger` (a [place](references/settings.md#places), in the synced folder when several machines share it) and `roots.<name>` for each `<root>:` that places use, set with `config set`. Every machine uses the same root names and maps each to its own path of the shared folder. With one machine, a root can be any local folder, and the ledger can be under `~/`.
- a login for each engine it uses
- the [launcher](#launcher-and-timer)
- each [plugin folder](#plugin-folders) whose engines its workers use
- the [timer](#launcher-and-timer), installed last, because it launches what already waits in the ledger for this machine ([Joining a ledger](#joining-a-ledger))

All settings keys and the forms of a place are in [references/settings.md](references/settings.md).

## Launcher and timer

`agent-fleet shim` creates the launcher, a small script that the timer and workers call; with `--dir <folder on PATH>` it also puts an `agent-fleet` command there. The launcher remembers the skill it was made from. If that moves, it searches only the skill install folders below the home folder, so for an installation inside a project (`.claude/skills/dispatch-tasks`), run that installation's `scripts/agent-fleet shim`, and again if the project moves.

`agent-fleet timer install` starts the timer, which runs the periodic step every 2 minutes (the `timer_seconds` setting): it restarts workers that stopped early and applies requests from other machines. Without a timer service on the machine, it is a background `tend --loop`, which ends when the machine restarts. There is one per OS user account, and it keeps using the settings file that was in effect at its install (`AGENT_FLEET_CONFIG`, else the default), so install it with the settings file this machine is to work with; a later install replaces it. If the user does without a timer, the periodic step runs only when someone runs `agent-fleet tend` or keeps `agent-fleet tend --loop` running.

## Joining a ledger

The joining machine takes the ledger place and the root names from the person who starts runs (`agent-fleet config show` on their machine), and gives them its `host`, which they confirm no other machine uses. `doctor` cannot see files that have not arrived, so it can report `ok` before the folder has finished syncing. Compare `agent-fleet runs` with its output on the machine of the person who starts runs; a run missing here has not arrived yet.

The person who starts runs decides which workers this machine has, with an entry under `runners` in `job.yaml` that names this `host`, or a `worker.add` request. A worker is started once it gets a start request, on the page or with `agent-fleet op`, and takes no task before that: `fleet.start` (which `start --go` sends) covers the workers on every machine except those stopped with `worker.stop`, and `worker.start` covers one. A worker added with `worker.add` needs a start request of its own. A started worker on this machine launches (its process runs) at the next periodic step, when the run has a task for it.

A run already in the ledger can name this `host`. Before installing the timer, find in `agent-fleet run <run-id> status --json` the entries of `runners` with this `host`: those whose `stopped` is `false` are started and will launch. Tell the user what will run. If they do not want a run to run here, `agent-fleet stop <run-id>` keeps this machine out of it until `resume <run-id>`. The periodic step also writes this machine's name and engines to the ledger and reads how much of their plan limits its workers' accounts have used, started or not.

## Plugin folders

A plugin folder adds extensions of agent-fleet, engines among them (for what it can hold, use the `customize-fleet` skill). A machine loads only the folders its own settings name, so a worker machine that needs a plugin's engine registers the folder itself.

`agent-fleet plugins add <folder> [--name <name>]` registers one; adding a name again replaces its path, which repairs a folder that moved. A folder that is not loaded shows in `doctor` and `plugins list`.

## Stop or leave

`agent-fleet stop --all` stops everything on this machine; unfinished tasks taken here become free for other workers, and nothing starts here, `timer install` included, until `agent-fleet resume --all`, so setting up a stopped or departed machine again begins with that command. `resume --all` also lifts every `stop <run-id>` of this machine, and with a timer installed the next periodic step launches every started worker of this `host`: before it, tell the user what will run, as in "Joining a ledger".

To leave for good, `agent-fleet timer remove` stops everything here, removes the timer and removes the launcher. It keeps the launcher while a command made by `shim --dir` remains, and names that command as the reason: delete the command, then run `timer remove` again through the launcher's path. The skill and the settings remain, and the machine stays stopped, so no worker from the ledger starts here. The `ledger` setting stays, so after `resume` this machine takes part again; if the user wants it cut off from that ledger for good, also `config unset ledger`, after the [completion of leaving](#contract) holds, because releasing held tasks needs the setting.

## Machine limits

The person who runs a machine can cap what its workers spend, whatever the job says: the [`usage_cap` setting](references/settings.md#settings) caps the plan usage (the share of an account's plan limits used up) of every worker here, and a [`slots.json`](references/settings.md#settings) file limits running tasks per engine account.

## Who can run what

> [!WARNING]
> Anyone who can write to the ledger folder can run any command or agent, through a job definition, on every machine that uses the ledger, with the rights of the OS user who runs agent-fleet there.

Share the ledger folder only with people the user would let run commands on their machines. No machine asks for approval before running what they write. A machine is exposed once agent-fleet on it is set to this ledger and its timer or `tend --loop` is running, or the user or a coding agent there runs agent-fleet commands. A machine stopped with `agent-fleet stop --all` starts no worker, whatever requests the ledger holds, until `resume`.

Workers run unattended. What each engine can read and write differs, and a `shell` worker has no limit at all (the table of engines in the `customize-fleet` skill, `references/plugins.md`).

## What leaves a machine

Written to the ledger, which everyone who shares the folder can read:

- the job definition, the instruction file (`prompt.md`) and each task's values for its placeholders (such as the file name)
- folder locations, as `~/...` or `<root>:...`
- usage percentages and reset times, and the account names workers use (such as sidecar-agent token names, never the tokens)
- host names, workers' progress notes, requests and who made them
- the last part of engine output, and file names and sizes of results

Shown on the progress page and uploaded to claude.ai:

- to everyone who can open the page: the run's status (including the job definition and account names), listings of the input and output folders, and the values of any extra page items
- the contents of files the page owner (who published it) opens, which people with edit access to the page can read too (viewers and commenters cannot)

The contents of dot files, of files whose names suggest keys, credentials, secrets, tokens or environment settings (such as `*.pem` or `.env`) and of files holding a private key are not sent. The page shows files by default; `page: {files: false}` in `job.yaml` turns off folder listings and file contents.
