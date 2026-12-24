---
name: translate-docs
description: Translate every Markdown document of a folder with agent-fleet. Use when the user asks for translations of a large set of documents.
---

# translate-docs

One task is one Markdown document of the input place. A task is done when `translation.md` is in its output folder. Before starting, ask the user which folder holds the documents, the target language and which machines take part.

The `agent-fleet` command is the one on `PATH`, else the launcher `${XDG_STATE_HOME:-~/.local/state}/agent-fleet/bin/agent-fleet`; with neither, use the `setup-fleet` skill.

At each use, register this skill's plugin with `agent-fleet plugins add --name translate-docs <this skill's folder>/fleet`. Before the first time, tell the user what it adds to runs whose job name starts with `translate-`: a column and a tab on the page, an opener for `*.stats` and `*.tbx` files, and a record of milestones in the state folder.

Name the job `translate-…`, so that these apply. Drive the run with the `dispatch-tasks` skill.
