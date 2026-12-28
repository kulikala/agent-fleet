// The vocabulary of the page: task states, worker states, request kinds and states, event kinds, tabs.
// Tables hold keys only; the text is read from the language packs when it is shown (the fields are getters,
// so `x.label` is always in the viewer's language)
import { has, t, tr } from './i18n'

// Add getters for the translated fields of a row: `<prefix><key>.<field>`
function words<T extends { key: string }, F extends string> (prefix: string, fields: F[], rows: T[]): (T & Record<F, string>)[] {
  return rows.map(row => {
    const o: any = { ...row }
    for (const f of fields) Object.defineProperty(o, f, { enumerable: true, get: () => t(prefix + row.key + '.' + f) })
    return o
  })
}

export const STATES = words('ui.state.', ['label', 'short', 'desc'], [
  { key: 'done', ic: 'CircleCheck', tone: 'done' },
  { key: 'running', ic: 'LoaderCircle', tone: 'run' },
  { key: 'paused', ic: 'CirclePause', tone: 'pause' },
  { key: 'failed', ic: 'OctagonX', tone: 'fail' },
  { key: 'pending', ic: 'Circle', tone: 'pend' },
  { key: 'blocked', ic: 'Hourglass', tone: 'block' },
  { key: 'skipped', ic: 'Ban', tone: 'skip' }
])
export const RUN_STATES = words('ui.worker_state.', ['label', 'desc'], [
  { key: 'alive', ic: 'CirclePlay', tone: 't-done' },
  { key: 'starting', ic: 'LoaderCircle', tone: 't-blocked' },
  { key: 'stopping', ic: 'LoaderCircle', tone: 't-blocked' },
  { key: 'releasing', ic: 'LoaderCircle', tone: 't-blocked' },
  { key: 'adding', ic: 'LoaderCircle', tone: 't-blocked' },
  { key: 'add_failed', ic: 'OctagonX', tone: 't-failed' },
  { key: 'standby', ic: 'Hourglass', tone: 't-pending' },
  { key: 'waiting', ic: 'Hourglass', tone: 't-blocked' },
  { key: 'stopped', ic: 'OctagonX', tone: 't-failed' },
  { key: 'idle', ic: 'Circle', tone: 't-pending' },
  { key: 'released', ic: 'CircleMinus', tone: 't-skipped' }
])
// The state of a worker, from `stopped` in the status (true: stopped, false: started, null: never asked to start)
// and whether its process is alive. A started worker that is not running is on standby when it ended by itself
// because there was no task to take (`standby`), and is starting otherwise
export function runKey (r: any): string {
  if (r.released) return 'released'
  if (!('stopped' in r)) return r.alive ? 'alive' : 'stopped'
  if (r.stopped === true) return 'stopped'
  if (r.stopped === false) return r.alive ? 'alive' : r.standby ? 'standby' : 'starting'
  return r.alive ? 'alive' : 'idle'
}

// Kinds of requests sent from the page (shown on the requests tab and in the panels)
export const OP_KIND_KEYS = [
  'fleet.start', 'fleet.stop', 'fleet.close', 'fleet.refresh',
  'worker.start', 'worker.stop', 'worker.release', 'worker.unrelease', 'worker.set', 'worker.add',
  'task.priority', 'task.pin', 'task.skip', 'task.unskip', 'task.retry', 'task.rerun',
  'usage.refresh', 'alert.resolve', 'run.set', 'request', 'comment'
]
export const opKind = (kind: string): string => (has(`ui.op_kind.${kind}`) ? t(`ui.op_kind.${kind}`) : kind)
export const OP_STATES = words('ui.op_state.', ['label', 'desc'], [
  { key: 'draft', ic: 'Pencil', tone: 't-paused' },
  { key: 'unsent', ic: 'Upload', tone: 't-paused' },
  { key: 'requested', ic: 'Send', tone: 't-pending' },
  { key: 'accepted', ic: 'Hourglass', tone: 't-blocked' },
  { key: 'asking', ic: 'MessageSquare', tone: 't-paused' },
  { key: 'applied', ic: 'CircleCheck', tone: 't-done' },
  { key: 'rejected', ic: 'Ban', tone: 't-skipped' },
  { key: 'failed', ic: 'OctagonX', tone: 't-failed' }
])
export const opState = (k: string) => OP_STATES.find(s => s.key === k) || { key: k, get label () { return k || t('ui.common.undecided') }, ic: '', tone: 't-pending', desc: '' }

// Kinds of events in the history. The status carries the kind (`what`) as one of these codes, or as free text
// (a step reported by an agent). `bad` marks the kinds that are shown as trouble
export const KINDS = words('ui.kind.', ['label', 'desc'], [
  { key: 'task.pin_changed' },
  { key: 'worker.renamed' },
  { key: 'worker.account_changed' },
  { key: 'task.started' },
  { key: 'task.done' },
  { key: 'task.paused', bad: true },
  { key: 'task.resumed' },
  { key: 'task.stopped', bad: true },
  { key: 'task.failed', bad: true },
  { key: 'task.reset' },
  { key: 'task.yielded' },
  { key: 'worker.started' },
  { key: 'worker.stopped' },
  { key: 'worker.reloaded' },
  { key: 'worker.adopted' }
])
const KIND_BY = Object.fromEntries(KINDS.map(k => [k.key, k]))
// One value per kind for filters and counts: the code, the message key, or the free text itself
export const kindKey = (what: any): string => (typeof what === 'string' ? what : what?.t || '')
export const isBad = (what: any): boolean => !!KIND_BY[kindKey(what)]?.bad
export const kindLabel = (what: any): string => KIND_BY[kindKey(what)]?.label ?? tr(what)
export const kindDesc = (what: any): string => KIND_BY[kindKey(what)]?.desc ?? ''

export const TABS = words('ui.tab.', ['label', 'short'], [
  { key: 'overview', id: 'overview', icon: 'LayoutDashboard' },
  { key: 'tasks', id: 'tasks', icon: 'ListChecks' },
  { key: 'control', id: 'control', icon: 'SlidersHorizontal' },
  { key: 'job', id: 'job', icon: 'FileText' },
  { key: 'events', id: 'events', icon: 'History' },
  { key: 'ops', id: 'ops', icon: 'MousePointerClick' },
  // The address of the page keeps the tab; the artifact service reserves the word "settings" there
  { key: 'settings', id: 'prefs', icon: 'Settings' }
])
// The definition of a task state. An unknown value is shown under its own name, in the colour of "not started"
export const st = (k: string) => STATES.find(s => s.key === k) || { key: k, get label () { return k || t('ui.common.undecided') }, ic: '', tone: 'pend', short: '', desc: '' }
