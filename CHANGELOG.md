# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows [Semantic Versioning](https://semver.org/).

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
