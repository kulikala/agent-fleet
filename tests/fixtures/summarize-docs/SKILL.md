---
name: summarize-docs
description: Summarize every Markdown document of a folder with agent-fleet. Use when the user asks for summaries of a large set of documents.
---

# summarize-docs

One task is one Markdown document of the input place. A task is done when `summary.md` is in its output folder. Before starting, ask the user which folder holds the documents and which machines take part.

1. **Find the command.** Use `agent-fleet` on `PATH`; else the launcher `${XDG_STATE_HOME:-~/.local/state}/agent-fleet/bin/agent-fleet`; else load the `setup-fleet` skill and set the machine up. Never write the install path of the agent-fleet skill.
2. **Register.** At each use run `agent-fleet plugins add --name summarize-docs <this skill's folder>/fleet`. Before the first time, tell the user what the plugin adds: a "Quality" tab and a column on the page, scripts of this skill that fill the tab, open `*.stats` files and keep a record of milestones in the state folder.
3. **Make the job.** `agent-fleet new summarize-docs <folder>`, set the input and output places and the workers in `job.yaml`, then `agent-fleet run <folder> validate` and `agent-fleet run <folder> simulate --hours 1`.
4. **Drive.** Drive the run with the `dispatch-tasks` skill. A request "Summarize the failed documents again" means: send those tasks back and check why they failed first.
