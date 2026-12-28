# Data shared by `agent-fleet` and the page

The Python side is in `skills/dispatch-tasks/scripts/agent_fleet/`, the page in `page/src/`. Terms: a run is one job being worked on; a task is one item of it; a worker takes tasks and runs them on one machine; the session is the Claude Code session that drives the run ([how it works](../README.md#how-it-works)).

## Packed data

The text `fdz1:` followed by standard base64 of zlib-compressed UTF-8 JSON (`packing.py`, `page/src/lib/pack.ts`). It contains no `<`, so it can sit in a `<script type="text/plain">` element.

## Messages

Text from the tool is either a plain string (written by a person or an engine; shown as is) or a message object `{"t": "<key>", "a": {<name>: <value>}}`. Values in `a` may be message objects. Tool messages use `msg.*` keys, page labels `ui.*` keys, texts of plugins `x.<plugin name>.*` keys; placeholders are `{name}`, `{app}` needs no argument and is the text of `ui.app.name` (what texts call the tool), and `<key>.one` applies when the argument `count` is 1. The page looks a key up in `i18n.overrides` of the viewer's language, then (for `ui.*`) the embedded pack of that language, then the status's pack of that language, then the status's `en` pack, then the embedded English, and finally shows the key.

## Where the page reads from

- **Embedded:** `<script type="text/plain" id="status-data">` holds one packed status. A page with several runs has one `<script class="status-data" data-run="<run id>" data-label="<name>">` per run instead.
- **Database:** `runs/<run id>` is `{title, rev, parts: {<part name>: <asset id>}}`. Each asset, read from `/_blob/<asset id>`, is one packed part and never changes. A higher `rev` replaces the status.
- `<script type="application/json" id="page-config">`: `{slug, receipt_ms, send_ms, db_ms, retry_ms}`, the artifact's id and the wait times.

| Part | Content |
|---|---|
| `base` | The status without `job`, `i18n`, `tasks` and `events`, plus `count` (number of tasks), `tasks` (`{<index>: row}`, rows that override the `t<n>` parts) and `events` (`{from, rows}`, the newest) |
| `job`, `i18n` | The value of that status key |
| `t<n>` | `{from, rows}`: task rows |
| `e<n>` | `{from, rows}`: older events |
| `fin`, `fout` | `{rows}`: file listing of the input or output folder, read when opened |
| `find`, `foutd` | Changes since that listing: `{at, state, more, count, max, del, set}`; `state` is `ok`, `missing` or `error` |

An event row is the array `[at, runner, host, what, task, text]`. A listing row is `[path, size, mtime, flag]`: a folder's path ends in `/`; flags are `h` (content not sent), `l` (link), `x` (unreadable) and `e` (folder listed only as a parent).

## Status

`status.py` builds it (schema `agent-fleet.status/1`). `fleet`, `closed`, `resolved_alerts` and `applied` come from the requests of the run and are added before the status is published (`dispatcher.snapshot_data`, `status.public_status`); the embedded status and the `base` part always have them.

| Key | Value |
|---|---|
| `schema`, `generated`, `host` | Schema id, ISO 8601 time, the machine that built it |
| `job` | Settings of the run (below) |
| `tasks` | Task rows (below) |
| `runners` | Worker rows (below) |
| `events` | `{at, runner, host, what, task, text}`, oldest first |
| `totals` | `all`, `done`, `running`, `pending`, `paused`, `failed`, `skipped`, `blocked`, `cost_usd` |
| `conflicts` | Messages about sync gaps between machines |
| `hosts` | Machine names |
| `fleet`, `closed` | `running` (a worker that is not released has been asked to start), `idle` or `closed`; whether the run is closed (boolean) |
| `applied` | Ids of the 30 most recently finished requests |
| `resolved_alerts` | Keys of alerts marked as handled |
| `i18n` | `{default, run, packs: {<code>: {name, messages}}, overrides?: {<code>: {<key>: <text>}}}`; `run` is the language set by `run.set`, or null; `overrides`, present only when there is one, holds the `ui.*` texts that a plugin or user pack replaces in `en` or `ja`, whose `ui.*` texts the page embeds |
| `engines` | `{name, label, reads_usage, measures_cost, icon, fields: [{key, label, type: text\|number\|select, options?, required}], isolation, hosts: {<host>: {available, reason}}}`. `icon` is a lucide icon name or null |
| `links` | `{input, output}`, each null or `{provider, label, folder, child, file}` |
| `places` | `{input, output}`, written as `~/...` or `<root>:...` |
| `ui_items` | `{defs: [{id, where: overview\|task\|worker, label, format: text\|number\|percent\|link\|badge}], values: {overview: {<id>: v}, task: {<task id>: {<id>: v}}, worker: {<name>: {<id>: v}}}}`. A link value is `{url, text}`; 92 means 92% |

**Added tabs.** When the machine that builds the status has tabs for the run, `ui_items` also has `tabs` and `values.tab`; otherwise neither key is present.

- `tabs`: up to 8 of `{id, label, icon, blocks, cut?}`. The tab's address in the page is `x-<id>`. `icon` is a lucide icon name or null. `label` is as for items. `blocks` is up to 12 of:
  - `{kind: values, items: [<id of an overview item>]}`
  - `{kind: table, rows: task|worker, columns: [<field of the row or id of a task or worker item>]}`. Ids and fields the status does not have are passed as they are.
  - `{kind: table, rows: command, id}` and `{kind: markdown, id}`: the content is `values.tab[<tab id>][<block id>]`, absent until there is one.
  - `{kind: action, label, text}`: a button that sends a `request` of kind `request` with `text` (owner only).
- `values.tab`: `{<tab id>: {<block id>: v}}`. For a table `v` is `{columns: [{label, format}], rows: [[cell]], cut?}`; a cell has the form of an item value of its format, or is null. For markdown `v` is `{text, cut?}`; the text is shown through the page's Markdown sanitizer.
- `cut: true` means the rest was left out: on a tab, blocks beyond 12; on a value, rows beyond 500 or content beyond 64 KB.

The `en` pack in the page is embedded at build time. The page's language is the viewer's saved choice, then `i18n.default`, then the browser's, then `en`. `i18n.default` already includes the effect of `run.set`; the page reads `i18n.run` only to show the owner which language the run is set to.

In `links`, `child` and `file` are URL templates or null. `{base}` is `folder`; `{path}` the encoded path below it; `{name}` the file name; `{parent}` the parent's path, empty for direct children; `{/parent}` the same with a leading `/`. The page shows only `https` URLs.

**`job`** has:

- `run_id`, `name`, `title`, `description` (strings), `version` (number of the job definition in use) and `run_fixed` (always true).
- `stages`: list of stage names. `parallel`: `{max_total?, default?: {<engine>: <runs at a time>}}`. `assignment`: `{claim_settle_seconds?, claim_lease_seconds?, planner_host?}`. `done`: `{files?: [<name>], command?}`. `limits`: any of `timeout_minutes`, `retries`, `quick_fail_seconds`, `quick_fail_limit`, `quick_fail_wait_seconds`. These four are the job definition's values; a key the definition leaves out is absent.
- `input_dir`, `output_dir`, `def_dir`: places written as `~/...` or `<root>:...`; `input_dir` and `def_dir` may be `""`. `output_shared`: whether other machines can open the output place. `publish`: `on_done` or `direct`.
- `columns`: keys of the task variables shown as columns. `column_labels`: `{<key>: <label>}`.
- `source`: the text of `job.yaml`. `files`: whether file listings are on. `in_vars`: the task variables that hold a path below the input folder (`["path"]` or `[]`).

**Task rows** have `id`, `state` (`pending`, `running`, `paused`, `blocked`, `done`, `failed`, `skipped`), `runner`, `host`, `stage`, `after`, `vars`, `weight`, `priority`, `attempt`, `gen` (retry count), `started`, `finished`, `step`, `result`, `questions`, `history` (`{at, text}`), `cost_usd`, `stale`, `skip`, `pin_runner`, `pin_host`, `pin_issue`. Done tasks may have `files` (`{path, size}`, up to 50) and `files_more`.

**Worker rows** have `name`, `host`, `engine`, `label`, `model`, `effort`, `concurrency`, the engine's own fields, `alive`, `last_seen`, `released`, `standby` (no task to take), `hold` (why it waits), `running` (task ids), `done`, `cost_usd`, `usage_cap`, `usage_cap_local`, `usage` (below), and:

- `stopped`: true, false, or null if never started.
- `stopped_by`: `worker` (stopped by its own request; starting Fleet leaves it stopped), `fleet`, `version` (the run needs a newer version than the worker's; it starts again after the update), or `""`.
- `tool_version`: `{version, state, needed, restart}`. `version` is the worker's agent-fleet version, `""` when it is 0.3.0 or earlier. `state` is `current`, `old`, `unsupported` (older than `needed`, the oldest version the run works on; `""` for any), `updating` (its machine is updated, and the worker is about to restart itself) or `unknown` (the machine has not joined). `restart` is true for an `old` worker that has to be stopped and started, because its machine is updated already.
- `old_machines` (top level): `[{host, version}]`, machines without workers whose version is behind the newest in the run.
- `usage_cap_local`: the cap set by the machine's owner, or `none`. `usage_cap` is the run's cap; the lower one applies.
- `usage`: `{five_hour?, seven_day?, windows, at?, read_at?, using_extra_usage, error?}`. A key marked `?` is absent until the worker's machine has reported it.
  - `five_hour`, `seven_day`: `{pct, resets, cap}`. `pct` is the percentage used or null, `resets` an ISO 8601 time or null, `cap` the percentage at which the worker stops taking tasks (100 without a cap).
  - `windows`: `{<window name>: {used_percent?, resets_at?, observed_at}}`, every window the engine reported (`five_hour`, `seven_day` and the engine's own). `used_percent` is a percentage or null; `resets_at` and `observed_at` are ISO 8601 times. For `five_hour` and `seven_day`, `used_percent` and `resets_at` are left out when they equal `pct` and `resets` above.
  - `at`: when the usage was measured; `read_at`: when the machine last tried to read it; `error`: why that try failed (string or message object), `""` when it worked. `using_extra_usage`: true, false or null.

**Event `what`** is one of `task.started`, `task.done`, `task.paused`, `task.resumed`, `task.stopped`, `task.failed`, `task.reset`, `task.yielded`, `task.pin_changed`, `worker.started`, `worker.stopped`, `worker.reloaded`, `worker.adopted`, `worker.renamed`, `worker.account_changed`; or a progress step (string); or a message object. Codes are labelled with `ui.kind.<code>.label` and `.desc`.

## Requests

The page writes `requests/<viewer id>` as `{<request id>: {run, kind, target, args, text, at}}`; null cancels a request. The id is `op-` and 20 hex digits; `at` is an ISO 8601 time in UTC; a request without a target has `target` `""`. Only the owner may send kinds other than `comment`.

| Kind | `target` | `args`, `text` |
|---|---|---|
| `fleet.start`, `fleet.stop`, `fleet.close`, `fleet.refresh` | | |
| `worker.start`, `worker.stop`, `worker.release`, `worker.unrelease` | worker | |
| `worker.set` | worker | any of `concurrency` (1–32), `usage_cap`, `label`, `account`, engine fields |
| `worker.add` | new name | `host`, `engine`, and optionally `concurrency`, `usage_cap`, `label`, `account`, `model`, `effort`, engine fields |
| `task.priority` | task | `{priority}` (the page sends 1, 0, -1) |
| `task.pin` | task | `{runner}`, `{host}` or `{}` to unpin |
| `task.skip` | task | `text` optional |
| `task.unskip`, `task.retry` | task | |
| `task.rerun` | task | `{id}` of the new task; optionally `priority`, `pin_runner` or `pin_host` |
| `alert.resolve` | | `{key}` |
| `run.set` | | `{language}`; `""` returns to the job's or machine's language |
| `usage.refresh` | | |
| `file.open` | `in:<path>` or `out:<path>` | |
| `comment` | task, worker or other key | `text` |
| `request` | | `text`: a free request for the session to carry out, such as adding a task |

`usage_cap` is `"none"` or `{five_hour?, seven_day?}`, each 50–95; `seven_day` may be `"spread"` (a daily share). `text` is at most 4000 characters.

After writing, the owner's page sends a comment that starts with `agent-fleet ops <run id> --open` to Claude to wake the session. Without a database or a reachable session, the page offers text to paste: first line `agent-fleet ops/1`, instructions, then one JSON request per line, with `slug` and `viewer` when known.

## Replies

The tool writes `status/<viewer id>` (unrelated to the run status) as `{<request id>: {run, kind, target, args, text, at, state, result, taken_at, closed_at, host, waiting}}`. `state` is `accepted`, `applied`, `failed` or `rejected`; `result` is a string or message object; `waiting` lists machines yet to confirm. When a document grows too large, texts are cut, then finished requests keep only `run`, `kind` and `state` (`text`, `result` and `args` become null), and then the oldest are dropped.

A `file.open` reply also has `why`, `size`, `mtime` and `asset`: the id of an asset, read from `/_blob/<asset id>`, that holds a packed `{text, encoding}`. `why` is `binary`, `withheld`, `large`, `gone`, `denied`, `dir`, `off` or `error`.

A file opener of a plugin folder can turn a file into text. The reply then has `via` (the opener's id) and `format` (`text` or `markdown`), and the asset holds the opener's output; `size` and `mtime` stay those of the file. Both are `""` for a file sent as it is. `job.openers`, present only when files are on and openers apply to the run, lists `{id, label, match, text_too}`: `match` holds patterns on the file name (no regard to case) and `label` is a text, a message object or `{<language>: <text>}`. The page asks for a matching file even when its name says it is not text, or when it is over the size limit of a text file; `text_too` says that the opener is also used for text files.

## Capabilities

The artifact declares `skills/dispatch-tasks/scripts/agent_fleet/page-capabilities.json`: `db` rules, `user`, `assets` and `comments`. The rules let each viewer read their own `requests` and `status` documents, the owner read all of them, everyone who can view read `runs`, and viewers with interact access write their own requests.
