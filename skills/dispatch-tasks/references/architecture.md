# Architecture

## Parts

| Part | Does | Model calls |
|---|---|---|
| Driving session (starts and follows the run) | Writes job definitions, turns text requests into requests of other kinds, investigates failed tasks, starts the updater | yes |
| Updater (background sub-agent) | Uploads status files, reads page requests, writes replies and the database entries that point the page to those files | yes, a small model; it makes no judgments |
| Tool | Checks requests, computes state from the ledger, decides what the updater writes and when | no |
| Periodic step (`tend`, per machine, every `timer_seconds`, 2 minutes by default) | Confirms requests for its workers, starts workers, records milestones, sends notices, tidies its ledger files | only to send a notice |
| Supervisor (the process that runs one worker) | Claims tasks, runs the engine, watches usage, resumes, copies results | only through the engine and usage readings |
| Page (artifact and its database) | Shows status and takes requests | no |

## Ledger

One folder for all runs, synced to every machine by any sync tool. Every file is new: it is never rewritten. A machine deletes only files it made (old heartbeats, old host records, bundled events).

```text
<ledger>/
  format.json                                   {"format": 1}
  events/<YYYYMMDD>/<host>_<seq8>_<kind>.json   milestones (default place)
  runs/<run-id>/
    def/                versioned copies of the job definition
    owner/<host>.json   which machine holds that host name
    ev/<YYYYMMDD>/<host>_<seq8>_<kind>[_<task>].json   task events
    hosts/              engines and agent-fleet version of each machine, a new file when they change
    hb/                 heartbeats (the newest three per worker are kept)
    bundle/             a machine's events merged into one file
```

Events are ordered by a logical clock, then host and sequence number; wall clocks are not used for ordering. State is computed by replaying events, so every machine reaches the same result from the same files. A missing sequence number from a host means a file has not synced yet, and no new task is started until it arrives. A machine bundles its events when it has 300 or more unbundled or the oldest is a day old, and removes the originals two days later.

## Task states

| State | Meaning | Next |
|---|---|---|
| `pending` | Can be taken | `running` after a claim |
| `blocked` | Waiting for an earlier stage, an `after` task, or that task's result files to sync | `pending` or `paused` |
| `running` | A worker is on it | `done`, `paused`, `failed` |
| `paused` | Interrupted by a usage or time limit, a login, or a stopped supervisor. The same worker resumes the same session | `running` |
| `failed` | Not resumed automatically: any `limits.retries` are used up or did not apply | `task.retry` |
| `done` | Completion conditions met and results in place | `task.rerun` adds a copy |
| `skipped` | Skipped in the job or by request | `task.unskip` |

A running task whose worker is silent is also marked unresponsive. It is not taken over automatically, because a machine that is only late to sync would have its work done twice and its partial work lost; `task.retry` lets another worker start over.
## Claiming

1. A worker appends an offer for a task that has no start and no live offer (one younger than three settle times, at least 600 s).
2. After the settle time (default 180 s), it reads the ledger again.
3. It withdraws if the task started, the generation changed, events are missing, or another offer ranks first.
4. Otherwise it appends the start. If sync delay lets two machines start, all machines pick the same winner by the same rank, and the other one stops its attempt.

## Versions

Each machine records its agent-fleet version in `hosts/`, and each worker in its heartbeats. Versions up to 0.3.0 record none, so a missing version means 0.3.0 or earlier.

The page and command output report the workers, and the machines without workers, that are behind the newest version in the run. A running worker can stay behind the version installed on its machine: it restarts itself when its files are replaced, but after an update into another folder it has to be stopped and started. An older worker keeps running unless its version could run the run's tasks incorrectly. In that case a machine with a newer version sends `worker.stop` for it, tasks in progress run to the end, and `run <run-id> status --json` shows `stopped_by: version`. This concerns workers on 0.3.0 or earlier, in jobs whose shell commands or permission rules use values from `vars` that contain spaces or shell symbols. After the update, the worker's machine starts it again, unless the user stopped it or sent `fleet.stop` meanwhile.

## Retries and reruns

Each accepted `task.retry` raises the task's generation. The new generation starts in a new session and writes to a separate folder on the machine. A retry is void if the task got events that the requesting machine had not seen when it sent the request.
## Results

With `output.publish: on_done`, a task writes on the machine. When the completion conditions hold, the supervisor reads the ledger again to confirm the task is still its own, copies to `<output.dir>/<task>/`, runs `finish.command`, then records done with file names, sizes and hashes. A task with `after` starts only once those files arrived with those sizes.

## Processes

Supervisors are started with `systemd-run --user`, with memory (12 GB, `AGENT_FLEET_MEMORY_MAX`) and CPU limits, where available, else as detached processes.

## Timers

On macOS the LaunchAgent is `local.agent-fleet.tend`. Where there is neither systemd nor a user bus, the `tend --loop` that `timer install` starts ends when the machine restarts. The unit or plist records `PATH` as it was at install, `HOME` and `AGENT_FLEET_CONFIG`.
