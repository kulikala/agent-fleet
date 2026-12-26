# Job definition

A folder with `job.yaml` and the prompt template (`prompt.md` by default; empty when there is none). `start` copies both into the ledger. Starting the same folder again after a change makes a new version of the same run, and workers reload it. Done tasks stay done (`task.rerun` redoes one); failed ones need `task.retry`. Changes made by requests, added workers included, stay and override the new version, so change them with another request. Pass the same `--language` again. Leave out `--go`, which would also start workers stopped by `fleet.stop`. Renaming the job (`name`) or moving the folder makes a different run. The run id is `<name>-<8 hex digits>`, derived from the folder's place. A folder outside every root and the home folder gives an id that only this machine derives.

`output.dir`, `input.dir` and `permissions.write` are places that every machine can resolve: `<root>:<relative>` or `~/<relative>` , where a root is a named shared folder (Places in `references/settings.md` of the `setup-fleet` skill).

## Required fields

| Field | Value |
|---|---|
| `schema` | `agent-fleet.job/1` |
| `name` | Letters, digits, `-`, `_`, starting with a letter or digit |
| `output.dir` | Where results go; each task writes into `<output.dir>/<task id>/`. When tasks with `after` run on more than one machine, it must be below a root |
| `tasks` | Exactly one of `list` (task rows), `glob` (`{pattern, id}`: one task per file that the pattern matches below the input folder, or below the job folder without `input.dir`; `**/` includes subfolders, and hidden files are left out; `id` defaults to `{stem}`) or `command` (run in the job folder by `start`, `validate` and `simulate`, one JSON task per output line, input folder in `AGENT_FLEET_IN_DIR`, 120 s limit) |
| `runners` | Workers, each with `name` (unique), `host` (the `host` setting of the worker's machine, which `agent-fleet config show` prints there) and `engine` (`claude`, `codex`, `sidecar`, `opencode`, `shell`, or one a plugin adds; `agent-fleet plugins list` shows those this machine knows) |

## Optional fields

| Field | Value and default |
|---|---|
| `title`, `description` | Shown on the page |
| `language` | Language code the run's page opens in, such as `fr` or `pt-BR`. `start --language` overrides it. The pack must be registered on the machine that starts the run |
| `input.dir` | Folder the tasks read. The tool does not write to it. If a sidecar worker must not edit the originals, give a copy of the folder |
| `output.publish` | `on_done` (default): the task writes in a folder on the worker's machine, and the results are copied to the output folder when done. `direct`: it writes in the output folder |
| `tasks.id_pattern` | Regular expression for task ids |
| `stages` | Names in order. A stage's tasks can be taken once all earlier stages are done or skipped |
| `prompt.template` | Path relative to the job folder |
| `order.sort` | List of `priority`, `weight` or `id`, each with `asc` or `desc`. Default `priority desc`, `weight asc` |
| `parallel.max_total` | Running tasks across the whole run. Default 1 |
| `parallel.default` | Concurrency per engine for workers that give none |
| `assignment.claim_settle_seconds` | Wait for sync before a claim counts. Default 180 |
| `assignment.claim_lease_seconds` | Silence after which a worker counts as unresponsive. Default 1800; must exceed the settle time |
| `assignment.planner_host` | A `host`: only that machine may `start` the job |
| `setup.command` | Run in `{local_dir}` before a task's first attempt |
| `done.files` | Files that must exist, relative to `{out_dir}` |
| `done.command` | Run in `{out_dir}`; exit 0 means done |
| `done.reported` | `true`: the engine must also call `{q} note … --reported` |
| `finish.command` | Run once in `{local_dir}` after completion is verified and results are copied, 600 s limit. A failure keeps the task from being done. Make it safe to run twice |
| `finish.dry_run_env` | When this environment variable is set, `finish.command` is skipped. Default `AGENT_FLEET_NO_FINISH` |
| `limits.timeout_minutes` | Time limit of an attempt and of `setup`. Default 720 |
| `limits.retries` | Times a failed or timed out attempt is resumed automatically before the task becomes `failed`; an error the engine classes as fatal fails at once. Default 1 |
| `limits.quick_fail_seconds`, `quick_fail_limit`, `quick_fail_wait_seconds` | For Codex: a failure within `quick_fail_seconds` (default 180) of the start is retried after `quick_fail_wait_seconds` (default 1800), at most `quick_fail_limit` (default 3) times |
| `engine_command` | Command that `shell` workers require, run in `{out_dir}`. The one of a worker comes before the one of the job |
| `local_dir` | First part of the run's folder name below `work_dir` (a setting of the machine); `-<last 8 characters of the run id>` is added. Default `name` |
| `permissions.write` | Extra places the engine may write to |
| `permissions.allow` | Extra tool rules for Claude Code workers |
| `page.columns` | Task values shown as columns: names or `{key, label}` |
| `page.files` | `false` hides input and output folders and file contents on the page. Default `true` |

A task id uses letters, digits, `.`, `_` and `-`, starts with a letter or digit, and is unique. When a file of a `glob` gives no such id, the job does not start; use `list` or `command` for such files.

With no `done` field, exit code 0 alone means done.

Task row: `id` (required), `vars` (values for the templates; strings, numbers or lists of them), `weight` (relative size, default 1; `simulate` scales duration by it), `priority` (higher first under the default order; default 0), `after` (ids that must be done first; a skipped one does not count), `stage`, `skip` (a reason), and `pin_runner` or `pin_host`.

Worker row, besides the required fields: `model`, `effort`, `concurrency` (default per engine), `account` (for sidecar-agent, the token name) and `account_aliases` (other names under which sidecar-agent's logs record that token), `engine_command`, `label`, `released` (`true`: the worker is retired and takes no task), `usage_margin` (points below the cap at which no new task is taken; default 3; the seven-day window uses the smaller of this and 1) and `usage_cap`.

A cap is a percentage of the account's plan usage in the five-hour or seven-day window. `usage_cap` is one of:

| Value | Meaning |
|---|---|
| `none` (default) | No cap |
| `{five_hour: <percent\|none>, seven_day: <percent\|spread\|none>}` | A cap per window |
| `'90'`, `'95'` | Five-hour at that value, seven-day at 95 |
| `weekly-spread` | Five-hour 80 from 22:00 to 06:00 and 60 otherwise; seven-day `spread` |

`spread` rises from 20% at the start of the seven-day window to 80% one day before its reset.

## Values in templates

`{...}` in the prompt, `setup`, `done`, `finish`, `engine_command` and `vars` is replaced by the values below; braces that name no value, such as those of JSON, stay.

| Value | Content |
|---|---|
| a `vars` name (letters without accents, digits, `_`); with `glob`, `{path}`, `{name}` (file name), `{stem}` (without its extension) | Task values. A value in `vars` can itself contain the values in the other rows of this table, but no task value. `{path}` is relative to the input folder: write `{in_dir}/{path}` to open the file |
| `{task_id}`, `{gen}`, `{runner}` | Task id, retry generation (0 first), worker name |
| `{in_dir}`, `{output_dir}` | Input folder (empty without `input.dir`) and root of the output folder, as paths on this machine |
| `{out_dir}` | Where this task writes |
| `{local_dir}` | Path of the run's folder on this machine |
| `{q}` | The command that records progress: `{q} note <task> --runner <name> --step <text> [--memo <text>] [--reported]` |

In the prompt, a list value written alone on a line (`- {input}`) becomes one line per item.

In a command (`setup`, `done.command`, `finish`, `engine_command`), the shell that runs the command does not read a value as code, but another program that the command calls can. `{q}` is itself a command with its arguments.

- The value of `{...}` stays part of one word, with or without quotes around it. For several words, use a list value without quotes: each item is one word.
- Do not write `{...}` inside code that another program reads: the text given to `eval`, `sh -c`, `ssh`, `python -c`, `awk`, `make`, or a script that the command writes. Do not put a shell variable that holds such a value there either. Pass the value as an argument: `sh -c 'cat "$1"' sh "{in_dir}/{path}"`. Where the tool notices such code, it refuses a value that has a control character or one of `` ` $ " ' \ ; & | < > ( ) * ? [ ] { } ~ # ! ^ ``: the job does not start, or the task fails if the job already runs. In shell arithmetic it accepts only numbers. It does not notice every program.
- A value that starts with `-` can be taken as an option. Write a path in front of it, as in `"{in_dir}/{path}"`.
- The one exception is a value that is itself a command: `sh -c "$AGENT_FLEET_VALUE_<name>"`, with its name in the `vars`, runs it. Do this only with values the job's author wrote.

For Claude Code workers, `{...}` in `permissions` is replaced too, and the job does not start when a task value there has one of those characters or a comma, because such a value could widen the permission.
