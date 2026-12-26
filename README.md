# agent-fleet

agent-fleet splits many similar tasks, such as summarizing a few hundred documents or checking every configuration file in a folder, across workers on one machine, or on several that share a synced folder. You describe the tasks in a job: a folder with the job definition (`job.yaml`) and, for coding agents, an instruction file (`prompt.md`). A run is the whole execution of one job. Each worker runs tasks on one machine with one engine: a coding agent (Claude Code, Codex, OpenCode, or [sidecar-agent](https://github.com/kulikala/sidecar-agent), which runs Claude with the token of a Claude account you choose) or a shell command. Workers resume interrupted tasks. Claude Code, Codex and sidecar-agent workers pause before reaching the usage cap you set; OpenCode and shell workers have no cap.

A progress page, published as a Claude artifact, shows each run's tasks, workers, usage, outputs and requests. A request is an instruction to a run, such as starting a worker or retrying a task. From the page you can start, stop and add workers, retry tasks, change task priorities and ask your Claude Code session questions about a run. If you share the page, others, even with edit access to the artifact, can send only one kind of request: a comment.

Use agent-fleet instead of your coding agent's own parallel subagents when work has to continue after the session closes, spread over machines, engines or accounts, or stay under a usage cap. It does not suit a single task, or tasks that need your answers while they run.

## Skills

Ask Claude Code in your own words; it picks the skill.

| Skill | What you do with it | For example |
|---|---|---|
| [`dispatch-tasks`](skills/dispatch-tasks/SKILL.md) | Start and run work: describe the tasks, start a run, follow the run on the progress page, retry what failed and close the run | "Summarize every file in this folder with two workers" |
| [`setup-fleet`](skills/setup-fleet/SKILL.md) | Set up this machine, join or leave a shared ledger (the record of all runs), or repair the machine's settings or timer (which keeps workers going) | "Set up agent-fleet on this machine" |
| [`customize-fleet`](skills/customize-fleet/SKILL.md) | Extend agent-fleet with [plugin folders](#plugins), or with your own skill for one kind of work, such as summaries | "Add a column to the page with each summary's word count" |

## How it works

- Your Claude Code session, with the dispatch-tasks skill, writes the job, publishes the page and handles what needs judgment, such as requests written in plain words and failed tasks.
- The ledger is a folder of small files that machines only add, never rewrite. It records who took which task and what happened. When several machines take part, it is in the synced folder.
- The updater is a background sub-agent of your session. It runs on a small, fast model, uses your Claude plan, and carries requests from the page to the ledger and status back.
- Every 2 minutes, the timer runs `agent-fleet tend` on each machine that has workers and on your session's machine. It starts that machine's workers and, on your session's machine, sends the session a notice of what happened in its runs, such as a failed task. No model decides what it does.

Workers keep running after you close the session. The page updates and takes requests only while the session is open.

```text
 you ──► progress page (Claude artifact and its database)
              ▲ status, replies        │ requests
              │                        ▼
 your Claude Code session ───────► updater (background sub-agent)
                                       │
                                       ▼
              ┌──── ledger: append-only files in a synced folder ────┐
              ▼                                                      ▼
   your machine: timer (every 2 min)                another machine: timer
     └─ workers ─► engines ─► output folder           └─ workers ─► engines
```

Design details are in [architecture.md](skills/dispatch-tasks/references/architecture.md).

## Requirements

- Install Claude Code, Codex, OpenCode and sidecar-agent only for workers that use them. You can start runs and send them requests with commands alone.
- For the progress page, Claude Code with its artifact tools. Without them, run everything with commands.
- Python 3.12 or later with [uv](https://docs.astral.sh/uv/).
- macOS or Linux. On Windows, use WSL.
- For more than one machine, a folder that any sync tool keeps on all of them, with files stored locally (not online-only). One machine needs only a local folder.

## Installation

Every method installs the three [skills](#skills), and `dispatch-tasks` holds the `agent-fleet` program. On each machine that starts runs or has workers, install with one of methods 1 to 4. Methods 1 to 3 also serve coding agents other than Claude Code: those agents can start runs and send them requests with commands. The engine a worker runs does not need these skills.

Method 5 makes the skills available in conversations in the Claude apps and Cowork, but does not replace methods 1 to 4 on machines that start runs or have workers.

The timer and workers call agent-fleet through the launcher, a small script at `~/.local/state/agent-fleet/bin/agent-fleet`. The `shim` subcommand of `scripts/agent-fleet` in the installed `dispatch-tasks` folder creates it; the `setup-fleet` skill runs it for you, and [Running agent-fleet with commands](docs/manual.md#set-up-and-start-a-run) shows the command. After an update, you do not need to create it again.

<details>
<summary>1. <code>npx skills add</code></summary>

```bash
npx skills add kulikala/agent-fleet --skill '*' -g
```

Update:

```bash
npx skills update -g
```

</details>

<details>
<summary>2. <code>gh skill install</code></summary>

```bash
gh skill install kulikala/agent-fleet --all --scope user
```

Update:

```bash
gh skill update --all
```

</details>

<details>
<summary>3. <code>npx openskills install</code></summary>

```bash
npx openskills install kulikala/agent-fleet -y
npx openskills sync -y
```

This installs the skills into the current project. The launcher does not search project folders, so from the project folder, run `.claude/skills/dispatch-tasks/scripts/agent-fleet shim --dir ~/.local/bin` once, and again if you move the project.

Update:

```bash
npx openskills update
npx openskills sync -y
```

</details>

<details>
<summary>4. Claude Code plugin</summary>

In Claude Code:

```text
/plugin marketplace add kulikala/agent-fleet
/plugin install agent-fleet@agent-fleet
```

To update, run these in a terminal, then restart Claude Code:

```bash
claude plugin marketplace update agent-fleet
claude plugin update agent-fleet@agent-fleet
```

</details>

<details>
<summary>5. Claude apps and Cowork</summary>

Open Customize > Plugins, choose Add > Add marketplace, and enter `kulikala/agent-fleet`.

</details>

### Uninstalling

First remove agent-fleet from the machine: delete the `agent-fleet` command that `shim --dir` created, then call the launcher directly to remove the timer. Then remove the skills with the tool that installed them.

```bash
rm ~/.local/bin/agent-fleet
~/.local/state/agent-fleet/bin/agent-fleet timer remove
```

`timer remove` also stops everything on this machine and removes the launcher. If another `agent-fleet` command from `shim --dir` remains, `timer remove` keeps the launcher and lists that command. The skills and this machine's settings (including the ledger's location) stay, and the machine stays stopped until you run `resume --all` with the `dispatch-tasks` skill's `scripts/agent-fleet`.

## Quick start

### Set up the machine

Installing adds only the skills. Each machine that starts runs or has workers also needs to be set up once. You decide or prepare:

| What | Why it is needed |
|---|---|
| A name for the machine, such as `desk` | Jobs use the name to say where each worker runs. |
| A folder for the ledger | agent-fleet records every run there. For one machine, any folder under your home folder will do. For several, it must be in a folder that a sync tool, such as Dropbox or Syncthing, keeps on all of them. |
| A login for each coding agent your workers will use | Workers spend the usage of these accounts. For Claude Code workers, being logged in to Claude Code is enough. |

Then ask Claude Code, replacing the machine name and folder with yours. For one machine:

> Set up agent-fleet on this machine. Call it `desk` and keep the ledger in `~/agent-fleet`.

For several machines that share, for example, `~/Dropbox`, read [Who can run what](#who-can-run-what) first, then ask:

> Set up agent-fleet on this machine. Call it `desk`. My machines share `~/Dropbox`, so keep the ledger in `~/Dropbox/agent-fleet`.

The `setup-fleet` skill saves the name and the ledger's location, creates the launcher, checks the setup with `agent-fleet doctor` and starts the timer. Setup is complete when Claude Code reports that `doctor` found no problem and the timer is running.

### Start a run

Ask for the work, naming the folder to read and the folder for the results. For example, if you have Markdown files in `~/notes`:

> Summarize every Markdown file in `~/notes` with two workers, and put the summaries in `~/summaries`.

The `dispatch-tasks` skill asks about anything your request leaves open, starts the run and publishes the progress page, where you follow the run. Workers run unattended, with the access described in [Who can run what](#who-can-run-what). Unless you ask for another usage cap, Claude Code and Codex workers pause near 90% of the account's five-hour limit or 95% of its seven-day limit.

When every task is done, ask Claude Code to close the run. A closed run cannot be reopened.

### Add another machine

To share a run, the machines need the ledger, the input folder and the output folder in a synced folder. If your ledger is outside it, close your runs, then ask Claude Code to use a ledger in the synced folder. Earlier runs stay in the old ledger.

On the other machine, install agent-fleet and ask its coding agent to set it up as [above](#set-up-the-machine), with the same ledger folder and a different machine name. Then, on the first machine, name the new machine when you ask for work, or ask Claude Code to add workers for it to an open run.

To set up machines and start runs without a coding agent, see [Running agent-fleet with commands](docs/manual.md).

## Who can run what

> [!WARNING]
> Anyone who can write to the ledger folder can run any command or agent, through a job definition, under your user account on every machine that uses the ledger.

Share the ledger folder only with people you would let run commands on your machines. No machine asks for approval before running what they write. A machine is exposed once agent-fleet on it is set to this ledger and its timer or `tend --loop` is running, and also when you or a coding agent there run agent-fleet commands. Requests in the ledger do not restart workers you stopped with `agent-fleet stop`, but stopping does not make a ledger safe to share with people you do not trust.

People who can only add files to a job's input folder cannot write jobs, but their file names and contents reach your workers. agent-fleet keeps file names from running as code in a job's shell commands, except where a command puts a name inside code for a program that agent-fleet does not recognize. An agent can also be misled by a file's name or content. When others supply the files, choose workers with limited permissions, as described below.

Workers run unattended. Claude Code and Codex workers can read any file but write only to the task's output folder, the run's work folder and the places in the job's `permissions.write`. Claude Code workers run no shell commands except agent-fleet's command for recording progress and those in `permissions.allow`. Codex workers run shell commands inside Codex's `workspace-write` sandbox. The shell commands of sidecar-agent workers cannot be limited to a list. Nothing in agent-fleet limits where OpenCode workers write (OpenCode's own permission settings decide). A `shell` worker has no limits. See [engines](skills/customize-fleet/references/plugins.md#engines).

## What leaves a machine

Written to the ledger, which everyone who shares the folder can read:

- the job definition, the instruction file (`prompt.md`) and each task's values for the instruction file's placeholders (such as the file name)
- folder locations, as `~/...` or `<root>:...`
- usage percentages and reset times, and the account names workers use (such as sidecar-agent token names, never the tokens)
- host names, workers' progress notes, requests and who made them
- the last part of engine output, and file names and sizes of results
- why a task failed: one line of the engine's error message, up to 200 characters. Folder paths and common forms of keys and tokens are removed from it; a secret in another form stays

Shown on the progress page and uploaded to claude.ai:

- the run's status, including the job definition, account names and the same line on why a task failed
- listings of the input and output folders
- the contents of files in those folders that the page owner opens, which people with edit access to the artifact can read too (viewers and commenters cannot)

Everyone who can open the page sees the status, file names and the values of any extra [page items](skills/customize-fleet/references/page-views.md#extra-page-items) and [tabs](skills/customize-fleet/references/page-views.md#tabs) you define. The contents of dot files, of files whose names suggest keys, credentials, secrets, tokens or environment settings (such as `*.pem` or `.env`) and of files holding a private key are not uploaded.

Folder listings and file contents are on by default. To turn them off for a job, add this to `job.yaml`:

```yaml
page: {files: false}
```

## Plugins

To add to agent-fleet without changing its files, put the additions in a plugin folder and register it on the machine with `agent-fleet plugins add <folder>`. These are agent-fleet's own plugins, not Claude Code plugins. A folder can add:

| Addition | What you get |
|---|---|
| [Engines](skills/customize-fleet/references/plugins.md#engines) | Workers that run your own agent CLI |
| [Links](skills/customize-fleet/references/plugins.md#link-providers) | A button on the page that opens the input or output folder in a web service, such as a cloud drive |
| [Page items](skills/customize-fleet/references/page-views.md#extra-page-items) and [tabs](skills/customize-fleet/references/page-views.md#tabs) | Your own values on the progress page, or whole tabs of tables, text and request buttons |
| [File openers](skills/customize-fleet/references/plugins.md#file-openers) | Files the page cannot show, converted to text or Markdown |
| [Milestone receivers](skills/customize-fleet/references/plugins.md#milestone-receivers) | Your own command, run when a run's work stops or completes, and at most every 30 minutes with its progress |
| [Job templates](skills/customize-fleet/references/plugins.md#job-templates) | Job folders to start from: `agent-fleet new --list` lists them, `agent-fleet new <name> <folder>` copies one |
| [Language packs](skills/customize-fleet/references/languages.md) | More languages, or your own wording |

A plugin folder's code and commands run with your user account's rights, so register only folders you trust. Only a machine's own settings can name plugin folders; a job or the ledger cannot. To reuse a setup for one kind of work, you can bundle a plugin folder with a [skill of your own](skills/customize-fleet/references/wrapper.md).

## Languages

The progress page and the command output can be shown in any language that has a [language pack](skills/customize-fleet/references/languages.md). English and Japanese packs are included. For another language, or different wording for an included one, ask your coding agent to write a pack. The page shows the run's language: a run that Claude Code starts uses the one you write in, the page owner can change it in the page's Settings tab, and each viewer can pick another language for their own browser only. The page offers the packs registered on the machine that runs the updater; command output uses each machine's `language` setting.

## Development

Run the tests from the repository root:

```bash
uv run --with pytest --with pyyaml python -m pytest -q tests
```

To build and check the progress page, see [page/README.md](page/README.md).

## License

[MIT](LICENSE)
