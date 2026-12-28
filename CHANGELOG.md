# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows [Semantic Versioning](https://semver.org/).

## 0.5.1 - 2026-12-28

### Fixed

- Corrected a source comment. Nothing changes in use.

## 0.5.0 - 2026-12-28

### Added

- The page shows when a request is waiting for your answer or permission.

### Changed

- Changes you make on the page take effect sooner.
- Clearer Japanese labels for changes and requests that have not been sent.

For an existing page, ask your agent to republish it.

## 0.4.0 - 2026-12-28

### Added

- The page shows each worker's agent-fleet version and warns you when a worker, or a machine without workers, is on an older version than the others.
- The page and messages can call the tool by a name of your own. See [Languages](skills/customize-fleet/references/languages.md#packs-of-a-plugin-folder).

### Changed

- Workers on 0.3.0 or earlier are stopped in jobs whose shell commands or permission rules use task values, such as file names, that contain spaces or shell symbols. These workers start again once you update agent-fleet on their machines.

## 0.3.0 - 2026-12-26

### Added

- Warnings about likely mistakes in a job or in a machine's settings, such as a misspelled field, before workers start.

### Changed

- A `{...}` value in a shell command is always a single word, and some values inside code for `sh -c`, `ssh` and similar programs stop the job. Check your jobs against [Values in templates](skills/dispatch-tasks/references/job.md#values-in-templates).
- Jobs that make one task per file skip hidden files such as `.DS_Store`.

### Fixed

- Empty values, `true`, `false` and dates reach a task as you wrote them.
- A task whose results cannot be saved to the output folder is retried or fails, instead of stopping the worker.

### Security

- A crafted file name in the input folder could run commands on a worker's machine, in jobs that use file names in shell commands. Update every machine that has workers.

## 0.2.1 - 2026-12-25

### Changed

- When a task fails, its history shows the engine's error message, so you can find the cause from any machine. Everyone with access to the page or the ledger can read the message.

### Fixed

- sidecar-agent tasks continue by themselves after a usage cap or time limit. Retry the tasks that already failed with exit code 2.
- On WSL, `doctor` no longer reports small files on a Windows drive as online-only.

## 0.2.0 - 2026-12-25

### Added

- **Refresh status** in the Fleet menu (⋯) brings the status and usage of every machine up to date. Update every machine that has workers to use it.
- **Send changes together** on the Settings tab lets you prepare several changes to workers and tasks and send them in one step.

### Fixed

- The Fleet starts, and your changes on the page apply, without the agent asking you to confirm them in the conversation.

## 0.1.1 - 2026-12-25

### Changed

- Tasks show files by name instead of by full path, and the task details let you copy the path.

### Fixed

- Long task names no longer overlap other text in task and history details.

## 0.1.0 - 2026-12-24

First release. See the [README](README.md).
