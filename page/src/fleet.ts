// The page's state and actions: the body of the original single-file setup. Each component takes only what it needs from useFleet().
// Requests are added one at a time to the artifact DB (or turned into text to paste where the DB is unavailable); the status data is never rewritten
import { computed, nextTick, reactive, ref, shallowRef, watch } from 'vue'
import type { DataSet } from './lib/data'
import { kindKey, kindLabel, opKind, runKey, st, STATES, TABS } from './lib/words'
import { WINFO, wname } from './lib/winfo'
import { engineIcon } from './lib/icons'
import { availability, engineSpec, engineFields, engineLabel as engineLabelOf, engineName, fieldRows, isolationNote, measuresCost, readsUsage } from './lib/engines'
import { uiDefs, type UiItem, uiText, uiValue } from './lib/uiitems'
import { extraTabs } from './lib/tabs'
import { capCompose, capName, usageInfo, windows } from './lib/caps'
import { fmt, varText } from './lib/format'
import { has, lang, msg, numberFormat, t, tr, type Msg, languages, setRunDefault } from './lib/i18n'
import { amend, batch, cancel, cfg, conn, discard, hold, local, newId, pasteText, replies, requests, resend, sendDrafts, sent, settle, stamp, write } from './lib/send'
import type { RunFeed } from './lib/live'
import { loadPlace, savePlace, type Panel } from './lib/place'
import { describeJob } from './lib/job'
import { buildTrend } from './lib/trend'
import { widestBy } from './lib/widest'
import { fieldFile, isPlace, ROOT_NAMES, type Root } from './lib/files'

// Decide which tab and run to open from the URL hash #<tab>@<run ID> (a copy without a run ID uses #<tab>-set<number>); runners is the old name of the Fleet tab.
// The run is identified by its ID, so the same run opens even if the page is rebuilt and the order of runs changes. Without a hash, open where the viewer last was
export function parseHash (sets: DataSet[]) {
  const m = /^#(overview|runners|tasks|control|job|events|ops|x-[A-Za-z0-9._-]+?)(?:-set(\d+)|@([A-Za-z0-9_-]+))?$/.exec(location.hash)
  if (!m) {
    const last = loadPlace()
    const at = last ? sets.findIndex(x => x.runId === last.run) : -1
    return { tab: TABS.some(t => t.id === last?.tab) || last?.tab.startsWith('x-') ? last!.tab : 'overview', set: Math.max(0, at), run: at < 0 ? last?.run || '' : '' }
  }
  const byRun = m[3] ? sets.findIndex(x => x.runId === m[3]) : -1
  return { tab: m[1] === 'runners' ? 'control' : m[1], set: byRun >= 0 ? byRun : m[2] && +m[2] < sets.length ? +m[2] : 0, run: byRun < 0 ? m[3] || '' : '' }
}

// Fleet state: a closed run is closed; done when every task has finished; not started when there is no usable worker or none has been asked to start;
// otherwise decided from the worker states (running if any is started or waiting to start)
export const FLEET = { idle: { get label () { return t('ui.fleet.state.idle') }, ic: 'Circle', tone: 't-pending' }, running: { get label () { return t('ui.fleet.state.running') }, ic: 'CirclePlay', tone: 't-running' }, stopped: { get label () { return t('ui.fleet.state.stopped') }, ic: 'OctagonX', tone: 't-failed' }, starting: { get label () { return t('ui.fleet.state.starting') }, ic: 'LoaderCircle', tone: 't-blocked' }, stopping: { get label () { return t('ui.fleet.state.stopping') }, ic: 'LoaderCircle', tone: 't-blocked' }, partial: { get label () { return t('ui.fleet.state.partial') }, ic: 'CirclePlay', tone: 't-blocked' }, holding: { get label () { return t('ui.fleet.state.holding') }, ic: 'CirclePlay', tone: 't-running' }, done: { get label () { return t('ui.fleet.state.done') }, ic: 'CircleCheck', tone: 't-done' }, closed: { get label () { return t('ui.fleet.state.closed') }, ic: 'CircleMinus', tone: 't-skipped' } }
// Fall back to the default look (not started) for a value missing from the table, so nothing breaks
export const fleetMetaOf = (k: string) => FLEET[k] || FLEET.idle
export function fleetStateOf (data: any): keyof typeof FLEET {
  if (data?.closed || data?.fleet === 'closed') return 'closed'
  const tk = data?.tasks || []
  if (tk.length && tk.every(x => ['done', 'skipped'].includes(x.state)) && tk.some(x => x.state === 'done')) return 'done'
  // Provisional rows of add requests (_pending) are not yet part of the Fleet, so they are not counted
  const keys = (data?.runners || []).filter(r => !r.released && !r._pending).map(runKey)
  if (!keys.length || keys.every(k => k === 'idle')) return 'idle'
  return keys.some(k => ['alive', 'starting', 'standby'].includes(k)) ? 'running' : 'stopped'
}

// Explanations for when the session cannot be reached, and for people other than the owner
export const LATE_NOTE = () => t('ui.fleet.note.late')
export const GUEST_NOTE = () => t('ui.fleet.note.guest')

function createFleet (sets: DataSet[]) {
  const h0 = parseHash(sets)
  const cur = ref(h0.set)
  // The run named by the URL but absent from the embedded status. It is shown once it arrives in the DB list
  let wanted = h0.run
  const tab = ref(h0.tab)
  // The status to show: the status data overlaid with provisional rows for add requests just sent (add worker, run a task again)
  const dBase = computed(() => sets[cur.value]?.d)
  const d = computed(() => withProvisional(dBase.value))
  // The built-in tabs, with the tabs the status adds before Settings
  const tabs = computed<{ id: string, label: string, short: string }[]>(() => [...TABS.slice(0, -1), ...extraTabs(dBase.value), ...TABS.slice(-1)])
  // The tab on screen. A chosen tab that the status does not have (not yet, or any more) shows the overview
  const shownTab = computed(() => (tabs.value.some(b => b.id === tab.value) ? tab.value : 'overview'))
  const fState = ref([])
  const fStage = ref([])
  const fHost = ref([])
  const fRunner = ref([])
  const q = ref('')
  const eRunner = ref([])
  const eWhat = ref([])
  // Order of the history: desc = newest first, asc = oldest first
  const eOrder = ref('desc')
  // The values inside (event objects, confirmation contents) are compared by identity, so they are not deeply watched
  const stack = shallowRef([])
  const top = computed(() => stack.value[stack.value.length - 1])
  const fleetState = computed(() => fleetStateOf(d.value))
  // The Fleet state to show: the status state overlaid with open start/stop requests and per-worker states (partly running, holding)
  const fleetPhase = computed(() => {
    const base = fleetState.value
    const rs = activeRunners.value.filter(r => !r._pending)
    if (['done', 'closed'].includes(base) || !rs.length) return base
    const ph = rs.map(runPhase)
    const up = ph.filter(p => ['alive', 'waiting', 'standby'].includes(p)).length
    if (ph.includes('stopping') && liveOps.value.some(o => o.kind === 'fleet.stop')) return 'stopping'
    if (!up && ph.includes('starting')) return 'starting'
    if (up && up < rs.length) return 'partial'
    if (up && ph.includes('waiting')) return 'holding'
    return base
  })
  const fleetMeta = computed(() => fleetMetaOf(fleetPhase.value))
  const startReason = computed(() => fleetState.value === 'done' ? t('ui.fleet.start_reason.all_done') : !(d.value?.runners || []).some(r => !r.released) ? t('ui.fleet.start_reason.no_workers') : '')

  const syncHash = () => {
    // When run IDs collide between copies (copies of the same run from different times), use the number
    const id = sets[cur.value]?.runId
    const unique = id && sets.filter(x => x.runId === id).length === 1
    history.replaceState(null, '', '#' + tab.value + (sets.length > 1 ? (unique ? '@' + id : cur.value ? '-set' + cur.value : '') : ''))
  }
  function go (id) { tab.value = id; syncHash() }
  // Move to the neighbouring tab with the left/right arrow keys and move focus too
  function switchTab (dir) {
    const list = tabs.value
    const i = list.findIndex(b => b.id === shownTab.value)
    const n = list[(i + dir + list.length) % list.length].id
    go(n)
    nextTick(() => document.getElementById('tab-' + n)?.focus())
  }
  function pick (i) {
    cur.value = i
    wanted = ''
    cancelTaskReq()
    fState.value = []; fStage.value = []; fHost.value = []; fRunner.value = []; eRunner.value = []; eWhat.value = []; q.value = ''
    stack.value = []
    syncHash()
  }
  const openFresh = v => { stack.value = [v] }
  // Show the task list filtered by state on the Tasks tab (clearing other filters)
  // Go to the task list filtered by worker (a state can be given too)
  function showRunnerTasks (name, k) { fRunner.value = [name]; fState.value = k ? [k] : []; fStage.value = []; fHost.value = []; q.value = ''; stack.value = []; go('tasks') }
  // Counts per state (in state order; zero counts are omitted)
  const stateCounts = name => STATES.map(st => ({ ...st, n: runnerTasks(name, st.key).length })).filter(c => c.n)
  // From a worker panel, go to that worker's row in the list table of the Fleet tab
  // After moving to the target, pulse an accent-coloured ring around the element twice and move keyboard focus there
  function focusRing (el) {
    // A table row is aligned inside its frame; a section is aligned to the top so that its heading shows
    if (!el) return
    if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1')
    el.scrollIntoView({ block: el.tagName === 'TR' ? 'center' : 'start' })
    el.focus({ preventScroll: true })
    el.classList.remove('ring-go'); void el.offsetWidth; el.classList.add('ring-go')
    clearTimeout(el._ringT); el._ringT = setTimeout(() => el.classList.remove('ring-go'), 1500)
  }
  function toRunnerRow (name) {
    stack.value = []; go('control')
    nextTick(() => focusRing(document.getElementById('row-' + name)))
  }
  // The "needs attention" count in the top bar: go to the list of items needing attention on the Overview tab
  function goAlerts () {
    stack.value = []; go('overview')
    nextTick(() => focusRing(document.getElementById('alerts-sec')?.parentElement))
  }
  // Animate the icon more strongly, once, when the count goes up
  const alertBump = ref(false)
  function showState (k) { fState.value = [k]; fStage.value = []; fHost.value = []; fRunner.value = []; q.value = ''; stack.value = []; go('tasks') }
  // Panels for the input and output folders and files. Runs whose job definition hides them offer no way to open them
  const canOpen = computed(() => d.value?.job?.files === true && !d.value?.simulated)
  const openFolder = (root: Root, dir = '') => push({ kind: 'files', key: { root, dir } })
  const openFile = (root: Root, path: string) => push({ kind: 'file', key: { root, path } })
  const push = v => { stack.value = [...stack.value, v] }
  const back = () => { stack.value = stack.value.slice(0, -1) }
  const onKey = e => {
    if (e.key === 'Escape' && stack.value.length && !e.defaultPrevented) back()
    // In event and request panels, up/down arrows move to the previous/next item (except inside inputs and lists)
    if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && ['event', 'op', 'alert'].includes(top.value?.kind) && !e.target.closest?.('input, textarea, select, [role=listbox], [role=menu]')) { e.preventDefault(); stepItem(e.key === 'ArrowUp' ? -1 : 1) }
  }
  // Keep table header rows stuck to the top of the vertically scrolling .pbody. The table frame scrolls horizontally, so CSS sticky cannot reach; shift the cells instead
  function stickyHeads (e) {
    const pb = e?.target?.classList?.contains('pbody') ? e.target : document.querySelector('.pbody')
    if (!pb) return
    const top = pb.getBoundingClientRect().top
    for (const f of pb.querySelectorAll('.tframe')) {
      const th = f.querySelector('thead'); if (!th) continue
      const r = f.getBoundingClientRect()
      const dy = Math.max(0, Math.min(top - r.top, r.height - th.offsetHeight))
      for (const c of th.querySelectorAll('th')) c.style.transform = dy ? `translateY(${dy}px)` : ''
    }
  }
  // The texts of a confirmation are read when shown, so they follow the viewer's language; `text` uses only values captured when it was opened
  const confirm = (text: () => { title: string, button: string, items: any[] }, rest: Record<string, any>) => {
    const conf = { get title () { return text().title }, get button () { return text().button }, get items () { return text().items }, ...rest } as any
    push({ kind: 'confirm', key: conf.title, conf })
  }
  const doConfirm = () => { const c = top.value.conf; back(); c.run() }

  const byId = computed(() => Object.fromEntries((d.value?.tasks || []).map(x => [x.id, x])))
  const runnerBy = computed(() => Object.fromEntries((d.value?.runners || []).map(r => [r.name, r])))
  // Task tallies. Walk the tasks once and build counts and lists per state, stage, machine and worker (each section reads from here)
  const tally = computed(() => {
    const group = () => ({ n: 0, state: {} as Record<string, any[]>, cost: 0, costed: 0, left: 0 })
    const of = (m, k) => { let g = m.get(k); if (!g) m.set(k, g = group()); return g }
    const out = { all: group(), stage: new Map(), host: new Map(), runner: new Map(), hostAny: new Map(), after: new Map<string, string[]>(), started: false, doneCost: { n: 0, sum: 0 }, pinIssue: [] }
    for (const x of d.value?.tasks || []) {
      const pin = pinHost(x)
      for (const g of [out.all, of(out.stage, x.stage), of(out.host, x.host), of(out.runner, x.runner)]) {
        g.n++
        ;(g.state[x.state] ||= []).push(x)
        if (x.cost_usd) { g.cost += x.cost_usd; g.costed++ }
      }
      for (const h of new Set([x.host, pin])) if (h) of(out.hostAny, h).n++
      if (x.state === 'pending' && pin) of(out.hostAny, pin).left++
      for (const a of x.after || []) { const l = out.after.get(a); if (l) l.push(x.id); else out.after.set(a, [x.id]) }
      if (x.started) out.started = true
      if (x.state === 'done' && x.cost_usd) { out.doneCost.n++; out.doneCost.sum += x.cost_usd }
      if (x.pin_issue) out.pinIssue.push(x)
    }
    return out
  })
  const inState = k => tally.value.all.state[k] || []
  const totals = computed(() => {
    const all = tally.value.all
    const tt: Record<string, number> = { all: all.n }
    for (const s of STATES) tt[s.key] = inState(s.key).length
    tt.cost_usd = d.value?.totals?.cost_usd ?? all.cost
    return tt
  })
  const denom = computed(() => totals.value.all - (totals.value.skipped || 0))
  const pct = computed(() => denom.value ? Math.floor(totals.value.done / denom.value * 100) : 0)
  const barStates = STATES.filter(s => s.key !== 'skipped')
  const mixTitle = g => STATES.filter(s => g[s.key]).map(s => t('ui.fleet.mix_item', { label: s.label, n: g[s.key] })).join(t('ui.common.list_sep'))

  const stageNames = computed<string[]>(() => {
    const s = d.value?.job?.stages
    if (Array.isArray(s) && s.length) return s
    return [...new Set((d.value?.tasks || []).map(x => x.stage).filter(Boolean))]
  })
  const stageLabel = s => d.value?.job?.stage_labels?.[s] || s || ''
  const stageRows = computed(() => stageNames.value.map(name => {
    const g: Record<string, any> = { name, all: 0 }
    const got = tally.value.stage.get(name)
    g.all = got?.n || 0
    for (const s of STATES) g[s.key] = got?.state[s.key]?.length || 0
    g.denom = g.all - g.skipped
    return g
  }))

  const activeRunners = computed(() => (d.value?.runners || []).filter(r => !r.released))
  // Table on the Fleet tab: ordered by machine, retired workers last within a machine
  const controlRunners = computed(() => hostNames.value.flatMap(h => (d.value?.runners || []).filter(r => r.host === h).sort((a, b) => (a.released ? 1 : 0) - (b.released ? 1 : 0))))
  const hostNames = computed<string[]>(() => {
    const s = new Set<string>((d.value?.runners || []).map(r => r.host))
    for (const x of d.value?.tasks || []) { if (x.pin_host) s.add(x.pin_host); if (x.host) s.add(x.host) }
    return [...s].filter(Boolean)
  })
  const hosts = computed(() => hostNames.value.map(name => {
    const rs = (d.value.runners || []).filter(r => r.host === name)
    rs.sort((a, b) => (a.released ? 1 : 0) - (b.released ? 1 : 0))
    const got = tally.value.host.get(name)
    const act = rs.filter(r => !r.released)
    return {
      name,
      runners: rs,
      active: act.length,
      alive: act.filter(r => r.alive).length,
      running: got?.state.running?.length || 0,
      done: got?.state.done?.length || 0,
      pinnedLeft: tally.value.hostAny.get(name)?.left || 0
    }
  }).filter(h => h.runners.length))

  const engIcon = r => engineIcon(engineSpec(d.value, r?.engine)?.icon)
  function nameErr (r, name) {
    const others = (d.value?.runners || []).filter(o => o.name !== r.name)
    return others.some(o => o.name === name || (o.label || '') === name) ? t('ui.fleet.error.name_taken') : ''
  }
  // Engines come from the status: names, extra fields and where each engine is available
  // Optional items registered on the machine that builds the status
  const uiItems = computed(() => ({ overview: uiDefs(d.value, 'overview'), task: uiDefs(d.value, 'task'), worker: uiDefs(d.value, 'worker') }))
  const uiVal = (item: UiItem, key = '') => uiValue(d.value, item, key)
  const engineLabel = r => engineLabelOf(d.value, r)
  const runnerFields = r => fieldRows(d.value, r)
  const engineOptions = computed(() => (d.value?.engines || []).map(e => ({ value: e.name, label: engineName(d.value, e.name), ic: engineIcon(e.icon), note: availability(d.value, e.name, nrHost.value).available === false ? t('ui.fleet.engine.unavailable_short') : '' })))
  // Whether the worker's engine reports a cost (`measures_cost` of the engine in the status)
  const unmeasured = n => !!runnerBy.value[n] && !measuresCost(d.value, runnerBy.value[n].engine)
  // Money format. numberFormat keeps one formatter per language, since building one per value is slow
  const money = (n: number) => numberFormat({ minimumFractionDigits: 2, maximumFractionDigits: n })
  const usd = v => (v == null ? '' : t('ui.fleet.usd', { value: money(Number(v) > 0 && Number(v) < 0.1 ? 4 : 2).format(Number(v)) }))
  const cost = r => (!measuresCost(d.value, r.engine) ? t('ui.fleet.cost.not_measured') : usd(r.cost_usd))


  const genTime = computed(() => new Date(dBase.value?.generated || Date.now()).getTime())
  function ago (s) {
    const m = Math.round((genTime.value - new Date(s).getTime()) / 60000)
    if (isNaN(m)) return ''
    if (m < 1) return t('ui.fleet.ago.just_now')
    if (m < 60) return t('ui.fleet.ago.minutes', { count: m })
    if (m < 60 * 48) return t('ui.fleet.ago.hours', { count: Math.floor(m / 60) })
    return t('ui.fleet.ago.days', { count: Math.floor(m / 1440) })
  }
  const stateOf = id => byId.value[id]?.state

  // Task variable columns: names come from job.columns (strings or {key, label}) and job.column_labels; otherwise the key itself
  const colLabel = k => d.value?.job?.column_labels?.[k] || k
  const toCol = c => (typeof c === 'object' && c ? { key: c.key, label: c.label || colLabel(c.key) } : { key: c, label: colLabel(c) })
  const allCols = computed(() => {
    const s = new Set((d.value?.job?.columns || []).map(c => (typeof c === 'object' ? c.key : c)))
    for (const x of d.value?.tasks || []) for (const k of Object.keys(x.vars || {})) s.add(k)
    return [...s].map(toCol)
  })
  const cols = computed(() => {
    const c = d.value?.job?.columns
    if (Array.isArray(c) && c.length) return c.map(toCol)
    return allCols.value.slice(0, 3)
  })
  // The name of a task: `name`, else the first column with a text. A value that points to a file is not a name; the file is shown as a file row
  const taskName = id => {
    const v = byId.value[id]?.vars || {}
    if (v.name != null && !isPlace(v.name)) return v.name
    const k = cols.value.find(c => typeof v[c.key] === 'string' && !fieldFile(d.value, c.key, v[c.key]))?.key
    return k ? v[k] : ''
  }
  // The files a task's columns point to
  const cellFiles = (x, c) => [x?.vars?.[c.key]].flat().flatMap(v => fieldFile(d.value, c.key, v) || [])
  const taskFiles = id => cols.value.flatMap(c => cellFiles(byId.value[id], c))
  // The value of a column on one line: a file by its name without the folder
  const cellText = (x, c) => varText([x?.vars?.[c.key]].flat().map(v => (fieldFile(d.value, c.key, v) ? v.replace(/\/+$/, '').split('/').at(-1) : v ?? '')))
  const idName = id => [id, taskName(id)].filter(Boolean).join(' ')

  // Search text. Remembered per task so it is not rebuilt on every keystroke
  const words = new WeakMap<any, string>()
  const wordsOf = x => { let w = words.get(x); if (w == null) words.set(x, w = [x.id, ...Object.values(x.vars || {}).map(varText)].join(' ').toLowerCase()); return w }
  const rows = computed(() => {
    const qq = q.value.trim().toLowerCase()
    return (d.value?.tasks || []).filter(x => {
      if (fState.value.length && !fState.value.includes(x.state)) return false
      if (fStage.value.length && !fStage.value.includes(x.stage)) return false
      if (fHost.value.length && !fHost.value.some(h => x.host === h || pinHost(x) === h)) return false
      if (fRunner.value.length && !fRunner.value.includes(x.runner)) return false
      if (qq && !wordsOf(x).includes(qq)) return false
      return true
    })
  })
  // Filter items and counts (counts are over all data)
  const stateOptions = computed(() => STATES.map(s => ({ value: s.key, label: s.label, count: totals.value[s.key] || 0 })))
  const stageOptions = computed(() => stageNames.value.map((s, i) => ({ value: s, label: t('ui.fleet.stage_numbered', { n: i + 1, label: stageLabel(s) }), short: stageLabel(s), count: tally.value.stage.get(s)?.n || 0 })))
  const hostOptions = computed(() => hostNames.value.map(h => ({ value: h, label: h, count: tally.value.hostAny.get(h)?.n || 0 })))
  const runnerOptions = computed(() => (d.value?.runners || []).map(r => ({ value: r.name, label: wname(r.name), tag: r.name, count: runnerTasks(r.name).length })))
  // Assignment: either pin_runner (worker) or pin_host (machine). With neither, any worker with a free slot takes the task
  const pinOptions = computed(() => [
    { value: '', get label () { return t('ui.fleet.pin.none_long') }, get short () { return t('ui.fleet.pin.none') } },
    ...activeRunners.value.map(r => ({ value: 'w:' + r.name, label: wname(r.name), tag: r.name, get note () { return t('ui.fleet.pin.host_note', { host: r.host }) }, get group () { return t('ui.fleet.pin.group_worker') }, pin: true })),
    ...hostNames.value.map(h => ({ value: 'h:' + h, label: h, cls: 'pinh', ic: 'Pin', get group () { return t('ui.fleet.pin.group_machine') } }))
  ])
  // Choices for switching runs
  const setOptions = computed(() => sets.map((s, i) => {
    // Tell apart runs with the same title by the end of the run ID
    const label = s.runId && sets.some(x => x !== s && x.label === s.label) ? t('ui.fleet.run_label', { label: s.label, id: s.runId.split('-').at(-1) }) : s.label
    return { value: i, label, short: s.short || label }
  }))
  // Add runs from the DB list and drop those removed from the page's registration (copies for checking are left alone)
  let listed = false
  function applyList (runs: { runId: string, title: string }[], complete: boolean) {
    const before = sets[cur.value]
    for (const { runId, title } of runs) {
      const s = sets.find(x => x.runId === runId && !x.d?.simulated)
      if (s) s.label = title
      else sets.push({ label: title, runId, d: null })
    }
    // The list is empty before the status is written to the DB, so keep the embedded status
    if (complete && (runs.length || listed)) {
      for (let i = sets.length - 1; i >= 0; i--) if (!sets[i].d?.simulated && !runs.some(r => r.runId === sets[i].runId)) sets.splice(i, 1)
      listed = true
    }
    const goal = wanted ? sets.findIndex(x => x.runId === wanted) : -1
    if (goal >= 0) return pick(goal)
    const at = before ? sets.findIndex(x => x.runId === before.runId && !!x.d?.simulated === !!before.d?.simulated) : -1
    if (at >= 0) { cur.value = at; return }
    pick(0)
    if (before) say(msg('ui.fleet.toast.run_removed', { label: before.label }))
  }

  const followers = id => tally.value.after.get(id) || []
  // Tasks a worker was responsible for (with k, only those in that state)
  const runnerTasks = (n, k = '') => { const g = tally.value.runner.get(n); return !g ? [] : k ? g.state[k] || [] : Object.values(g.state).flat() }
  const runnerDone = n => runnerTasks(n, 'done').length
  const runnerRunning = n => runnerTasks(n, 'running').map(x => x.id)
  const runnerEvents = n => { const out = []; for (const e of evNew.value) if (e.runner === n && out.push(e) >= 15) break; return out }
  const stateTasks = computed(() => (top.value?.kind === 'state' ? inState(top.value.key) : []))
  const pTask = computed(() => (top.value?.kind === 'task' ? byId.value[top.value.key] : null))
  const pHost = computed(() => (top.value?.kind === 'host' ? hosts.value.find(h => h.name === top.value.key) : null))
  const pRunner = computed(() => (top.value?.kind === 'runner' ? runnerBy.value[top.value.key] : null))
  const panelTitle = computed(() => {
    const v = top.value
    if (!v) return ''
    if (v.kind === 'task') return idName(v.key)
    if (v.kind === 'runner') return wname(v.key)
    if (v.kind === 'state') return t('ui.fleet.panel.state', { state: st(v.key).label })
    if (v.kind === 'host') return t('ui.fleet.panel.host', { host: v.key })
    if (v.kind === 'confirm') return v.conf.title
    if (v.kind === 'event') return t('ui.fleet.panel.event')
    if (v.kind === 'files') return v.key.root === 'in' ? t('ui.fleet.panel.folder_in') : t('ui.fleet.panel.folder_out')
    if (v.kind === 'file') return v.key.path.split('/').at(-1)
    if (v.kind === 'alert') return t('ui.fleet.panel.alert')
    if (v.kind === 'op') return t('ui.fleet.panel.op')
    const key = { addTask: 'ui.fleet.panel.add_task', addRunner: 'ui.fleet.panel.add_worker', editRunner: 'ui.fleet.panel.edit_worker', legend: 'ui.fleet.panel.legend' }[v.kind]
    return key ? t(key) : ''
  })

  // Actions: the page only adds requests one at a time to ops in the DB and never rewrites the status data (the effect shows in the status the agent republishes after accepting).
  // While waiting, the sent values are shown in the selects and buttons, and the row is marked as waiting to be applied
  const closed = computed(() => !!d.value?.closed || d.value?.fleet === 'closed')
  // Who may operate: only the owner can send requests; others can only send comments. The tool applies the same check when it takes them in
  const locked = computed(() => closed.value || conn.mode === 'wait' || conn.role !== 'owner')
  const lockReason = computed(() => closed.value ? t('ui.fleet.lock.closed') : conn.mode === 'wait' ? t('ui.fleet.lock.connecting') : t('ui.fleet.lock.owner_only'))
  const canComment = computed(() => !closed.value && conn.mode !== 'wait' && ['owner', 'commenter'].includes(conn.role))
  const canSend = kind => kind === 'comment' ? canComment.value : !locked.value
  const runName = computed(() => dBase.value?.job?.run_id || sets[cur.value]?.runId || '')
  // Request list: requests without a reply yet (this page's copy and requests in the DB) overlaid with replies (status in the DB). Both hold only one's own requests
  const allOps = computed(() => {
    const m = new Map()
    for (const o of local) m.set(o.id, { ...o, st: o.via === 'draft' ? 'draft' : o.via === 'paste' ? 'unsent' : 'requested' })
    for (const [id, o] of requests) m.set(id, { ...m.get(id), ...o, st: 'requested' })
    for (const [id, o] of replies) m.set(id, { ...o, st: o.state === 'accepted' && o.asking ? 'asking' : o.state })
    // Requests to open a file only serve the panel display, so they are not listed
    return [...m.values()].filter(o => o.kind !== 'file.open').sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0))
  })
  const ops = computed(() => allOps.value.filter(o => o.run === runName.value))
  const isOpen = o => ['draft', 'unsent', 'requested', 'accepted', 'asking'].includes(o.st)
  const openOps = computed(() => ops.value.filter(isOpen))
  // Requests that wait for the owner to answer the session in the conversation
  const askingOps = computed(() => openOps.value.filter(o => o.st === 'asking'))
  const doneOps = computed(() => ops.value.filter(o => !isOpen(o)))
  // Requests with no acceptance reply after the waiting time (owner). Those for which the session could not be woken are included at once
  const isLate = o => o.st === 'requested' && conn.role === 'owner' && (!!o.noWake || !['wait', 'available'].includes(conn.wake) || now.value - (Date.parse(o.at) || 0) > cfg.receipt_ms)
  // Requests to copy together: unsent ones and ones that did not reach the session. All runs shown on the page go into one text
  const toCopy = computed(() => allOps.value.filter(o => sets.some(x => x.runId === o.run) && (o.st === 'unsent' || isLate(o) || (o.st === 'requested' && conn.role === 'commenter'))))
  const unsent = computed(() => toCopy.value.filter(o => o.st === 'unsent'))
  const opWords = o => {
    const here = o.run === runName.value
    const target = here ? opTarget(o).label : o.target
    const name = sets.find(x => x.runId === o.run)?.label || o.run
    return [opKind(o.kind), target && o.target ? t('ui.fleet.paste.target', { target }) : '', opDetail(o) ? t('ui.fleet.paste.detail', { detail: opDetail(o) }) : '', t('ui.fleet.paste.run', { name, run: o.run })].filter(Boolean).join(t('ui.common.list_sep'))
  }
  const pasteOf = list => pasteText(list.map(op => ({ op, words: opWords(op) })))
  const paste = computed(() => pasteOf(toCopy.value.slice().reverse()))
  const openOld = computed(() => openOps.value.slice().reverse())
  // Whether the status already reflects a request: applied in the status (IDs of processed requests) is built from the same ledger read as tasks and workers.
  // The time of applying and the time the status was made may come from different machines' clocks, so they are not compared
  const shown = o => (dBase.value?.applied || []).includes(o.id)
  // Applied requests that the shown status has not caught up with yet (up to 10 minutes after this page learned of it).
  // Sent values and temporary states (stopping, resetting and so on) stay during this time, so the page does not appear to go back before the status catches up
  const unshown = o => o.st === 'applied' && !shown(o) && now.value - (o.closedSeen || 0) <= RECENT
  // A page without a DB receives no replies, so drop requests from the local copy once the status shows them applied
  watch(() => dBase.value?.applied, ids => { for (const id of ids || []) if (local.some(o => o.id === id)) settle(id) }, { immediate: true })
  // liveOps: requests on their way, which put workers and tasks in a temporary state. liveOld: the same and the drafts, oldest first, for the values shown
  const liveOps = computed(() => ops.value.filter(o => (isOpen(o) && o.st !== 'draft') || unshown(o)))
  const liveOld = computed(() => ops.value.filter(o => isOpen(o) || unshown(o)).reverse())
  // Drafts of the run shown, oldest first (the order they are sent in)
  const drafts = computed(() => ops.value.filter(o => o.st === 'draft').reverse())
  const opsOf = target => ops.value.filter(o => o.target === target && o.kind !== 'comment')
  const pendingOf = target => openOps.value.filter(o => o.target === target && o.kind !== 'comment').length

  // Progress right after an action: requests on the target show as sent (waiting to be taken in), accepted (waiting to be applied), then applied (waiting for the display to update).
  // Rejected and failed requests show their reason for a while. "Waiting for the display" lasts while the shown status does not yet include the request
  const now = ref(Date.now())
  setInterval(() => { now.value = Date.now() }, Math.min(15000, cfg.receipt_ms / 6))
  const RECENT = 10 * 60 * 1000
  // Target -> requests on it. The mark of a rerun (task.rerun) appears only on the added branch task (args.id), not on the original task (target)
  const marked = computed(() => {
    const m = new Map()
    for (const o of ops.value) {
      if (o.kind === 'comment') continue
      const k = o.kind === 'task.rerun' ? o.args?.id : o.target
      if (m.has(k)) m.get(k).push(o); else m.set(k, [o])
    }
    return m
  })
  const markOf = (target, only = null) => {
    const all = marked.value.get(target)
    if (!all) return null
    const mine = only ? all.filter(only) : all
    const open = mine.filter(isOpen)
    const asking = open.find(o => o.st === 'asking')
    if (asking) return { key: 'asking', label: t('ui.fleet.mark.asking'), title: tr(asking.asking) }
    if (open.some(isLate)) return { key: 'late', label: t('ui.fleet.mark.late'), title: LATE_NOTE() }
    if (open.some(o => o.st === 'requested')) return conn.role === 'owner' ? { key: 'wait', label: t('ui.fleet.mark.wait'), title: t('ui.fleet.mark.wait_title') } : { key: 'late', label: t('ui.fleet.mark.sent'), title: GUEST_NOTE() }
    if (open.some(o => o.st === 'accepted')) return { key: 'taken', label: t('ui.fleet.mark.taken'), title: t('ui.fleet.mark.taken_title') }
    if (open.some(o => o.st === 'draft')) return { key: 'unsent', label: t('ui.fleet.mark.draft'), title: t('ui.fleet.mark.draft_title') }
    if (open.length) return { key: 'unsent', label: t('ui.fleet.mark.unsent'), title: t('ui.fleet.mark.unsent_title') }
    const t0 = o => Date.parse(o.closed_at || o.at) || 0
    const last = mine.slice().sort((a, b) => t0(b) - t0(a))[0]
    if (!last || now.value - t0(last) > RECENT) return null
    if (unshown(last)) return { key: 'applied', label: t('ui.fleet.mark.applied'), title: t('ui.fleet.mark.applied_title') }
    if (last.st === 'rejected' || last.st === 'failed') return { key: 'fail', label: last.st === 'rejected' ? t('ui.fleet.mark.rejected') : t('ui.fleet.mark.failed'), title: tr(last.result || '') }
    return null
  }
  // State of the usage reading: the time of the register (worker.add) or start (worker.start, fleet.start) request is used to decide "reading"
  // Workers of an engine that does not read usage (`reads_usage` is false) are never "reading" (no endlessly spinning icon)
  const usageOf = r => {
    if (!readsUsage(d.value, r.engine)) return usageInfo(r, now.value, 0)
    // A standby worker (no task to take) does not read usage on a start request.
    // A registered worker may use a value read before registration by another worker on the same account, so if a value has arrived it is not "reading"
    const got = !!(r.usage?.read_at || r.usage?.at)
    const since = ops.value.filter(o => ((!got && o.kind === 'worker.add') || (!r.standby && (o.kind === 'worker.start' || o.kind === 'fleet.start'))) && (o.kind === 'fleet.start' || o.target === r.name) && !['rejected', 'failed', 'draft'].includes(o.st))
      .reduce((m, o) => Math.max(m, Date.parse(o.at) || 0), 0)
    return usageInfo(r, now.value, since)
  }
  // Reload usage: state of the button shown on workers whose value is old or unreadable. One request (usage.refresh) re-reads all such workers in the run.
  // wait: that worker's machine has not finished reading. late: no response from the machine after RELOAD_MS (the button can be pressed again)
  const RELOAD_MS = 5 * 60 * 1000
  function reloadOf (r) {
    if (locked.value || !r || r.released || r._pending || !readsUsage(d.value, r.engine) || !['old', 'failed'].includes(usageOf(r).key)) return null
    const o = ops.value.filter(o => o.kind === 'usage.refresh' && ((isOpen(o) && o.st !== 'unsent' && !isLate(o)) || (o.st === 'applied' && unshown(o)))).sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0))[0]
    if (!o || (o.st === 'accepted' && !(o.waiting || []).includes(r.host))) return { key: 'idle', title: t('ui.fleet.reload.idle') }
    if (now.value - (Date.parse(o.at) || 0) > RELOAD_MS) return { key: 'late', title: t('ui.fleet.reload.late', { host: r.host }) }
    return { key: 'wait', title: t('ui.fleet.reload.wait') }
  }
  function reloadUsage () {
    if (openOps.value.some(o => o.kind === 'usage.refresh' && o.st === 'unsent')) { say(msg('ui.fleet.toast.reload_unsent')); return }
    if ((d.value?.runners || []).some(r => reloadOf(r)?.key === 'wait')) { say(msg('ui.fleet.note.busy')); return }
    send('usage.refresh')
  }
  // Refresh the state of the Fleet: every machine looks at its workers and reads their usage again. While one request is on its way
  // another is not sent, but a machine that does not answer blocks it for no longer than RELOAD_MS
  const refreshing = computed(() => ops.value.some(o => o.kind === 'fleet.refresh' && (o.st === 'unsent' || ((isOpen(o) || unshown(o)) && now.value - (Date.parse(o.at) || 0) <= RELOAD_MS))))
  // Provisional rows that list an add request just sent before it reaches the status: adding a worker (worker.add) and running a task again (task.rerun, next to the original).
  // Shown while the request is open, and while it is applied but the status has no real row yet. Once the status has a row with the same name or ID, the provisional row is not shown.
  // Rejected and failed requests show their reason on the row and disappear after 3 minutes. Provisional rows cannot be operated (inert)
  const PROV_KEEP = 3 * 60 * 1000
  function withProvisional (b) {
    if (!b) return b
    const at = o => Date.parse(o.closed_at || o.at) || 0
    const list = ops.value.filter(o => (o.kind === 'worker.add' || o.kind === 'task.rerun') && (isOpen(o) ||
      ((o.st === 'rejected' || o.st === 'failed') && now.value - at(o) <= PROV_KEEP) || unshown(o))).reverse()
    if (!list.length) return b
    const tasks = b.tasks || []
    let runners = b.runners || []
    const have = new Map<string, any>(tasks.map(t => [t.id, t]))
    const added = new Map()   // original task ID -> provisional rows, inserted after the run of its branch tasks
    for (const o of list) {
      const a = o.args || {}
      const failed = o.st === 'rejected' || o.st === 'failed'
      const note = failed ? t('ui.fleet.provisional.failed', { reason: tr(o.result || '') }) : o.st === 'draft' ? t('ui.fleet.mark.draft_title') : t('ui.fleet.provisional.waiting')
      if (o.kind === 'worker.add') {
        if (runners.some(r => r.name === o.target)) continue
        runners = [...runners, { _failed: failed, name: o.target, host: a.host || '', engine: a.engine || '', ...Object.fromEntries(engineFields(b, a.engine).map(f => [f.key, a[f.key]])), concurrency: a.concurrency ?? 1, usage_cap: a.usage_cap || 'none', alive: false, stopped: null, released: false, hold: note, _pending: o.id }]
      } else {
        const origin = have.get(o.target)
        if (!origin || have.has(a.id)) continue
        const root = origin.origin || origin.id
        const row = { ...origin, _failed: failed, id: a.id, origin: root, state: 'pending', runner: '', host: '', started: '', finished: '', step: note, result: '', files: [], attempt: 0, gen: 0, cost_usd: 0, history: [],
          priority: a.priority ?? origin.priority, pin_runner: a.pin_runner || '', pin_host: a.pin_host || '', _pending: o.id }
        have.set(a.id, row)
        if (added.has(root)) added.get(root).push(row); else added.set(root, [row])
      }
    }
    if (!added.size) return { ...b, runners }
    const last = new Map()
    tasks.forEach((t, i) => { const root = t.origin || t.id; if (added.has(root)) last.set(root, i) })
    return { ...b, runners, tasks: tasks.flatMap((t, i) => { const root = t.origin || t.id; return last.get(root) === i ? [t, ...added.get(root)] : [t] }) }
  }
  // Progress mark of Fleet start/stop requests
  const fleetMark = computed(() => markOf('', o => o.kind.startsWith('fleet.')))
  // The language of the run, for every viewer: the owner sets it with a request, and the status names it once applied
  const runLanguage = computed(() => dBase.value?.i18n?.default || '')
  watch(runLanguage, setRunDefault, { immediate: true, flush: 'sync' })
  // What a request set for the run ('' = nothing: the job definition or the machine decides)
  const runLanguageSet = computed(() => dBase.value?.i18n?.run || '')
  const runLanguageOp = computed(() => openOps.value.find(o => o.kind === 'run.set'))
  const setRunLanguage = (code: string) => { if (code !== runLanguageSet.value) send('run.set', '', { language: code }) }
  // While a request of the same kind is open on the same target, do not send another (value changes may be repeated, since the last value wins)
  const ONCE = new Set(['run.set', 'task.retry', 'task.rerun', 'task.skip', 'task.unskip', 'worker.start', 'worker.stop', 'worker.release', 'worker.unrelease', 'fleet.start', 'fleet.stop', 'fleet.close', 'alert.resolve'])
  const busyOf = (kind, target = '') => ONCE.has(kind) && openOps.value.some(o => o.kind === kind && o.target === target && o.st !== 'draft')
  const BUSY = () => t('ui.fleet.note.busy')

  // Notice after sending (shown at the bottom of the screen for a few seconds). Kept as a message object, so it follows the viewer's language
  const toastMsg = ref<Msg>('')
  const toast = computed(() => tr(toastMsg.value))
  let toastT: ReturnType<typeof setTimeout> | undefined
  function say (s: Msg) { toastMsg.value = s; clearTimeout(toastT); toastT = setTimeout(() => { toastMsg.value = '' }, 5000) }
  // The name of a request kind, for use inside a message object
  const kindMsg = (kind: string) => (has(`ui.op_kind.${kind}`) ? msg(`ui.op_kind.${kind}`) : kind)
  const onFail = () => say(msg('ui.fleet.toast.record_failed'))
  const onUnreached = () => say(msg('ui.fleet.toast.unreached'))
  // Changes of settings become drafts while the viewer sends changes together, and while drafts remain (a later change must not be undone by an earlier draft).
  // The other requests are sent at once. A start takes the drafts along, so that work does not begin with the old settings
  const HELD = new Set(['worker.set', 'worker.add', 'worker.release', 'worker.unrelease', 'task.priority', 'task.pin', 'task.skip', 'task.unskip'])
  const OPPOSITE = { 'worker.release': 'worker.unrelease', 'worker.unrelease': 'worker.release', 'task.skip': 'task.unskip', 'task.unskip': 'task.skip' }
  // One draft per kind and target: a later change replaces the earlier one, and an opposite one takes it back
  function keepDraft (op) {
    const mine = drafts.value.filter(o => o.target === op.target)
    const undone = mine.find(o => o.kind === OPPOSITE[op.kind])
    if (undone) { discard(undone.id); return null }
    const same = mine.find(o => o.kind === op.kind)
    return same ? amend(same.id, { args: op.kind === 'worker.set' ? { ...same.args, ...op.args } : op.args }) : hold(op)
  }
  function sendAll () {
    const list = drafts.value
    if (!list.length || locked.value) return
    for (const o of list) if (o.kind === 'worker.add' && o.start) startAfter.set(o.id, o.target)
    sendDrafts(list.map(o => o.id), onFail, onUnreached)
    say(conn.mode === 'db' ? msg('ui.fleet.toast.drafts_sent', { count: list.length }) : msg('ui.fleet.toast.record_failed'))
  }
  function confirmDiscard () {
    confirm(() => ({ title: t('ui.fleet.confirm.discard.title'), button: t('ui.fleet.confirm.discard.button'), items: [
      [t('ui.fleet.confirm.row.target'), t('ui.app.drafts', { count: drafts.value.length })],
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.discard.undo')]] }), { run: () => { for (const o of drafts.value) discard(o.id) } })
  }
  // auto: sent by the page itself, not by a press
  function send (kind, target = '', args = {}, text = '', auto = false) {
    if (!canSend(kind) || !runName.value) return null
    if (busyOf(kind, target)) { say(msg('ui.fleet.note.busy')); return null }
    const op = { id: newId(), run: runName.value, kind, target, args, text, at: stamp() }
    if (HELD.has(kind) && conn.mode === 'db' && (batch.value || drafts.value.length)) return keepDraft(op)
    if (!auto && drafts.value.length && (kind === 'fleet.start' || kind === 'worker.start')) {
      const e = hold(op)
      sendAll()
      return e
    }
    const e = write(op, onFail, onUnreached)
    const name = kindMsg(kind)
    say(e.via === 'paste' ? msg('ui.fleet.toast.paste_made', { name }) : kind === 'usage.refresh' ? msg('ui.fleet.toast.reload_requested') : conn.role === 'owner' ? msg('ui.fleet.toast.sent', { name }) : msg('ui.fleet.toast.sent_guest', { name }))
    return e
  }
  // Worker colours: four colours assigned in the order of workers in the data (repeating from the fifth worker; tell them apart by name and icon)
  // Rebuild only when a field that affects the name display changes (rebuilding redraws every component that shows a worker name)
  watch(() => JSON.stringify((d.value?.runners || []).map(r => [r.name, r.label, r.engine, engineLabel(r), r.released])), () => {
    for (const k of Object.keys(WINFO)) delete WINFO[k]
    ;(d.value?.runners || []).forEach((r, i) => { WINFO[r.name] = { label: r.label || '', kind: r.engine || '', icon: engineSpec(d.value, r.engine)?.icon ?? null, color: `var(--w${i % 4})`, released: !!r.released, get engine () { return engineLabel(r) } } })
  }, { immediate: true })
  // Notify when a request sent from this page moves forward (accepted, applied, rejected, failed)
  const told = new Map<string, string>()
  watch(() => ops.value.filter(o => sent.has(o.id)).map(o => [o.id, o.st, o.kind, o.result]), rows => {
    for (const [id, s, kind, result] of rows) {
      const prev = told.get(id)
      told.set(id, s)
      if (prev === undefined || prev === s) continue
      const name = kind ? kindMsg(kind) : msg('ui.fleet.toast.operation')
      if (s === 'asking') say(msg('ui.fleet.toast.asking'))
      else if (s === 'accepted' && prev !== 'asking') say(msg('ui.fleet.toast.accepted', { name }))
      else if (s === 'applied') say(msg('ui.fleet.toast.applied', { name }))
      else if (s === 'rejected' || s === 'failed') say(msg(s === 'rejected' ? 'ui.fleet.toast.rejected' : 'ui.fleet.toast.failed', { name, reason: result || '' }))
    }
  }, { immediate: true })

  // Workers and tasks overlaid with requests waiting to be applied (for selects and buttons; state chips stay as in the status data)
  function runnerView (r) {
    if (!r || r === nr) return r
    const v = { ...r }
    for (const o of liveOld.value) {
      if (o.kind === 'fleet.start' || o.kind === 'fleet.stop') { if (!v.released) v.stopped = o.kind === 'fleet.stop' }
      else if (o.target !== r.name) continue
      else if (o.kind === 'worker.set') Object.assign(v, o.args)
      else if (o.kind === 'worker.start' || o.kind === 'worker.stop') v.stopped = o.kind === 'worker.stop'
      else if (o.kind === 'worker.release' || o.kind === 'worker.unrelease') v.released = o.kind === 'worker.release'
    }
    return v
  }
  // The worker state to show: the status state (runKey) overlaid with open start, stop and retire requests, and holding (alive with a hold).
  // Provisional rows are adding / could not add. Once the request is applied and the status catches up, the status state is shown again
  const WORKER_OPS = ['fleet.start', 'fleet.stop', 'worker.start', 'worker.stop', 'worker.release']
  function runPhase (r) {
    if (r._pending) return r._failed ? 'add_failed' : 'adding'
    const raw = runKey(r)
    if (raw === 'released') return raw
    const mine = liveOps.value.find(o => WORKER_OPS.includes(o.kind) && (o.kind.startsWith('fleet.') || o.target === r.name))
    if (mine) {
      if (mine.kind.endsWith('start') && raw !== 'alive' && raw !== 'standby') return 'starting'
      if (mine.kind.endsWith('stop') && raw !== 'stopped' && raw !== 'idle') return 'stopping'
      if (mine.kind === 'worker.release') return 'releasing'
    }
    return raw === 'alive' && r.hold ? 'waiting' : raw
  }
  // Extra note on the task state shown: the state an open request is about to bring (resetting, adding and so on), otherwise ''
  const NOW_TASK = { 'task.retry': 'ui.fleet.task_now.retry', 'task.skip': 'ui.fleet.task_now.skip', 'task.unskip': 'ui.fleet.task_now.unskip' }
  function taskNow (x) {
    if (x._pending) return x._failed ? t('ui.fleet.task_now.add_failed') : t('ui.fleet.task_now.adding')
    const o = liveOps.value.find(o => o.target === x.id && NOW_TASK[o.kind])
    return o ? t(NOW_TASK[o.kind]) : ''
  }
  // Whether a worker is started (has been asked to start). Old data without stopped decides by liveness
  const isOn = r => ('stopped' in r ? r.stopped === false : !!r.alive)
  function taskView (x) {
    const v = { ...x }
    for (const o of liveOld.value) {
      if (o.target !== x.id) continue
      if (o.kind === 'task.priority') v.priority = o.args?.priority
      else if (o.kind === 'task.pin') { v.pin_runner = o.args?.runner || ''; v.pin_host = o.args?.host || '' }
    }
    return v
  }

  // Priority: the data is a number (larger first). The page offers high (1), normal (0) and low (-1), reading positive numbers as high and negative ones as low
  const PRIO = [{ value: 'high', get label () { return t('ui.fleet.priority.high') }, cls: 'hi', ic: 'ArrowUp' }, { value: 'normal', get label () { return t('ui.fleet.priority.normal') }, cls: 'nm' }, { value: 'low', get label () { return t('ui.fleet.priority.low') }, cls: 'lo', ic: 'ArrowDown' }]
  const PRIO_NUM = { high: 1, normal: 0, low: -1 }
  const prioKey = n => ((n ?? 0) > 0 ? 'high' : (n ?? 0) < 0 ? 'low' : 'normal')
  const prioName = n => PRIO.find(o => o.value === prioKey(n)).label
  const prioOf = x => taskView(x).priority
  const setPriority = (x, k) => { if (prioKey(prioOf(x)) !== k) send('task.priority', x.id, { priority: PRIO_NUM[k] }) }
  const canPin = x => !locked.value && !x._pending && ['pending', 'blocked', 'paused'].includes(x.state)
  const pinReason = x => {
    if (locked.value) return lockReason.value
    const key = ({ running: 'ui.fleet.pin.reason.running', done: 'ui.fleet.pin.reason.done', failed: 'ui.fleet.pin.reason.failed', skipped: 'ui.fleet.pin.reason.skipped' })[x.state]
    return key ? t(key) : ''
  }
  const pinKeyOf = v => (v.pin_runner ? 'w:' + v.pin_runner : v.pin_host ? 'h:' + v.pin_host : '')
  const pinKey = x => pinKeyOf(taskView(x))
  const pinName = k => (!k ? t('ui.fleet.pin.none') : k.startsWith('w:') ? wname(k.slice(2)) : t('ui.fleet.pin.machine', { host: k.slice(2) }))
  const pinLabel = x => pinName(pinKey(x))
  const pinHost = x => (x.pin_runner ? runnerBy.value[x.pin_runner]?.host || '' : x.pin_host || '')
  function setPin (x, k) {
    if (pinKey(x) === k) return
    send('task.pin', x.id, k.startsWith('w:') ? { runner: k.slice(2) } : k.startsWith('h:') ? { host: k.slice(2) } : {})
  }
  const canSkip = x => !['running', 'done', 'skipped'].includes(x.state)
  // When a paused task is expected to resume: the reset time of the responsible worker's window that reached its cap (otherwise the worker's hold reason)
  function resumeText (x) {
    const r = runnerBy.value[x.runner]
    if (!r) return '—'
    const reset = windows(r).filter(w => w.over && w.resets).map(w => w.resets).sort().at(-1)
    if (reset) return t('ui.fleet.resume_after', { time: fmt(reset) })
    return r.hold ? tr(r.hold) : '—'
  }
  // Can be retried: stopped, paused or unresponsive tasks (a finished task is run again by adding a branch task) (same condition as the tool accepts)
  const canRetry = x => ['failed', 'paused'].includes(x.state) || (x.state === 'running' && !!x.stale)
  // Concurrency limit: parallel.max_total of the job definition (one worker cannot exceed the overall limit), 8 if absent. The tool accepts up to 32
  const concMax = r => Math.min(32, Math.max(d.value?.job?.parallel?.max_total || 8, r.concurrency || 1))
  const setConcurrency = (r, v) => send('worker.set', r.name, { concurrency: Math.min(32, Math.max(1, Math.round(v))) })
  // Stopping a worker: it takes no new tasks. Agents of running tasks are not stopped
  const setAlive = (r, v) => send(v ? 'worker.start' : 'worker.stop', r.name)
  const setReleased = (r, v) => send(v ? 'worker.release' : 'worker.unrelease', r.name)
  const setRun = stop => send(stop ? 'fleet.stop' : 'fleet.start')
  function setCapW (r, w, v) {
    if (r === nr) { nr.usage_cap = capCompose(nr.usage_cap, w, v); return }
    send('worker.set', r.name, { usage_cap: capCompose(runnerView(r).usage_cap, w, v) })
  }
  // The ⋯ menu: for workers, change settings, retire (confirmed, as hard to take back) and restore. Not shown on a closed run
  const runnerMenu = r => {
    if (r._pending) return []
    if (locked.value) return []
    const v = runnerView(r)
    return [
      { label: t('ui.fleet.menu.edit_worker'), title: t('ui.fleet.menu.edit_worker_title'), disabled: v.released ? t('ui.fleet.menu.edit_worker_released') : '', run: () => openFresh({ kind: 'editRunner', key: r.name }) },
      ...(v.released
        ? [{ label: t('ui.fleet.menu.restore'), title: t('ui.fleet.menu.restore_title'), disabled: busyOf('worker.unrelease', r.name) ? BUSY() : '', run: () => setReleased(r, false) }]
        : [{ label: t('ui.fleet.menu.retire'), danger: true, title: t('ui.fleet.menu.retire_title'), disabled: busyOf('worker.release', r.name) ? BUSY() : '', run: () => confirmRelease(r) }])
    ]
  }
  // The ⋯ of the worker detail panel: start/stop of the table row plus the row's ⋯ actions (concurrency and caps are changed with the panel's fields)
  const runnerPanelMenu = r => {
    if (locked.value || r._pending) return []
    const v = runnerView(r)
    const run = isOn(v) && !v.released
      ? { label: t('ui.fleet.menu.stop_worker'), title: t('ui.fleet.menu.stop_worker_title'), run: () => confirmRunnerStop(r) }
      : { label: t('ui.fleet.menu.start_worker'), title: t('ui.fleet.menu.start_worker_title'), disabled: v.released ? t('ui.fleet.menu.start_worker_released') : '', run: () => setAlive(r, true) }
    return [run, ...runnerMenu(r)]
  }
  // Changing worker settings: the display name and the fields of the worker's engine. The before and after are shown, then sent with the change button
  const er = reactive({ label: '', fields: {} as Record<string, any> })
  const erFields = computed(() => (pEdit.value ? engineFields(d.value, pEdit.value.engine) : []))
  const fieldText = (v: any) => String(v ?? '').trim()
  const pEdit = computed(() => (top.value?.kind === 'editRunner' ? runnerBy.value[top.value.key] : null))
  watch(() => (top.value?.kind === 'editRunner' ? top.value.key : ''), k => { const r = runnerBy.value[k]; if (r) { er.label = wname(r.name); er.fields = Object.fromEntries(engineFields(d.value, r.engine).map(f => [f.key, r[f.key] ?? ''])) } })
  const erErr = computed(() => {
    const r = pEdit.value; if (!r) return {}
    const out: Record<string, string> = { label: !er.label.trim() ? t('ui.fleet.error.label_required') : nameErr(r, er.label.trim()) }
    for (const f of erFields.value) out['f:' + f.key] = fieldText(r[f.key]) && !fieldText(er.fields[f.key]) ? t('ui.fleet.error.field_required', { name: f.label }) : f.type === 'number' && fieldText(er.fields[f.key]) && isNaN(Number(er.fields[f.key])) ? t('ui.fleet.error.field_number', { name: f.label }) : ''
    return out
  })
  // A field counts as changed when it has a value that differs from the worker's
  const fieldChanged = (r, f) => !!fieldText(er.fields[f.key]) && fieldText(er.fields[f.key]) !== fieldText(r[f.key])
  const fieldValue = (f, v) => (f.type === 'number' ? Number(v) : typeof v === 'string' ? v.trim() : v)
  const erDiff = computed(() => {
    const r = pEdit.value; if (!r) return []
    const out = []
    if (er.label.trim() !== wname(r.name)) out.push([t('ui.fleet.field.display_name'), wname(r.name), er.label.trim()])
    for (const f of erFields.value) if (fieldChanged(r, f)) out.push([f.label, fieldText(r[f.key]) || t('ui.fleet.field.no_value'), fieldText(er.fields[f.key])])
    return out
  })
  const erBad = computed(() => !erDiff.value.length || Object.values(erErr.value).some(Boolean))
  function applyEdit () {
    const r = pEdit.value; if (!r || erBad.value) return
    const args: Record<string, any> = {}
    if (er.label.trim() !== wname(r.name)) args.label = er.label.trim()
    for (const f of erFields.value) if (fieldChanged(r, f)) args[f.key] = fieldValue(f, er.fields[f.key])
    const e = send('worker.set', r.name, args)
    stack.value = e ? [{ kind: 'op', key: e.id }] : []
  }
  // The ⋯ menu: for tasks, skip, include again, retry. Not shown on a closed run
  const taskMenu = x => locked.value || x._pending ? [] : [
    x.state === 'skipped'
      ? { label: t('ui.fleet.menu.unskip'), disabled: busyOf('task.unskip', x.id) ? BUSY() : '', run: () => send('task.unskip', x.id) }
      : { label: t('ui.fleet.menu.skip'), disabled: canSkip(x) ? (busyOf('task.skip', x.id) ? BUSY() : '') : t('ui.fleet.menu.skip_blocked'), title: t('ui.fleet.menu.skip_title'), run: () => confirmSkip(x) },
    { label: retryLabel(x), danger: !canRerun(x), disabled: canRedo(x) ? (busyOf(canRerun(x) ? 'task.rerun' : 'task.retry', x.id) ? BUSY() : '') : t('ui.fleet.menu.redo_blocked'), title: canRerun(x) ? t('ui.fleet.menu.rerun_title') : t('ui.fleet.menu.retry_title'), run: () => confirmRedo(x) }
  ]
  // Confirmation panel: shows what pressing will do, as item/value pairs with numbers from this data
  const runningOf = rs => rs.reduce((a, r) => a + runnerTasks(r.name, 'running').length, 0)
  const runRow = (n: number) => [t('ui.fleet.confirm.row.running_tasks'), n ? t('ui.fleet.confirm.running_continue', { count: n }) : t('ui.fleet.confirm.none')]
  const lag = () => [t('ui.fleet.confirm.row.apply'), t('ui.fleet.confirm.apply_lag')]
  function confirmFleetStop () {
    const rs = activeRunners.value.filter(r => isOn(runnerView(r)))
    const n = runningOf(d.value?.runners || [])
    confirm(() => ({ title: t('ui.fleet.confirm.fleet_stop.title'), button: t('ui.fleet.confirm.fleet_stop.button'), items: [
      [t('ui.fleet.confirm.row.target'), t('ui.fleet.confirm.fleet_stop.target', { n: rs.length }), rs.map(r => r.name)],
      [t('ui.fleet.confirm.row.new_tasks'), t('ui.fleet.confirm.fleet_stop.new_tasks')],
      runRow(n),
      lag(),
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.fleet_stop.undo')]] }), { run: () => setRun(true) })
  }
  function confirmRunnerStop (r) {
    const n = runningOf([r])
    confirm(() => ({ title: t('ui.fleet.confirm.worker_stop.title', { name: r.name }), button: t('ui.fleet.confirm.worker_stop.button'), items: [
      [t('ui.fleet.confirm.row.target'), r.host, [r.name]],
      [t('ui.fleet.confirm.row.new_tasks'), t('ui.fleet.confirm.worker_stop.new_tasks')],
      runRow(n),
      lag(),
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.worker_stop.undo')]] }), { run: () => setAlive(r, false) })
  }
  function confirmRelease (r) {
    const n = runningOf([r])
    confirm(() => ({ title: t('ui.fleet.confirm.retire.title', { name: r.name }), button: t('ui.fleet.confirm.retire.button'), items: [
      [t('ui.fleet.confirm.row.target'), r.host, [r.name]],
      [t('ui.fleet.confirm.row.new_tasks'), t('ui.fleet.confirm.retire.new_tasks')],
      runRow(n),
      [t('ui.fleet.confirm.row.actions'), t('ui.fleet.confirm.retire.actions')],
      lag(),
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.retire.undo')]] }), { run: () => setReleased(r, true) })
  }
  function confirmSkip (x) {
    const total = denom.value
    confirm(() => ({ title: t('ui.fleet.confirm.skip.title', { task: idName(x.id) }), button: t('ui.fleet.confirm.skip.button'), items: [
      [t('ui.fleet.confirm.row.target'), idName(x.id)],
      [t('ui.fleet.confirm.row.state'), t('ui.fleet.confirm.skip.state', { state: st(x.state).label })],
      [t('ui.fleet.confirm.row.execution'), t('ui.fleet.confirm.skip.execution')],
      [t('ui.fleet.confirm.row.progress'), t('ui.fleet.confirm.skip.progress', { from: total, to: total - 1 })],
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.skip.undo')]] }), { run: () => send('task.skip', x.id) })
  }
  // No worker on any machine is running (not started or stopped). False when there are no workers (nothing can be started, so do not ask)
  const noWorkerRunning = computed(() => activeRunners.value.length > 0 && !activeRunners.value.some(r => ['alive', 'starting', 'standby'].includes(runKey(runnerView(r)))))
  const retryLabel = x => x.state === 'done' ? t('ui.fleet.action.rerun') : t('ui.fleet.action.retry')
  const canRerun = x => x.state === 'done'
  const canRedo = x => canRerun(x) || canRetry(x)
  const confirmRedo = x => canRerun(x) ? confirmRerun(x) : confirmRetry(x)
  // Option to also send a Fleet start after a request that starts work, when no worker is running (on by default)
  const startOption = () => noWorkerRunning.value ? reactive({ get label () { return t('ui.fleet.confirm.start_option') }, on: true }) : null
  // Capture whether to add the row when the confirmation opens; the returned function builds it at display time
  const startRow = () => {
    const idle = noWorkerRunning.value
    return () => idle ? [[t('ui.fleet.confirm.row.workers'), t('ui.fleet.confirm.none_running')]] : []
  }
  // For failed, paused or unresponsive tasks, put the same task back to not started and run it from the beginning
  function confirmRetry (x) {
    const g = x.gen || 0
    const option = startOption()
    const extra = startRow()
    confirm(() => ({ title: t('ui.fleet.confirm.retry.title', { task: idName(x.id) }), button: t('ui.fleet.confirm.retry.button'), items: [
      [t('ui.fleet.confirm.row.target'), idName(x.id)],
      [t('ui.fleet.confirm.row.state'), t('ui.fleet.confirm.retry.state', { state: x.stale ? t('ui.fleet.stale') : st(x.state).label, from: g, to: g + 1 })],
      [t('ui.fleet.confirm.row.execution'), t('ui.fleet.confirm.retry.execution')],
      ...extra(),
      ...(x.stale ? [[t('ui.fleet.confirm.row.stalled_machine'), t('ui.fleet.confirm.retry.stalled_machine')]] : []),
      [t('ui.fleet.confirm.row.if_not_applied'), t('ui.fleet.confirm.retry.if_not_applied')],
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.retry.undo')]] }), { option, run: () => {
      const e = send('task.retry', x.id)
      if (e && option?.on) send('fleet.start')
    } })
  }
  // A finished task is kept, and a branch task with the same content (original ID plus -number) is added and run. Priority and worker are chosen on sending
  function nextBranchId (x) {
    const root = x.origin || x.id
    let n = 2
    while (byId.value[`${root}-${n}`]) n++
    return `${root}-${n}`
  }
  function confirmRerun (x) {
    const newId = nextBranchId(x)
    const form = reactive({ prio: prioKey(prioOf(x)), pin: pinKey(x) })
    const option = startOption()
    const extra = startRow()
    const total = denom.value
    const fields = [
      { key: 'prio', get label () { return t('ui.fleet.field.priority') }, options: PRIO, get title () { return t('ui.fleet.confirm.rerun.priority_title') } },
      { key: 'pin', get label () { return t('ui.fleet.field.worker') }, options: pinOptions.value, get title () { return t('ui.fleet.confirm.rerun.pin_title') } }]
    confirm(() => ({ title: t('ui.fleet.confirm.rerun.title', { task: idName(x.id) }), button: t('ui.fleet.confirm.rerun.button'), items: [
      [t('ui.fleet.confirm.row.target'), idName(x.id)],
      [t('ui.fleet.confirm.row.added_task'), t('ui.fleet.confirm.rerun.added_task', { id: newId, original: x.id })],
      [t('ui.fleet.confirm.row.original_task'), t('ui.fleet.confirm.rerun.original_task')],
      [t('ui.fleet.confirm.row.output_place'), t('ui.fleet.confirm.rerun.output_place', { id: newId })],
      [t('ui.fleet.confirm.row.progress'), t('ui.fleet.confirm.rerun.progress', { from: total, to: total + 1 })],
      ...extra(),
      [t('ui.fleet.confirm.row.if_not_applied'), t('ui.fleet.confirm.rerun.if_not_applied')],
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.rerun.undo')]] }), { option, form, fields, run: () => {
      const args: Record<string, any> = { id: newId, priority: PRIO_NUM[form.prio] }
      if (form.pin.startsWith('w:')) args.pin_runner = form.pin.slice(2)
      else if (form.pin.startsWith('h:')) args.pin_host = form.pin.slice(2)
      const e = send('task.rerun', x.id, args)
      if (e && option?.on) send('fleet.start')
    } })
  }
  function confirmClose () {
    const n = runningOf(d.value?.runners || [])
    const job = d.value.job.title || d.value.job.name
    confirm(() => ({ title: t('ui.fleet.confirm.close.title'), button: t('ui.fleet.confirm.close.button'), items: [
      [t('ui.fleet.confirm.row.target'), job],
      [t('ui.fleet.confirm.row.workers'), t('ui.fleet.confirm.close.workers')],
      runRow(n),
      [t('ui.fleet.confirm.row.actions'), t('ui.fleet.confirm.close.actions')],
      [t('ui.fleet.confirm.row.undo'), t('ui.fleet.confirm.close.undo')]] }), { run: () => send('fleet.close') })
  }
  const fleetMenu = computed(() => locked.value ? [] : [{ label: t('ui.op_kind.fleet.refresh'), title: t('ui.fleet.menu.refresh_title'), disabled: refreshing.value ? BUSY() : '', run: () => send('fleet.refresh') }, { label: t('ui.fleet.menu.close_run'), danger: true, title: t('ui.fleet.menu.close_run_title'), run: confirmClose }])

  // Adding tasks: the text is sent to the agent as a request. The agent adds tasks to match the job definition
  const tq = reactive({ text: '', sent: '' })
  function sendTaskReq () {
    const text = tq.text.trim(); if (!text) return
    const e = send('request', '', {}, t('ui.fleet.request.add_task', { text }))
    if (e) { tq.sent = e.id; tq.text = '' }
  }
  function cancelTaskReq () { tq.sent = '' }
  const nr = reactive({ name: '', hostPick: '', hostOther: '', engine: '', fields: {} as Record<string, any>, concurrency: 1, usage_cap: { five_hour: 90, seven_day: 95 }, start: false })
  const nrHost = computed(() => (nr.hostPick === '__other' ? nr.hostOther.trim() : nr.hostPick))
  const nrFields = computed(() => engineFields(d.value, nr.engine))
  // Whether the chosen engine can run on the chosen machine, and what the engine says about isolation
  const nrEngine = computed(() => ({ ...availability(d.value, nr.engine, nrHost.value), isolation: isolationNote(d.value, nr.engine) }))
  // The engine choice starts at the first engine of the status; changing the engine clears its fields
  watch(() => [(d.value?.engines || []).map(e => e.name).join(' '), nr.engine], () => {
    const names = (d.value?.engines || []).map(e => e.name)
    if (names.length && !names.includes(nr.engine)) nr.engine = names[0]
  }, { immediate: true })
  watch(() => nr.engine, () => { nr.fields = {} })
  // Machines a worker can be placed on: those that wrote status/<machine>.json in the run folder (hosts in the data). Old data without hosts builds the list from workers' and tasks' machines
  const pcOptions = computed(() => {
    const hs = (d.value?.hosts || []).filter(Boolean)
    const list = hs.length ? hs : hostNames.value
    return [...list.map(h => ({ value: h, label: h, ic: 'Monitor' })), { value: '__other', label: t('ui.fleet.field.other_machine'), ic: 'Plus' }]
  })
  const nrErrs = computed(() => ({
    name: !nr.name.trim() ? t('ui.fleet.error.name_required') : runnerBy.value[nr.name.trim()] ? t('ui.fleet.error.name_exists') : '',
    host: !nr.hostPick ? t('ui.fleet.error.machine_required') : nr.hostPick === '__other' && !nr.hostOther.trim() ? t('ui.fleet.error.machine_name_required') : '',
    engine: !nr.engine ? t('ui.fleet.error.engine_required') : nrEngine.value.available === false ? t('ui.fleet.error.engine_unavailable', { engine: engineName(d.value, nr.engine), host: nrHost.value }) : '',
    ...Object.fromEntries(nrFields.value.map(f => ['f:' + f.key, f.required && !fieldText(nr.fields[f.key]) ? t('ui.fleet.error.field_required', { name: f.label }) : f.type === 'number' && fieldText(nr.fields[f.key]) && isNaN(Number(nr.fields[f.key])) ? t('ui.fleet.error.field_number', { name: f.label }) : ''])),
    concurrency: !(nr.concurrency >= 1 && nr.concurrency <= 32) ? t('ui.fleet.error.concurrency_range') : ''
  }))
  const nrBad = computed(() => Object.values(nrErrs.value).some(Boolean))
  const nrSeen = reactive<Record<string, boolean>>({})
  const nrTried = ref(false)
  const nrShow = k => ((nrSeen[k] || nrTried.value) && nrErrs.value[k]) || ''
  // When the add panel is opened again, reset the validation display to its initial state
  watch(() => top.value?.kind, k => {
    if (k === 'addRunner') { for (const x in nrSeen) delete nrSeen[x]; nrTried.value = false; nr.start = fleetStarted() }
  })
  // The tool leaves an added worker not started until a start request names it. While the Fleet runs, a person who adds
  // a worker expects it to work, so the form offers to start it: the start request is sent once the status lists the worker
  const fleetStarted = () => (d.value?.runners || []).some(r => r.stopped === false && !r.released)
  const startAfter = new Map<string, string>()   // id of the add request -> worker name
  watch(() => [ops.value.map(o => o.id + ':' + o.st).join(), (dBase.value?.runners || []).map(r => r.name).join()], () => {
    for (const [id, name] of startAfter) {
      const o = ops.value.find(o => o.id === id)
      if (o && (o.st === 'rejected' || o.st === 'failed')) startAfter.delete(id)
      else if ((dBase.value?.runners || []).some(r => r.name === name)) { startAfter.delete(id); send('worker.start', name, {}, '', true) }
    }
  })
  // Adding a worker: the values of the engine's fields go into the request next to the engine name
  function addRunner () {
    const host = nrHost.value
    const args: Record<string, any> = { host, engine: nr.engine, concurrency: nr.concurrency, usage_cap: nr.usage_cap }
    for (const f of nrFields.value) if (fieldText(nr.fields[f.key])) args[f.key] = fieldValue(f, nr.fields[f.key])
    const e = send('worker.add', nr.name.trim(), args)
    if (!e) return
    if (nr.start) { if (e.via === 'draft') amend(e.id, { start: true }); else startAfter.set(e.id, nr.name.trim()) }
    Object.assign(nr, { name: '', hostOther: '', hostPick: '', fields: {}, concurrency: 1, usage_cap: { five_hour: 90, seven_day: 95 } })
    stack.value = [{ kind: 'op', key: e.id }]
  }

  // pin_issue is a code written by the engine. The page has a text per code, and shows an unknown code as part of a generic one
  const PIN_ISSUE = {
    'runner-released': 'ui.fleet.pin_issue.runner_released',
    'runner-missing': 'ui.fleet.pin_issue.runner_missing',
    'host-no-runner': 'ui.fleet.pin_issue.host_no_runner',
    'host-missing': 'ui.fleet.pin_issue.host_missing'
  }
  const politeIssue = issue => { const code = String(issue).trim(); return PIN_ISSUE[code] ? t(PIN_ISSUE[code]) : t('ui.fleet.pin_issue.other', { code }) }
  // Items needing attention. key identifies the item for marking it handled (alert.resolve) and includes what it covers (if another task fails after that, a new item appears)
  // When the list would be long, and for conflict copies, the key uses the count and a short hash (FNV-1a) of the names (request fields have a length limit)
  const shortHash = (s: string) => { let h = 0x811c9dc5; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0 } return h.toString(16).padStart(8, '0') }
  const akey = (type, ids = []) => {
    const all = [...ids].sort().join(',')
    return type + (all.length > 200 ? `:${ids.length}:${shortHash(all)}` : all ? ':' + all : '')
  }
  const alertsAll = computed(() => {
    const out = []
    const failed = inState('failed')
    if (failed.length) out.push({ type: 'failed', key: akey('failed', failed.map(x => x.id)), kind: t('ui.fleet.alert.failed.kind'), title: t('ui.fleet.alert.failed.title', { count: failed.length }), text: t('ui.fleet.alert.failed.text'), tasks: failed.map(x => x.id) })
    const stale = inState('running').filter(x => x.stale)
    if (stale.length) out.push({ type: 'stale', key: akey('stale', stale.map(x => x.id)), kind: t('ui.fleet.stale'), title: t('ui.fleet.alert.stale.title', { count: stale.length }), text: t('ui.fleet.alert.stale.text'), tasks: stale.map(x => x.id) })
    const conf = d.value?.conflicts || []
    if (conf.length) out.push({ type: 'conflict', key: `conflict:${conf.length}:${shortHash(conf.join('\n'))}`, kind: t('ui.fleet.alert.conflict.kind'), files: conf, title: t('ui.fleet.alert.conflict.title', { count: conf.length }), text: t('ui.fleet.alert.conflict.text'), tip: t(conf.length > 8 ? 'ui.fleet.alert.conflict.tip_more' : 'ui.fleet.alert.conflict.tip', { files: conf.slice(0, 8).join(t('ui.common.list_sep')) }) })
    const stopped = activeRunners.value.filter(r => !r._pending && runKey(r) === 'stopped' && r.stopped_by !== 'version')
    if (stopped.length && !['done', 'closed'].includes(fleetState.value)) out.push({ type: 'stopped', key: akey('stopped', stopped.map(r => r.name)), kind: t('ui.fleet.alert.stopped.kind'), title: t('ui.fleet.alert.stopped.title', { n: stopped.length }), text: t('ui.fleet.alert.stopped.text'), runners: stopped.map(r => r.name) })
    for (const [state, type] of [['unsupported', 'version_stopped'], ['old', 'version_old']]) {
      const rows = fleetState.value === 'closed' ? [] : activeRunners.value.filter(r => r.tool_version?.state === state)
      if (rows.length) out.push({ type, key: akey(type, rows.map(r => `${r.name}@${r.tool_version.version}`)), kind: t(`ui.fleet.alert.${type}.kind`), title: t(`ui.fleet.alert.${type}.title`, { n: rows.length }), text: t(`ui.fleet.alert.${type}.text`), runners: rows.map(r => r.name) })
    }
    const oldMachines = fleetState.value === 'closed' ? [] : d.value?.old_machines || []
    if (oldMachines.length) out.push({ type: 'version_machines', key: akey('version_machines', oldMachines.map(m => `${m.host}@${m.version}`)), kind: t('ui.fleet.alert.version_machines.kind'), title: t('ui.fleet.alert.version_machines.title', { n: oldMachines.length }), text: t('ui.fleet.alert.version_machines.text'), machines: oldMachines })
    if (fleetState.value === 'idle') out.push({ type: 'idle', key: 'idle', kind: t('ui.fleet.alert.idle.kind'), title: t('ui.fleet.alert.idle.title'), text: (d.value?.runners || []).length ? t('ui.fleet.alert.idle.text') : t('ui.fleet.alert.idle.text_no_workers') })
    const paused = inState('paused')
    const pinIss = tally.value.pinIssue
    if (pinIss.length) out.push({ type: 'pin', key: akey('pin', pinIss.map(x => x.id)), kind: t('ui.fleet.alert.pin.kind'), title: t('ui.fleet.alert.pin.title', { count: pinIss.length }), text: pinIss.length === 1 ? politeIssue(pinIss[0].pin_issue) : t('ui.fleet.alert.pin.text'), tasks: pinIss.map(x => x.id) })
    if (paused.length) out.push({ type: 'paused', key: akey('paused', paused.map(x => x.id)), kind: t('ui.fleet.alert.paused.kind'), title: t('ui.fleet.alert.paused.title', { count: paused.length }), text: t('ui.fleet.alert.paused.text'), tasks: paused.map(x => x.id) })
    return out
  })
  // Handled items (resolved_alerts in the status data, and alert.resolve waiting to be applied) are removed from the list. They can be undone, so there is no confirmation
  const resolved = computed(() => new Set([...(d.value?.resolved_alerts || []), ...ops.value.filter(o => o.kind === 'alert.resolve' && (isOpen(o) || unshown(o))).map(o => o.args?.key)]))
  const alerts = computed(() => alertsAll.value.filter(a => !resolved.value.has(a.key)))
  function resolveAlert (a) {
    send('alert.resolve', '', { key: a.key })
    stack.value = []
  }
  const pAlert = computed(() => top.value?.kind === 'alert' ? alerts.value.find(a => a.key === top.value.key) : null)
  watch(pAlert, a => { if (!a && top.value?.kind === 'alert') back() })
  // Item details: targets, since when, and related history
  const alertInfo = a => {
    const tasks = new Set(a.tasks || []); const runners = a.runners || []
    const what = { failed: ['task.failed'], paused: ['task.paused', 'task.stopped'], stopped: ['worker.stopped'], pin: ['task.pin_changed'], stale: ['task.started'] }[a.type] || []
    const rel = evNew.value.filter(e => tasks.has(e.task) || runners.includes(e.runner))
    const since = rel.findLast(e => what.includes(kindKey(e.what)))?.at || ''
    return { alert: a.key, tasks: a.tasks || [], since, recent: rel.slice(0, 5), taskObjs: (a.tasks || []).map(id => byId.value[id]).filter(Boolean), runnerObjs: runners.map(n => runnerBy.value[n]).filter(Boolean) }
  }
  const pAlertInfo = computed(() => pAlert.value ? alertInfo(pAlert.value) : null)
  // Comment to the agent: sent as a comment request. target is a task ID, a worker name or an attention item key (the agent reads what the comment is about)
  const draft = ref('')
  const taskTarget = x => ({ key: x.id, label: idName(x.id) })
  const runnerTarget = r => ({ key: r.name, label: wname(r.name) })
  const alertTarget = a => ({ key: a.key, label: a.title })
  watch(() => top.value, () => { draft.value = '' })
  function sendComment (target) {
    const text = draft.value.trim(); if (!text) return
    if (send('comment', target.key, {}, text)) draft.value = ''
  }
  const commentsOf = key => ops.value.filter(o => o.kind === 'comment' && o.target === key)
  watch(() => alerts.value.length, (n, o) => { if (o != null && n > o) { alertBump.value = false; requestAnimationFrame(() => { alertBump.value = true; setTimeout(() => { alertBump.value = false }, 900) }) } })

  // Cancel a request that has no reply yet. An unsent request can be sent again
  function cancelOp (o) { cancel(o.id); stack.value = []; say(msg('ui.fleet.toast.cancelled', { name: kindMsg(o.kind) })) }
  const resendAll = () => resend(onFail, onUnreached)
  // Request display: what it is about (target) and what it does (content)
  function opTarget (o) {
    if (o.kind.startsWith('task.') || (o.kind === 'comment' && byId.value[o.target])) return byId.value[o.target] ? { kind: 'task', key: o.target, label: idName(o.target) } : { label: o.target }
    if (o.kind.startsWith('worker.') || (o.kind === 'comment' && runnerBy.value[o.target])) return runnerBy.value[o.target] ? { kind: 'runner', key: o.target, label: wname(o.target) } : { label: o.target }
    if (o.kind === 'alert.resolve' || (o.kind === 'comment' && o.target)) { const a = alertsAll.value.find(x => x.key === (o.args?.key || o.target)); return { label: a ? a.title : t('ui.fleet.target.alert') } }
    return { label: d.value?.job?.title || d.value?.job?.name || '' }
  }
  function opDetail (o) {
    const a = o.args || {}
    if (o.kind === 'task.priority') return t('ui.fleet.detail.priority', { name: prioName(a.priority), value: a.priority })
    if (o.kind === 'task.pin') return t('ui.fleet.detail.pin', { name: pinName(a.runner ? 'w:' + a.runner : a.host ? 'h:' + a.host : '') })
    if (o.kind === 'worker.set') return Object.entries(a).map(([k, v]) => k === 'concurrency' ? t('ui.fleet.detail.concurrency', { value: v }) : k === 'usage_cap' ? t('ui.fleet.detail.cap', { value: capName(v) }) : k === 'label' ? t('ui.fleet.detail.display_name', { value: v }) : t('ui.fleet.detail.other', { name: engineFields(d.value, runnerBy.value[o.target]?.engine).find(f => f.key === k)?.label || k, value: typeof v === 'string' ? v : JSON.stringify(v) })).join(t('ui.common.list_sep'))
    if (o.kind === 'run.set') return a.language ? t('ui.fleet.detail.run_language', { name: languages.value.find(l => l.value === a.language)?.label || a.language }) : t('ui.fleet.detail.run_language_default')
    if (o.kind === 'worker.add') return [a.host, engineLabelOf(d.value, a), t('ui.fleet.detail.concurrency_plain', { value: a.concurrency ?? 1 }), a.usage_cap ? t('ui.fleet.detail.cap', { value: capName(a.usage_cap) }) : ''].filter(Boolean).join(t('ui.common.list_sep'))
    return o.text || ''
  }


  // Cost section: the breakdown is the running totals per machine and worker (cost_usd of runners) and the sum of task costs per stage
  const costHelp = computed(() => (d.value?.runners || []).some(r => !measuresCost(d.value, r.engine)) ? t('ui.fleet.cost.help_unmeasured') : t('ui.fleet.cost.help'))
  const costAvg = computed(() => {
    const c = tally.value.doneCost
    return c.n
      ? { value: usd(c.sum / c.n), note: t('ui.fleet.cost.avg_note_measured', { count: c.n }) }
      : { value: t('ui.fleet.cost.not_entered'), note: t('ui.fleet.cost.avg_note') }
  })
  // Explanation of a cost breakdown item: number of tasks with measured cost, average per task and share of the total
  const costTotal = () => d.value?.cost_usd || tally.value.all.cost
  const costTip = x => {
    const tot = costTotal()
    return t('ui.fleet.cost.tip', { cost: usd(x.cost), count: x.n, each: x.n ? usd(x.cost / x.n) : t('ui.fleet.cost.not_entered'), percent: tot ? Math.round(x.cost / tot * 100) : 0 })
  }
  function showStage (name) { fStage.value = [name]; fState.value = []; fHost.value = []; fRunner.value = []; q.value = ''; stack.value = []; go('tasks') }
  const costHosts = computed(() => {
    const rs = d.value?.runners || []
    const hs = hostNames.value.map(name => {
      const runners = rs.filter(r => r.host === name).sort((a, b) => (a.released ? 1 : 0) - (b.released ? 1 : 0)).map(r => ({ name: r.name, released: r.released, unmeasured: !measuresCost(d.value, r.engine), w: 0, cost: r.cost_usd || 0, n: tally.value.runner.get(r.name)?.costed || 0 }))
      return { name, runners, w: 0, cost: runners.reduce((a, r) => a + (r.unmeasured ? 0 : r.cost), 0), n: tally.value.host.get(name)?.costed || 0 }
    })
    const max = Math.max(0, ...hs.map(h => h.cost)) || 1
    for (const h of hs) {
      h.w = h.cost / max * 100
      for (const r of h.runners) r.w = r.cost / max * 100
    }
    return hs
  })
  const costStages = computed(() => {
    const gs = stageNames.value.map((name, i) => ({ name, w: 0, label: t('ui.fleet.stage_numbered', { n: i + 1, label: stageLabel(name) }), cost: tally.value.stage.get(name)?.cost || 0, n: tally.value.stage.get(name)?.costed || 0 }))
    const max = Math.max(0, ...gs.map(g => g.cost)) || 1
    for (const g of gs) g.w = g.cost / max * 100
    return gs
  })

  const activity = computed(() => (d.value?.events || []).length > 0 || tally.value.started)
  const costMeasured = computed(() => (totals.value.cost_usd || 0) > 0 || tally.value.all.costed > 0)
  const trend = computed(() => buildTrend(d.value, stageNames.value, hostNames.value))
  const jobRows = computed(() => describeJob({ d: d.value, allCols: allCols.value, stageNames: stageNames.value, stageLabel, activeRunners: activeRunners.value, engineLabel }))


  const eventRunnerOptions = computed(() => {
    const m: Record<string, number> = {}
    for (const e of d.value?.events || []) if (e.runner) m[e.runner] = (m[e.runner] || 0) + 1
    return Object.entries(m).map(([r, n]) => ({ value: r, label: wname(r), tag: r, count: n }))
  })
  const eventKindOptions = computed(() => {
    const m = new Map<string, { what: any, n: number }>()
    for (const e of d.value?.events || []) { const k = kindKey(e.what); const g = m.get(k); if (g) g.n++; else m.set(k, { what: e.what, n: 1 }) }
    return [...m].sort((a, b) => b[1].n - a[1].n).map(([value, g]) => ({ value, label: kindLabel(g.what), count: g.n }))
  })
  // Rows that decide the column widths of the task table. Text lengths are remembered per task, so re-measure only when columns, names, stage order or language change
  const widthKey = computed(() => JSON.stringify([lang.value, d.value?.ui_items, cols.value, stageNames.value, (d.value?.runners || []).map(r => [r.name, r.label, r.host])]))
  const pickWide = computed(() => {
    void widthKey.value
    const list = cols.value
    // Cells whose width changes with marks or frames are compared as separate columns per variant
    return widestBy(x => {
      const pin = canPin(x) ? pinKey(x) : null
      const pc = pin != null && pinHost(x)
      const prio = prioKey(prioOf(x))
      return [x.stale ? t('ui.fleet.width.stale', { state: st(x.state).label }) : st(x.state).label, x.origin ? t('ui.fleet.width.rerun', { id: x.id }) : x.id, stageLabel(x.stage), ...list.map(c => cellText(x, c)), ...uiItems.value.task.map(it => uiText(it, uiVal(it, x.id))), ...PRIO.map(o => o.value === prio ? o.label : ''),
        pin == null && x.runner ? wname(x.runner) : '', ...['w', 'h', ''].map(k => pin != null && (pin[1] === ':' ? pin[0] : '') === k ? pinLabel(x) : ''), pc || '', pc ? '' : x.host,
        tr(x.skip || x.step), fmt(x.started), fmt(x.finished), x.cost_usd ? usd(x.cost_usd) : '', x.questions]
    })
  })
  // For rows with an action progress mark, also include, per mark, the one with the longest ID
  const taskWidths = computed(() => {
    const wide = new Set(pickWide.value(rows.value))
    const byMark = {}
    if (marked.value.size) for (const x of rows.value) { const m = marked.value.has(x.id) && markOf(x.id); if (m && !(byMark[m.label]?.id.length >= x.id.length)) byMark[m.label] = x }
    for (const x of Object.values(byMark)) wide.add(x)
    return [...wide]
  })
  // Events in newest-first and oldest-first order, so filtering does not sort again
  const evNew = computed(() => (d.value?.events || []).slice().sort((a, b) => b.ms - a.ms))
  const evOld = computed(() => (d.value?.events || []).slice().sort((a, b) => a.ms - b.ms))
  const evRows = computed(() => {
    const list = eOrder.value === 'asc' ? evOld.value : evNew.value
    if (!eRunner.value.length && !eWhat.value.length) return list
    return list.filter(e => (!eRunner.value.length || eRunner.value.includes(e.runner)) && (!eWhat.value.length || eWhat.value.includes(kindKey(e.what))))
  })
  const pEvent = computed(() => top.value?.kind === 'event' ? top.value.key : null)
  const pOp = computed(() => top.value?.kind === 'op' ? ops.value.find(o => o.id === top.value.key) : null)
  // Previous/next item: counted within the current filter and order
  const pNav = computed(() => {
    const v = top.value
    if (v?.kind === 'event') return { i: evRows.value.indexOf(v.key), n: evRows.value.length }
    if (v?.kind === 'alert') return { i: alerts.value.findIndex(a => a.key === v.key), n: alerts.value.length }
    if (v?.kind === 'op') return { i: ops.value.findIndex(o => o.id === v.key), n: ops.value.length }
    return { i: -1, n: 0 }
  })
  function stepItem (dir) {
    const v = top.value; const j = pNav.value.i + dir
    if (j < 0 || j >= pNav.value.n) return
    const key = v.kind === 'event' ? evRows.value[j] : v.kind === 'alert' ? alerts.value[j].key : ops.value[j].id
    stack.value = [...stack.value.slice(0, -1), { kind: v.kind, key }]
    nextTick(() => document.querySelector('.rowbtn.sel')?.scrollIntoView({ block: 'nearest' }))
  }
  // ---- Where the viewer last was: remembered in the browser on every move and restored on reload ----
  const FILTERS = { fState, fStage, fHost, fRunner, q, eRunner, eWhat, eOrder }
  const last = loadPlace()
  const evId = e => [e.at, e.runner, e.host].join(' ')
  // Panels with input in progress (add, edit settings, confirm) are not remembered; if one is open, remember the panels up to it
  const KEEP_PANELS = ['task', 'runner', 'host', 'state', 'event', 'alert', 'op', 'legend', 'files', 'file']
  const toPanels = (list): Panel[] => {
    const n = list.findIndex(v => !KEEP_PANELS.includes(v.kind))
    return (n < 0 ? list : list.slice(0, n)).map(v => ({ kind: v.kind, key: v.kind === 'event' ? evId(v.key) : v.key }))
  }
  // Reopen a remembered panel from the current status data. null if the target is not there yet
  const fromPanel = (v: Panel) => {
    const found = v.kind === 'task' ? byId.value[v.key] : v.kind === 'runner' ? runnerBy.value[v.key] : v.kind === 'host' ? hosts.value.some(h => h.name === v.key)
      : v.kind === 'alert' ? alerts.value.some(x => x.key === v.key) : v.kind === 'op' ? ops.value.some(o => o.id === v.key) : v.kind === 'state' ? STATES.some(x => x.key === v.key) : ['files', 'file'].includes(v.kind) ? canOpen.value && v.key?.root in ROOT_NAMES && (v.kind === 'files' || !!v.key.path) : v.kind === 'legend'
    if (v.kind === 'event') { const e = (d.value?.events || []).find(x => evId(x) === v.key); return e ? { kind: 'event', key: e } : null }
    return found ? { ...v } : null
  }
  const PLACE_WAIT = 20000   // How long to wait for the status and requests from the DB; after that, give up on panels that could not be opened
  let waiting: Panel[] = last?.panels || []
  let placing = !!last       // Do not overwrite with an intermediate state until restoring is done
  const pane = () => document.querySelector('.pbody')
  function remember () {
    if (placing) return
    savePlace({ run: wanted || sets[cur.value]?.runId || '', tab: tab.value, filters: Object.fromEntries(Object.entries(FILTERS).map(([k, r]) => [k, r.value])), panels: waiting.length ? waiting : toPanels(stack.value), y: pane()?.scrollTop || 0 })
  }
  let soon
  const rememberSoon = () => { clearTimeout(soon); soon = setTimeout(remember, 200) }
  // The vertical position grows gradually until the list height settles, so adjust a few times until reached. Stop if the viewer does something meanwhile
  async function restoreY (y) {
    let moved = false
    const stop = () => { moved = true }
    for (const k of ['wheel', 'touchstart', 'keydown', 'pointerdown']) addEventListener(k, stop, { capture: true, once: true, passive: true })
    for (let i = 0; i < 10 && !moved; i++) {
      await nextTick()
      const el = pane()
      if (el) { el.scrollTop = y; if (Math.abs(el.scrollTop - y) < 2 && i > 1) break }
      await new Promise(resolve => setTimeout(resolve, 60))
    }
    for (const k of ['wheel', 'touchstart', 'keydown', 'pointerdown']) removeEventListener(k, stop, { capture: true })
  }
  if (last) {
    const ready = ref(false)   // The status is in and the filters have been restored
    const stops = []
    const finishPlace = () => { waiting = []; placing = false; clearTimeout(timer); stops.forEach(f => f()); rememberSoon() }
    // If the remembered run has been removed from the registration, do not switch to it even if registered later
    const timer = setTimeout(() => { if (wanted === last.run) wanted = ''; finishPlace() }, PLACE_WAIT)
    // Once the remembered run's status is in, restore filters and position. Do not restore if the viewer has moved to another run or tab first
    const start = async () => {
      if (tab.value !== last.tab || (!wanted && sets[cur.value]?.runId !== last.run)) return finishPlace()
      if (ready.value || wanted || !d.value) return
      for (const [k, r] of Object.entries(FILTERS)) if (typeof last.filters[k] === typeof r.value) r.value = last.filters[k]
      ready.value = true
      await restoreY(last.y)
      placing = false
      if (!waiting.length) finishPlace()
    }
    // Open panels after their task or request has arrived
    const openPanels = () => {
      if (!ready.value || !waiting.length) return
      const list = waiting.map(fromPanel)
      if (list.every(Boolean)) { waiting = []; stack.value = list }
    }
    nextTick(() => {
      stops.push(watch([d, cur, tab], start), watch([ready, d, ops, alerts], openPanels))
      start()
    })
  }
  watch([cur, tab, stack, ...Object.values(FILTERS)], () => { if (stack.value.length && !placing) waiting = []; rememberSoon() }, { deep: false })
  document.addEventListener('scroll', e => { if ((e.target as Element)?.classList?.contains('pbody')) rememberSoon() }, true)
  addEventListener('pagehide', remember)

  return {
    now, send, canOpen, openFolder, openFile, onKey, stickyHeads, sets, cur, d, tab, tabs, shownTab, go, switchTab, pick, stack, top, openFresh, push, back, doConfirm, panelTitle, t: totals, denom, pct, activeRunners,
    barStates, mixTitle, stageNames, stageLabel, stageRows, pAlertInfo, resumeText, runnerDone, runnerRunning, hosts, pHost, controlRunners, setCapW, engineLabel,
    uiItems, uiVal, engIcon, engineOptions, runnerFields, nrFields, nrEngine, erFields, unmeasured, cost, ago, usd, stateOf, idName, taskFiles, cellFiles, cellText, cols, allCols, rows, followers, runnerTasks, runnerEvents, stateTasks, pTask,
    pRunner, alerts, jobRows, trend, costHelp, costAvg, costTip, showStage, costHosts, costStages, fState, fStage, fHost, fRunner, q, showState,
    taskWidths, eRunner, eWhat, eOrder, evRows, pEvent, pOp, pNav, stepItem, toRunnerRow, goAlerts, alertBump, pAlert, politeIssue, resolveAlert, confirmRetry,
    confirmSkip, runnerBy, draft, sendComment, taskTarget, runnerTarget, alertTarget, commentsOf, stateOptions, stageOptions,
    hostOptions, runnerOptions, pinOptions, setOptions, eventRunnerOptions, eventKindOptions, activity, costMeasured, stateCounts, showRunnerTasks,
    ops, fleetState, fleetMeta, startReason, setRun, confirmFleetStop, confirmRunnerStop, runnerMenu, runnerPanelMenu, taskMenu, setPriority, canPin, pinReason,
    er, pEdit, erErr, erDiff, erBad, applyEdit, pinKey, pinLabel, pinHost, setPin, PRIO, prioKey, tq, sendTaskReq, cancelTaskReq,
    setConcurrency, concMax, setAlive, nr, nrErrs, nrBad, nrSeen, nrTried, nrShow, pcOptions, addRunner,
    runLanguage, runLanguageSet, runLanguageOp, setRunLanguage, closed, locked, lockReason, canComment, usageOf, reloadOf, reloadUsage, openOps, askingOps, doneOps, unsent, toCopy, paste, pasteOf, isLate, applyList, runName, cancelOp, resendAll, opsOf, pendingOf, markOf, toast, runnerView, runPhase, fleetPhase, taskNow, fleetMark, isOn, prioOf, canRetry, canRedo, canRerun, confirmRedo, retryLabel, noWorkerRunning, busyOf, drafts, sendAll, confirmDiscard, fleetMenu, opTarget, opDetail, confirmClose
  }
}

export type Fleet = ReturnType<typeof createFleet>
let fleet: Fleet | undefined
let liveSets: DataSet[] = []
export function initFleet (sets: DataSet[]): Fleet {
  liveSets = reactive(sets) as DataSet[]
  fleet = createFleet(liveSets)
  return fleet
}
// Entry point for the status arriving from the DB (called by lib/live.ts)
export const feed: RunFeed = {
  list: (runs, complete) => fleet!.applyList(runs, complete),
  // Copies for checking are not replaced
  apply: (runId, d) => { const s = liveSets.find(x => x.runId === runId && !x.d?.simulated); if (s) s.d = d },
  onShow: show => { watch(() => fleet!.sets[fleet!.cur.value], s => show(s && !s.d?.simulated ? s.runId : ''), { immediate: true }) }
}
export function useFleet (): Fleet {
  if (!fleet) throw new Error('useFleet was called before initFleet')
  return fleet
}
