# Plugins

A plugin folder is a folder that this machine's settings name in `plugin_dirs` (with no entry, `<config folder>/plugins`):

```text
<plugin folder>/plugin.yaml          optional manifest
<plugin folder>/*.py                 ENGINES, LINK_PROVIDERS, OPENERS and/or SINKS lists
<plugin folder>/engines/*.yaml       declared engines
<plugin folder>/ui/*.yaml            extra page items and tabs
<plugin folder>/openers/*.yaml       file openers
<plugin folder>/events/*.yaml        milestone receivers
<plugin folder>/templates/<name>/    job folders for `agent-fleet new`
<plugin folder>/lang/<code>.json     language packs
```

Files whose names start with `.` or `_` are ignored.

The `*.py` files of every loaded folder are imported by any command, whatever jobs the folder's `runs` names.

### Manifest

`plugin.yaml` has these optional keys:

| Key | Value |
|---|---|
| `name` | Letters, digits and `-`. The folder's registration name unless `plugins add --name` gives one |
| `requires` | A string of one or more comparisons joined with `,`, each `>=`, `<=`, `==`, `!=`, `>` or `<` and a version number, met by the installed version (`agent-fleet --version`) |
| `runs` | A glob pattern or a list of them, matched on the job's `name`. Page items, tabs, openers and receivers of the folder apply only to matching jobs (default: every job). Engines, links, templates and language packs apply to the whole machine |

A `plugin.yaml` that cannot be used, or a `requires` this version does not meet, leaves the whole folder unloaded.

### Register

`agent-fleet plugins add <folder> [--name <name>]` registers a folder; the default folder stays registered when the settings named none. Adding the same name or folder again replaces that entry, which repairs a folder that moved. Each machine that needs an addition registers the folder (or holds the setting) itself:

| Addition | Machine |
|---|---|
| Page items, tabs, openers, links, language packs | The one that runs the updater, which builds the page |
| Engine | Each machine with a worker of that engine |
| Milestone receiver | Each machine with a worker in the run; its periodic step writes the milestones |
| Job template | The one where `agent-fleet new` is run |

For engines, links, openers and templates of the same name (openers: the same `id`), the one loaded later replaces a built-in or earlier one, folders being loaded in the order of `plugin_dirs`. Page items and tabs differ: the first definition of an `id` is kept and a later one is ignored with a warning.

### Scripts in the folder

In the `command` of a `ui` item or tab, an opener or a receiver written in a plugin folder, a first word that starts with `./` is a path from the plugin folder itself (not from the sub-folder of that file), so the folder works wherever it is installed. Later words are not resolved, so make the script executable and name it first. A declared engine's `command` and `executable`, and commands in the machine's settings, are used as written.

## Engines

`validate` and `start` stop when a worker of this machine has an engine it does not know or cannot run. For a worker of another machine they only warn, and only when this machine does not know the engine; that machine decides whether it can run it.

In the table, the writable places of a task are its output folder, the run's folder on the worker's machine and the job's `permissions.write`, and the progress command is the one a run calls to record its progress (`{q}`). `permissions`, `after` and `stages` are job fields.

| Engine | Needs | Default concurrency | Reads usage, records cost | What the engine can read and write |
|---|---|---|---|---|
| `claude` | `claude` logged in (the worker's `account` is empty or `login`) | 2 | usage, cost | Reads anywhere. Writes in the writable places. Shell: only the progress command and `permissions.allow`. Anything else is refused |
| `codex` | `codex` logged in | 1 | usage | Codex `workspace-write` sandbox with the writable places; reads anywhere |
| `sidecar` | `sidecar-agent` (a separate tool that runs Claude Code under a chosen account token) on `PATH` or `engines.sidecar.executable`; the worker's `account` names a token | 2 | usage, cost | Edits accepted in the writable places and in the input folder (and, with `after` or `stages`, the whole output folder). Model defaults to `sonnet`. Shell commands cannot be limited to a list |
| `opencode` | `opencode` | 1 | cost | The task's writable places are allowed through OpenCode's settings; OpenCode's permission settings on that machine decide the rest. No option limits where it writes |
| `shell` | `engine_command` in the job or worker | 4 | none | Runs the command with `/bin/sh -c` as that user, with no restriction, in the task's output folder. Records no `result` |

### The command of a `shell` worker

`engine_command`, in the job or in a worker, is the whole work of a task:

- `/bin/sh -c` runs it on the worker's machine, in the task's output folder.
- `{…}` stands for the task's values, each passed as one word (code inside the command, such as the text for `sh -c`, must not contain them): `{task_id}`, the task's `vars` (with `glob`, `{path}`, `{name}`, `{stem}`), `{in_dir}`, `{out_dir}`. All of them are listed in Values in templates of `references/job.md` in the `dispatch-tasks` skill.
- Exit code 0 means the engine finished, and the job's `done` checks then decide whether the task is done. Exit code 2 fails it at once; another code is retried as `limits.retries` says.
- `./` is not resolved, and a file of the job folder is not sent to workers. Write the script inside the command, or call a program installed on every worker's machine.

### Declared engines (YAML)

For a simple command-line agent, write `engines/<name>.yaml`:

| Field | Meaning |
|---|---|
| `name` | Required. What a worker writes in `engine:` |
| `command` | Required. Split into words as a shell would; no shell runs it |
| `label`, `icon` | Shown on the page (`icon` is a [lucide](https://lucide.dev) name) |
| `executable` | Looked up on `PATH` to tell whether the engine can run here |
| `session_flag` | A string, such as an option name. When a task resumes, `{session_args}` is its words followed by the session id. Without it every run starts fresh |
| `sandbox_args` | A string of command words that limit where the engine may write; `{sandbox_args}` is those words, filled |
| `isolation` | Text describing what it can restrict |
| `fields` | Extra fields of the add-worker form: `{key, label, type: text\|number\|select, options, required}` |
| `default_concurrency` | Default 1 |

`command` and `sandbox_args` can use the job's template values, the worker's value of each `fields` key as `{<key>}`, and `{prompt}`, `{prompt_file}`, `{workdir}`, `{model}`, `{effort}`, `{account}`, `{session}`, `{session_args}`, `{sandbox_args}`, `{writable}` (the writable places) and `{materials}` (folders it reads: input, and output when the task follows others).

- A word that is only `{writable}` or `{materials}` becomes one word per folder; inside a longer word the folders are joined with blanks.
- An empty value drops its word, together with an option written just before it.
- A `{<key>}` of a field the worker leaves unset stays in the command as written, so make such a field `required`.
- The engine gets the task only through `{prompt}` or `{prompt_file}`: its standard input is empty.

What a declaration does not say is decided like this: the result is the last line printed; no cost or usage is recorded; the session id is read from a JSON line with `session_id`, `thread_id` or `sessionID`, or a line `Session ID: <id>`; exit code 0 is done and anything else failed; only `sandbox_args` restricts the engine.

### Python engines

Subclass `agent_fleet.plugins.engines.Engine` and list instances in `ENGINES`. The docstrings in `scripts/agent_fleet/plugins/engines/__init__.py` of the `dispatch-tasks` skill define every attribute, method, argument, return value and field of `ctx`; the built-in engines beside it are working examples. In addition:

- `local_paths` in `usage` are the output files of this worker's recent tasks, and `now` in `probe` is in epoch seconds. A reading has the shape that `_combine` in `scripts/agent_fleet/usagelib.py` returns.
- `classify` is called only when the exit code is not 0; `quick_seconds` is the job's `limits.quick_fail_seconds`. Return one of the module's constants:

| Result | Effect on the task and worker |
|---|---|
| `INTERRUPTED` | Paused, and continued later |
| `AUTH` | Paused, and the worker waits until it is restarted |
| `LIMIT` | Paused, and the worker waits 30 minutes |
| `FATAL` | Failed, not retried |
| `QUICK` | The worker waits `limits.quick_fail_wait_seconds` and tries again, up to `limits.quick_fail_limit` times |
| `FAILED` | Retried up to `limits.retries`, then failed |

Check for any engine: `plugins list --json` lists it, and `run <folder> validate` passes on this machine for a job with a worker of it.

## Link providers

A link adds a button that opens the job's input or output folder in a browser. The setting `links` is a list; the first entry applies whose `root` is that folder or contains it. `root` is a place, `~/<relative>` or `<root name>:<relative>` (Places in `references/settings.md` of the `setup-fleet` skill), and must exist on the machine that builds the page. Without a matching entry, the page offers "copy path". Only `https` URLs are used, and local paths are not put on the page.

| Provider | Entry keys | Link |
|---|---|---|
| `local` | `root` | None; keeps a later, wider entry from applying |
| `sharepoint` | `root`, `url` (https URL of the same folder) | Folder, subfolders and SharePoint's document viewer for files |
| `command` | `root`, `command`, optional `label`, `timeout` (10 s), `keep` (86400 s) | Runs your command once per place, with the local path as the last argument and the place in `AGENT_FLEET_PLACE`. It prints an https URL, or JSON `{folder, child, file, label}` |

`folder` is the URL of the folder itself. `child` and `file` are templates that the page fills for a subfolder or file below it: `{base}` is the `folder` URL, `{path}` the URL-encoded path below the folder, `{name}` the encoded last part, `{parent}` the encoded path of its parent folder, and `{/parent}` is `/` followed by `{parent}`, or empty for what lies directly in the folder.

A Python provider subclasses `agent_fleet.plugins.links.Provider` and is listed in `LINK_PROVIDERS`; `provider:` in an entry is its `name`. The docstrings in `scripts/agent_fleet/plugins/links/__init__.py` of the `dispatch-tasks` skill define `link(place, setting)` and what it returns.

Check: `run <run-id> status --json` has the URLs under `links`.

## File openers

An opener turns a file the page cannot show (a binary file) into text or Markdown, on the machine that builds the page, when the page owner opens it. A file the page can show as text is shown as it is unless the opener sets `text_too`. Write `openers/<name>.yaml`:

| Field | Value |
|---|---|
| `id` | Required. Letters, digits, `.`, `_`, `-` |
| `match` | Required. A pattern or list of patterns on the file name, case ignored. The first opener that matches is used |
| `command` | Required. No shell runs it; the path of a temporary copy of the file is added as the last word, and the text is what it prints. Exit code 0 means success |
| `label` | Text, a message key of a language pack, or `{<language code>: <text>}`. Default: the `id` |
| `as` | `text` (default) or `markdown` |
| `timeout` | Seconds for the command, default 20. Reading one file is limited to 20 seconds in all, so a longer value has no effect |
| `text_too` | `true`: also used for files the page could show as they are |

Files the page never sends and files over 50 MB are not handed to an opener. Output over 1 MB is refused, and output holding a private key is withheld.

A Python opener subclasses `agent_fleet.plugins.openers.Opener`, sets `id` and `patterns` (or overrides `match(name)`), implements `open(path)` returning `{"text": …, "format": "text"|"markdown"}`, and is listed in `OPENERS`. A declared command is killed at the time limit; a Python `open` that hangs cannot be stopped and keeps running in the process, so prefer a command for anything that might hang.

Check: `plugins list --json` shows the opener, and a run's status has its `id` in `job.openers`.

## Milestone receivers

A receiver gets each milestone of a run: a command in `events/*.yaml`, or a Python function `f(record)` listed in `SINKS` of a `*.py` file, whose `record` is the milestone as a dict. The YAML entry, the record's keys and the milestone kinds are in Milestones of `references/requests.md` in the `dispatch-tasks` skill. A YAML command is run by a shell, and `./` at its start names a file of the folder. A function that raises or runs past 60 seconds is reported like a failing command.

Receivers are separate from the notices that wake the session driving the run; to get those in your own command, set `notify.command` (the `notify` setting in `references/settings.md` of the `setup-fleet` skill).

Check: `plugins list --json` shows a YAML receiver; try the command or function on a record from `events list --json`. Once milestones are written, a failing receiver appears under `receivers` in the output of `tend`.

## Job templates

A folder `templates/<name>/` holding `job.yaml`, its prompt template (`prompt.md` unless `prompt.template` names another; a `shell` job needs none) and whatever the job needs. `<name>` is made of letters, digits, `.`, `_`, `-`. `agent-fleet new <name> <folder>` copies it to a folder that does not exist yet, and `new --list` lists the templates. Job definition fields are in `references/job.md` of the `dispatch-tasks` skill. Only `job.yaml` and the prompt template go to the ledger, so a command in the job cannot count on other files of the job folder on a worker's machine.

The `name` of the template's `job.yaml` is what the folder's `runs` is matched against. The copy is only a start: the user supplies the input files, sets the places and names this ledger's machines in `runners`. `run <folder> validate` passes with a warning while the input folder of a `glob` job has no file.

Check: `new --list` lists the template, and a copy made with `new`, with its places and workers filled in, passes `run <folder> validate`.
