# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows [Semantic Versioning](https://semver.org/).

## 0.2.1 - 2026-12-25

### Changed

- The task history on the page and in the ledger shows the engine's error message when a task fails, so the cause can be read from any machine. Common forms of keys and tokens are removed from it, but a secret in another form stays readable to everyone with access.

### Fixed

- A sidecar-agent task stopped at a usage cap or time limit continues by itself instead of failing with exit code 2, and the stopped run is counted in sidecar-agent's usage records. Retry the tasks that have already failed with that code. If a stopped task's session was lost, such as after the machine restarted, the task starts over.
- On WSL, `doctor` no longer reports small files on a Windows drive as online-only.

## 0.2.0 - 2026-12-25

### Added

- **Refresh status** in the Fleet menu (⋯) checks every machine and reads the usage of all workers again. Update every machine that has workers: the request is not completed until all of them answer, and earlier versions cannot.
- **Send changes together** on the Settings tab keeps changes to workers and tasks as drafts until you send them all at once.

### Fixed

- Starting the Fleet or changing something on the page could leave the page unchanged while the agent asked you in the conversation to confirm it. The agent is now told to apply what you do on the page without asking again.

## 0.1.1 - 2026-12-25

### Changed

- The task list shows a file in a task's fields by its file name instead of its full path. Task and history details also show the file's folder and let you copy the file's path.
- A task without a name shows its ID, followed by the first text field that is not a file path, if any. It no longer shows a file path as its name.

### Fixed

- Long task names no longer overlap other text in task and history details.

## 0.1.0 - 2026-12-24

First release. See the [README](README.md).
