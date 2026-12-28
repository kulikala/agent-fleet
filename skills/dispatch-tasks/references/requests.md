# Requests, commands and logs

`<run>` is a run id. `run <run> validate` and `simulate` also take the folder of a job definition.

## Requests

Send with `op <run> <kind> [<target>…] [key=value…] [--text "<text>"] [--by "<person>"]`. Targets are worker names or task ids. Values are read as JSON, else as text. The request is applied to this machine's workers at once; other machines apply it to theirs after the folder syncs.

| Kind | Target | Arguments and effect |
|---|---|---|
| `fleet.start`, `fleet.stop` | none | All workers that are not retired, except those stopped with `worker.stop`, which stay stopped until `worker.start`. A stopped worker takes no new task; running tasks finish |
| `fleet.close` | none | Ends the run for good |
| `fleet.refresh` | none | Each machine checks its workers and tasks and reads the usage of all its workers again |
| `worker.start`, `worker.stop` | worker | Start or stop one worker |
| `worker.release`, `worker.unrelease` | worker | Retire a worker, or bring it back. A retired worker accepts only `worker.unrelease`, and tasks cannot be pinned to it (`worker.stop` only pauses) |
| `worker.set` | worker | One or more of `concurrency` (1–32), `usage_cap`, `label`, `account` and the extra fields the engine declares |
| `worker.add` | new name | `host` and `engine` required, with the values of a `runners` entry ([job.md](job.md)); `concurrency` (default: the job's `parallel.default.<engine>`, else the engine's), `usage_cap`, `label`, `model`, `effort` and the engine's fields. Send `worker.start` for it afterwards. `parallel.max_total` stays; to raise it, change the job and `start` it again |
| `task.priority` | task | `priority` (−1000 to 1000) |
| `task.pin` | task | `runner` or `host`; neither clears the pin. Pending and paused tasks only |
| `task.skip` | task | `--text` gives the reason. Not for running or done tasks |
| `task.unskip` | task | Bring back a skipped task |
| `task.retry` | task | Failed, paused or unresponsive tasks start over. `--failed` without a target retries every failed task |
| `task.rerun` | done task | Adds a copy of the task with id `<id>-<n>`; the original stays. Optional `priority`, `pin_runner` or `pin_host` |
| `usage.refresh` | none | Each machine reads its stale usage values again |
| `alert.resolve` | none | `key` of an item in the page's Needs attention list (the page sends it) |
| `run.set` | none | `language`: changes the run's language; empty or `default` clears the one set by a request. A code must have a pack on the machine that accepts the request |
| `request`, `comment` | optional | `--text`; the driving session (the one following the run) answers with `reply` |

In a request, `usage_cap` is `none` or the two-window form: percentages from 50 to 95 or `none`, and `spread` for `seven_day`, for example `usage_cap='{"five_hour": 90, "seven_day": "spread"}'`. The `'90'` and `weekly-spread` forms are refused.

A request is `accepted` until every machine concerned has confirmed it, then `applied`; or it is `rejected` (refused on checking, with the reason) or `failed` (passed the check, but a machine could not apply it). The page owner may send every kind, other viewers only `comment`. Limits: text 4000 characters, target 300, arguments 2000 as JSON; each `page plan` takes up to 200 requests from the owner and 20 from each other person.

## Commands

`page take --slug <slug> --file <file>` takes in the requests of a page from the file that `db_list` saved (`-` reads standard input, for a tool that returns the documents instead of a file). It applies those for this machine at once, and the other machines apply theirs after the ledger has synced; requests already taken in are skipped. In its output, `next` lists what is left for you to do, in order. When no updater runs, that includes writing the field `ops` to the page's database, so that the page shows the results before an updater has started.

`reply <run> <op-id> --ask "<question>"` shows the question on the page, to its owner, until `reply … --result`. `--ask ""` removes the question once it is answered, if the work after that takes long. While a permission prompt or a dialog blocks the session set with `notify`, the updater, if it runs, marks open text requests as waiting even though no question was recorded.

`wait <run> [--timeout <s>] [--ignore <task>]` returns when: no task is left to take or running; a task fails or stops responding; no task is running and no worker is asked to start (so before the start request it returns at once); or every worker asked to start is on a stopped machine or one silent for `assignment.claim_lease_seconds` (default 1800). The result lists such workers in `stalled_workers` (tell the user which machines to check) and `fleet`, `closed` for a closed run. Run it in the background.

## Milestones

A milestone is one JSON file under the `events` place: `{"schema": "agent-fleet.milestone/1", "format": 1, "kind", "title", "run_id", "time", "host", "seq", "fields"}`. `fields` holds what is known of `reason` and `output`.

| `kind` | Written when |
|---|---|
| `work_stopped` | A task failed, a worker needs a login, tasks stopped responding, or the run waits for sync |
| `work_completed` | No task is left |
| `change_detected` | Progress: this machine finished more tasks, at most once in 30 minutes |

Each record also goes to this machine's receivers: the entries of `events.command`, those of `<plugin folder>/events/*.yaml`, and the functions listed in `SINKS` by a plugin's `*.py`, which are called with the record. An entry is a command, which reads the record on standard input, or `{command, kinds: [<kind>], timeout: <seconds, default 60>}`. A plugin folder's receivers get only the records of jobs whose name its `runs` patterns match. A receiver that fails or times out stops neither the others nor the run, and is reported in the output of the periodic step.

## Logs

To find why a task failed, read its reason with `run <run> show <task>`, then `stdout.jsonl` and `stderr.log` in `<work_dir>/<local_dir>-<last 8 characters of the run id>/<task>/<attempt>/` on the machine that ran it. `<attempt>` is `1`, `2`, …, or `g<generation>-<n>` after a retry. `show` reads the ledger, so it works from any machine; for another machine's logs, ask whoever runs it.
