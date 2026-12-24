# Page views

## Extra page items

Define items in the `ui_items` setting or in `ui/*.yaml` files of a plugin folder (one mapping or a list), or copy a file in with `agent-fleet ui add <file>`, which copies only the YAML: an item that uses `./` works only when its folder is registered. The periodic step computes their values, and the page shows those of the machine that runs the updater. `agent-fleet tend <run-id>` there computes them now (a `command` only once its `every` has passed) and prints on stderr why a command failed.

| Field | Value |
|---|---|
| `id` | Letters, digits, `.`, `_`, `-` |
| `where` | `overview`, `task` or `worker` |
| `label` | Text, a message key of a language pack, or `{<language code>: <text>}` |
| `format` | `text` (default), `number`, `percent` (92 shows as 92%), `link`, `badge` |
| `value` | Template such as `{reviewer}`, or instead: |
| `command` | Prints `{"overview": …, "task": {<task id>: …}, "worker": {<worker name>: …}}`, where each `…` is the item's value itself |
| `text` | Template for the text of a `link` |
| `timeout`, `every` | For `command`: time limit (default 10 s) and interval (default 60 s) |

A template can use:

- for a task: its `vars`, `id`, `state`, `stage`, `runner`, `host`, `attempt`, `priority`, `weight`, `result`, `cost_usd` and `runner_<field>` (a field of the worker holding the task, such as `runner_model`)
- for a worker: `name`, `host`, `engine`, `label`, `model`, `effort`, `account`, `concurrency`, `alive`, `stopped`, `released`, `done`, `cost_usd`
- for the overview: `run_id`, `name`, `title`, `host` and the counts `all`, `pending`, `running`, `paused`, `blocked`, `failed`, `done`, `skipped`, `cost_usd`

The item shows nothing for a task, worker or overview that lacks a value its template names.

A `link` item's value is an https URL: the filled `value` template (its text is then `text`), or in `command` output a URL or `{"url": "https://…", "text": "…"}`. No shell runs `command`. It gets `agent-fleet` on `PATH`, `AGENT_FLEET_RUN_ID` and `AGENT_FLEET_UI_ITEM`, and reads what else it needs (tasks, their states, the input and output places) from `agent-fleet run <run id> status --json`; `agent-fleet where <place>` gives a place's local path. A task's files are in `<output place>/<task id>/`. When it fails, the last values stay.

Check: `agent-fleet ui list` shows each item and tab; a broken or duplicate one is reported there and left out.

## Tabs

A tab arranges values on a page of its own, before the Settings tab. It is defined in the same places as items, with `where: tab`, and shares their ids.

| Field | Value |
|---|---|
| `id` | As for items |
| `where` | `tab` |
| `label` | As for items |
| `icon` | A [lucide](https://lucide.dev) icon name, optional |
| `blocks` | A list of mappings, each with `kind` and the keys of that kind |
| `command` | Required when a block takes its content from a command, and only then |
| `timeout`, `every` | As for items |

| `kind` | Other keys |
|---|---|
| `values` | `items`: ids of `where: overview` items |
| `table`, of tasks or workers | `rows`: `task` or `worker`; `columns`: built-in fields or ids of items with the same `where`. Task variables are not columns (make an item of one), and unknown names are dropped |
| `table`, from the command | `rows: command`, `id` |
| `markdown` | `id`; the command gives the text |
| `action` | `label`, `text` (up to 4000 characters): a button that sends `text` as a text request of the run, which the session driving the run handles. Shown only to the page owner while the run is not closed |

Built-in columns. `result` is filled only by a declared (YAML) engine, with the last line it printed, or by a Python engine whose `parse` sets it; with the built-in engines it is empty, so show what a task produced with an item whose `command` reads the task's output files.

- task: `id`, `state`, `stage`, `runner`, `host`, `attempt`, `priority`, `weight`, `step`, `started`, `finished`, `result`, `cost_usd`
- worker: `name`, `host`, `engine`, `label`, `model`, `effort`, `account`, `concurrency`, `alive`, `stopped`, `released`, `done`, `cost_usd`

The tab's `command` prints `{"tab": {<block id>: <value>}}`: a string for `markdown`, and `{"columns": [{"label", "format"}], "rows": [[cell, …]]}` for a table, where `label` and `format` are as for items and a link cell is an https URL or `{url, text}`.

The shape of a tab file:

```yaml
- id: <tab id>
  where: tab
  label: <text>
  blocks:
    - {kind: table, rows: task, columns: [id, state, <id of a task item>]}
```

A run shows at most 8 tabs and a tab 12 blocks; a block holds 500 rows and 64 KB. What is beyond is cut and marked on the page.
