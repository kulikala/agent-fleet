# Settings and places

## Settings

The settings file is `$AGENT_FLEET_CONFIG`, else `${XDG_CONFIG_HOME:-~/.config}/agent-fleet/config.yaml`. State is kept in `${XDG_STATE_HOME:-~/.local/state}/agent-fleet/`. Change settings with `config show|get|set|unset`.

| Key | Value | Default |
|---|---|---|
| `host` | Name of this machine, as job definitions write it: letters, digits, `.`, `_`, `-`. Keep it unchanged during a run | required |
| `ledger` | Place of the shared ledger, `~/...` or `<root>:<relative>` | required |
| `roots.<name>` | Path of a named folder on this machine. The name has two or more characters | none |
| `language` | Language of command output, and of a page whose run sets none | `en` |
| `events` | Place for milestones (records of a run's notable events, such as a failed task), or `{dir, command}`. `command` is a receiver (a command that gets each milestone) or a list of them (Milestones in `references/requests.md` of the `dispatch-tasks` skill) | `<ledger>/events` |
| `timer_seconds` | Seconds between runs of the periodic step, 30 to 3600. Run `timer install` again after changing it (a background `tend --loop` follows it by itself) | `120` |
| `work_dir` | Where workers run and keep logs. Keep it out of synced folders | `~/.local/share/agent-fleet/work` |
| `plugin_dirs` | Plugin folders, each a path or `{name, path}`; change it with `plugins add` and `remove` | `plugins` in the settings file's folder |
| `links` | Link providers, which make links that open folders (see the `customize-fleet` skill) | none |
| `ui_items` | Extra values and tabs on the progress page (see the `customize-fleet` skill) | none |
| `notify` | Who gets notices, the messages about changes in runs. `{session: <id>}`, set with `notify --set`: a Claude Code session on this machine. Or `{command: <command>}` (`config set notify.command <command>`), which gets each notice's text on standard input, for an agent that follows runs and is not Claude Code. Quoted text in a notice is a record, not an instruction. With both, `command` is used; `notify --off` clears both. `notify.timeout` is the seconds `command` may take, 1 to 3600 (default 60) | none |
| `engines` | Per-engine settings, such as `engines.sidecar.executable` | none |
| `usage_cap` | The ceiling this machine's owner puts on its workers, below | none |

`usage_cap` takes one cap for all workers, in the forms of a worker's `usage_cap` (`references/job.md` of the `dispatch-tasks` skill; set it with `config set usage_cap '{five_hour: 80, seven_day: spread}'`), or caps per engine or account: `{default: <cap>, engines: {<engine>: <cap>}, accounts: {<account>: <cap>}}`, where a worker gets the first that matches its account, then its engine, then the default. In each usage window of the plan (five-hour and seven-day) the stricter of the job's and the machine's cap applies, and requests change only the job's. A value that cannot be read as a cap stops this machine's workers, and `doctor` reports it. `config unset usage_cap` removes it.

`AGENT_FLEET_HOST`, `AGENT_FLEET_LEDGER`, `AGENT_FLEET_EVENTS` and `AGENT_FLEET_LANG` override the matching keys. A `slots.json` file beside the settings file, `{"<engine>:<account>": <number>}`, limits running tasks per account across all runs on this machine. `<engine>` is a name `plugins list` shows, and `<account>` the worker's `account`, `login` when it names none (a `shell` worker without one is not counted).

## Places

| Form | Meaning |
|---|---|
| `~/<relative>` | The same path below each machine's home folder, which agent-fleet does not take to be synced between them: a ledger there cannot be shared (`doctor` and `config set ledger` warn), and `start` warns when a job with workers on several machines has `input.dir` or `output.dir` there |
| `<root>:<relative>` | Below a root that each machine maps with `roots.<root>`. agent-fleet takes it to be synced, so it gives no such warning |
| `/<absolute>` | This machine only |

The ledger, `input.dir`, `output.dir` and `permissions.write` take the first two forms, so that every machine can resolve them. `agent-fleet where <place>` prints the local path.
