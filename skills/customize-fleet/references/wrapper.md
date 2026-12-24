# A skill of your own on top of agent-fleet

A wrapper is the user's skill for one kind of work, such as summaries or translations of a folder of documents. It is a `SKILL.md`, with `name` and `description` (what it does, and when to use it) in its frontmatter, and a plugin folder beside it:

```text
<skill folder>/SKILL.md
<skill folder>/<plugin folder>/     plugin.yaml, templates/, ui/, openers/, events/, lang/, scripts
```

The contents of the plugin folder are in [plugins.md](plugins.md), [page-views.md](page-views.md) and [languages.md](languages.md). The wrapper says what is particular to its work, and leaves driving the run to the `dispatch-tasks` skill and setting up machines to `setup-fleet`, by name.

## What a wrapper must do

- **Its additions stay on its own runs.** `runs` in `plugin.yaml` matches the job `name` of its template. Without it, every run of the machine gets them. Two folders that apply to one job can clash on the ids of items, tabs and openers (see [Register](plugins.md#register)), so choose ids no other wrapper is likely to use.
- **It registers itself wherever it is installed.** At each use, `agent-fleet plugins add --name <name> <skill folder>/<plugin folder>`; repeating it is harmless and repairs a path that an update moved. Before the first registration on a machine, the user hears what the folder adds and which scripts it runs.
- **It finds the command without knowing where agent-fleet is installed,** in the order `SKILL.md` of this skill gives. An install path of agent-fleet written into the wrapper breaks at the next update.
- **Its scripts are named with `./`** as the first word of the commands in [Scripts in the folder](plugins.md#scripts-in-the-folder), and are executable.
- **Its `SKILL.md` states** what a task is and how completion is checked, what to ask the user before a run, and what a request from the page means where the meaning is particular to this work.

Check: in addition to the checks of each kind, `new` from the template, `run <folder> validate`, and a run that shows the additions in `status --json`. A trial job whose workers use the `shell` engine does this without spending usage ([its command](plugins.md#the-command-of-a-shell-worker)). Its shape, where the command only writes the file that `done` checks for:

```yaml
schema: agent-fleet.job/1
name: <job name that `runs` matches>
input: {dir: shared:<folder>/in}
output: {dir: shared:<folder>/out}
tasks:
  glob: {pattern: '*.txt', id: 'task-{stem}'}
engine_command: "cp {in_dir}/{path} <result file>"
done: {files: [<result file>]}
assignment: {claim_settle_seconds: 0}
runners:
  - {name: <worker>, host: <this ledger's name of the machine>, engine: shell}
```

`<this ledger's name of the machine>` is this machine's `host` setting, and `shared` stands for the name of one of its `roots` (both in `references/settings.md` of the `setup-fleet` skill). `start <folder> --go` starts it; without `--go` no worker takes a task. `claim_settle_seconds` is the wait between a worker offering to take a task and starting it, for every task, so that machines that sync a folder agree on who has it (default 180). 0 suits a trial on one machine; a job for several machines keeps the default.
