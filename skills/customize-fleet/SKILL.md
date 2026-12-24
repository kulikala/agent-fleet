---
name: customize-fleet
description: Extend agent-fleet without copying it, with engines, links that open folders, extra values and tabs on the progress page, file openers, milestone receivers, job templates and language packs, or write a skill that builds on it. Use when the user wants to add a column, value or tab to the page, show a file type the page cannot, pass milestones to another tool, add their own agent CLI as an engine, link results to their document store, translate agent-fleet or update a language pack, or make a skill of their own for a kind of work on agent-fleet. Not for driving a run (use the `dispatch-tasks` skill) or for setting up a machine (use the `setup-fleet` skill).
---

# agent-fleet extensions

A job is a folder with `job.yaml` and a prompt template (`references/job.md` of the `dispatch-tasks` skill), and a run is its whole execution. A worker (an entry under `runners` in `job.yaml`; commands call it `runner`) is an engine on one machine that takes the run's tasks. The ledger is the shared record of all runs. A request is anything sent with `agent-fleet op` or from the progress page. The updater is the background sub-agent that keeps a progress page current, on one machine per page; the periodic step is `agent-fleet tend`, which a timer runs on each set-up machine. `<config folder>` is the folder of this machine's settings file (`references/settings.md` of the `setup-fleet` skill).

The `agent-fleet` tool comes with the `dispatch-tasks` skill; `agent-fleet` is the command on `PATH`, else the launcher `${XDG_STATE_HOME:-~/.local/state}/agent-fleet/bin/agent-fleet`. If neither exists, use the `setup-fleet` skill.

## Contract

- Goal: what the user asked to see or do is added in a plugin folder or a setting of this machine, leaving agent-fleet's own files as they are.
- Constraints:
  - What extends agent-fleet (plugin code, and the commands of page items, openers, receivers and link providers) is loaded only from this machine's settings and plugin folders. A job definition, the ledger, a request and the page's database can only name what is registered there, because other people can write them. A job definition does carry commands of the job's own work (`engine_command`, `setup.command`, `done.command`, `finish.command`, `tasks.command`), which the machines taking part in the job run as written. A request cannot set them.
  - A plugin folder's code and commands run with the rights of the user who runs agent-fleet. Tell the user what a folder adds before it is registered for the first time.
  - Everyone who can open the page sees what is added to it, so keep secrets and local paths out.
- Completion: the addition is listed by the command for its kind (`agent-fleet plugins list --json`, with the folder `loaded`, for what a folder adds; `ui list` for page items and tabs; `lang list` for a pack added with `lang add`; `config get <key>` for a setting), the check in the reference for that kind passes, and none of these commands reports that something of the addition was ignored. What a run shows is checked in `agent-fleet run <run-id> status --json` after `agent-fleet tend <run-id>`; without a run yet, say that this is unchecked.

## What can be added

| To | Read |
|---|---|
| Make and register a plugin folder; add an engine, a link that opens a folder, a file opener, a milestone receiver or a job template | [references/plugins.md](references/plugins.md) |
| Show extra values or whole tabs on the page | [references/page-views.md](references/page-views.md) |
| Make, update or explain a language pack, or give a plugin's own texts | [references/languages.md](references/languages.md) |
| Write a skill of the user's own on top of agent-fleet | [references/wrapper.md](references/wrapper.md) |

One person's single machine needs no folder for extra page items or links: the settings `ui_items` and `links` hold them, and `config set` replaces each list whole. A folder is for what is shared, installed with a skill, or limited to some jobs.
