# The progress page

The page is one HTML file that shows a run of [`agent-fleet`](../README.md#how-it-works) and sends requests about it. It is published as a Claude artifact: a web page hosted by Claude. The artifact of this page has a database, file assets and comments ([publishing steps](../skills/dispatch-tasks/references/page.md#publishing-the-page)).

- **Run**: one job being worked on. **Task**: one item of it. **Worker**: takes tasks and runs them on one machine; the workers together are Fleet.
- **Request**: an action sent from the page, such as skipping a task.
- **Session**: the Claude Code session that drives the run and handles requests.
- **Owner**: the person who published the artifact. **Viewer**: anyone who has the page open, the owner included.

The build writes `skills/dispatch-tasks/scripts/agent_fleet/page.html` (path from the repository root). It is committed, so using `agent-fleet` needs neither Node.js nor `page/`; commit the rebuilt file together with a change to the sources.

## Build

Requires Node.js 24 or later.

```bash
cd page
npm ci
npm run build   # Vite, then scripts/assemble.ts, then scripts/check-lang.ts
npm run check   # types (vue-tsc, tsc) and scripts/check-lang.ts; emits nothing
```

Build again after changing the page's sources or the English labels (see Labels). Only the English labels are built into the page; the labels of other languages reach it with the status, so changing them needs no build.

`vue`, `@lucide/vue`, `marked` and `dompurify` are not bundled: the page imports them from jsDelivr at the exact versions in `package.json`, and the build fails on any other import.

`scripts/check-lang.ts` also checks the form of the sources: each component has one `<script setup lang="ts">` block, and the only JavaScript file is `mock/runtime-shim.js`.

## What it reads and sends

The page reads the run's status from its own HTML and, when published, from the database and assets. It writes requests to the database document `requests/<viewer id>` and reads replies from the document `status/<viewer id>`; the owner's page also sends a comment that wakes the session. Data shapes: [contract.md](contract.md).

## Labels

Labels are flat `ui.*` keys in `skills/dispatch-tasks/scripts/agent_fleet/lang/<code>/ui.json`; the code holds no display text. Add each key to both `en/ui.json` and `ja/ui.json`:

```json
"ui.events_tab.count": "{count} events",
"ui.events_tab.count.one": "{count} event",
```

```ts
import { t } from './lib/i18n'   // path from src/
t('ui.events_tab.count', { count: evRows.length })
```

A `count` of 1 selects the `.one` key; placeholders must match between the two files. Then run `npm run build`. `npm run check -- --strict` also fails on unused keys.

## Mock checks

`mock/` runs the built page in headless Chrome against the real `agent-fleet` command, with a stand-in for the artifact runtime. Tasks run as shell commands or through stand-ins for the engines (the programs a worker calls), in temporary folders: no model is called and your own settings are untouched.

The checks need [uv](https://docs.astral.sh/uv/), Chrome and network access, since the page loads its libraries from jsDelivr. Chrome is found at the path in `CHROME`, at its standard place on macOS, or as `google-chrome` on `PATH`. Build first.

```bash
npm run mock                          # all scenes
npm run mock -- --list                # groups and scene names
npm run mock -- --group language      # one group
npm run mock -- --only "task.skip"    # names containing this text
npm run mock -- --shots               # capture intermediate screens too
bash mock/run.sh serve --port 8765    # only the server: open the URL it prints to try the page on the test run
```

Results and screenshots of failures go to `agent-fleet-mock-check/` in the system temporary folder, or to `AGENT_FLEET_MOCK_DIR`.

| File in `mock/` | Role |
|---|---|
| `scenes.ts` | Scenes: what a viewer does and what the page must show |
| `server.ts` | Sets up the test folders and plays the session's part |
| `runtime.ts`, `runtime-shim.js` | Stand-in for `window.claude`, the database, assets and comments, with fault injection |
| `notice.ts` | Receives the messages `agent-fleet` sends to the session |
| `check.ts`, `run.sh` | Run the groups in parallel |

### Add a scene

A scene in `mock/scenes.ts` is `scene(group, name, preconditions, body)`. `flow`, `menu`, `taskRow`, `confirmPanel`, `taskProbe` and `U` are functions defined in the same file, above the scenes:

```ts
// r collects the result of the scene: a text pushed to r.problems makes the scene fail
scene('requests', 'task.skip: skip a task', {}, async r => flow(r, {
  tab: 'tasks',
  // Open the menu of the row of task ok-03, choose "Skip" and confirm in the side panel
  act: async () => { await menu(taskRow('ok-03'), U('ui.fleet.menu.skip')); await confirmPanel() },
  // What to watch in that row, as one string: "<state chip>|<mark of a pending request>|<priority>"
  probe: taskProbe('ok-03'),
  // Texts the string must contain, one after another: first the provisional chip, then the skipped chip
  expect: [U('ui.fleet.task_now.skip'), U('ui.state.skipped.label') + '|'],
  // The string to end on: the skipped chip and no mark of a pending request
  final: v => v.startsWith(U('ui.state.skipped.label') + '||')
}))
```

- `flow` opens `tab`, runs `act`, then records every value of the string `probe` returns. Each entry of `expect` must be contained in a later value than the entry before it; values in between are allowed. The last value must satisfy `final`, and the page must then settle with nothing pending.
- A probe is a function from what the page shows (`Ui` in `scenes.ts`: the fields read from each task row and worker row) to a string. `taskProbe(id)` and `runnerProbe(name)` join fields with `|`; write your own when a scene watches something else. A body can also skip `flow` and push to `r.problems` itself.
- The test run is the job `JOB` in `mock/server.ts`: tasks `ok-01` to `ok-05`, which succeed after a few seconds, and `ng-01`, which fails; workers `w-alpha` and `w-beta`.
- `preconditions` is an object whose keys are functions of `PREPARE` in `scenes.ts`, each called with the value before the body runs, such as `{ skipped: ['ok-03'] }`. They set up the run, so that a scene also passes when run alone.
- `U('<key>')` returns the English label, so rewording a label breaks no scene.
- For values a real run cannot produce, call `overlay({...})` in the body: it puts the given values over the status the page receives, and a key set to `undefined` gets its real value back. The keys it accepts are the type `Extra` in `mock/server.ts`.

## Layout

| Path in `page/` | Content |
|---|---|
| `src/main.ts`, `src/App.vue` | Start-up, top bar and tabs |
| `src/fleet.ts` | State and actions shared by all views |
| `src/tabs/`, `src/panels/`, `src/components/` | Tabs, side panels, shared components |
| `src/lib/` | Reading the status, sending requests, languages, formats and other helpers |
| `page.template.html` | HTML file the build fills |
| `scripts/` | Build and check scripts |
| `dist/` | Vite output, not committed |
