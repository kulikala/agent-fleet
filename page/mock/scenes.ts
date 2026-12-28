// Test scenes. check.ts runs them in a separate process per group (and imports this file to read the list of scenes).
// On top of the mock server, drive the progress page in headless Chrome and check what it shows from sending a request until the display updates.
// Each scene checks that the display moves in order (right after the click, accepted, applied, display updated), that afterwards
// no spinner, disabled button, placeholder row or notice remains, that no row appears twice, and that the display matches the status in the DB.
//
// A scene is written as scene(group, name, preconditions, body). A precondition is a key of PREPARE that brings the ledger to that state before the scene (nothing is done if it is already there).
// Values that depend on the result of an earlier scene go into the preconditions. With them, a scene also runs when it is the only one selected
import { mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright-core'
import type { Browser, BrowserContext, Locator, Page, Request, Route } from 'playwright-core'
import { PSEUDO, pseudo, shippedPack, startMock, unpack } from './server.ts'
import type { Extra, Mock } from './server.ts'

// JSON written by the tool: the status, its tasks and runners, requests and replies
type Json = any

// The preconditions of a scene: the keys of PREPARE, and fullToast (keep the length of notices)
export interface Need {
  prio?: Record<string, number>
  written?: boolean
  skipped?: string[]
  running?: boolean
  ended?: boolean
  done?: boolean
  gamma?: string
  betaStopped?: boolean
  second?: boolean
  fullToast?: boolean
}
export interface Result {
  name: string
  ok: boolean
  problems: string[]
  seq: string[]
  prepared?: number
  ms?: number
  spent?: Record<string, number>
}
export interface Scene { group: string, name: string, need: Need, fn: (r: Result) => Promise<void> }

// What ui() reads from the page
interface TaskRow { chip: string, pend: string, inert: boolean, prio: string, pin: string, dup?: boolean }
interface RunnerRow { label: string, chip: string, pend: string, inert: boolean, btn: string, cap5: string, cap7: string, dup?: boolean }
interface Ui {
  tasks: Record<string, TaskRow>
  runners: Record<string, RunnerRow>
  cards: number[][]
  cut: string[]
  fleet: string
  hero: string
  heroBtn: string
  toast: string
  openCount: string
  spinners: number
  banner: string
  side: string
  alerts: string
}
type Probe = (u: Ui) => string | Promise<string>
interface Seen { t: number, v: string }
interface Flow {
  tab?: string
  act: () => Promise<unknown>
  probe: Probe
  expect: string[]
  final: (v: string) => boolean
  shotAt?: string[]
  timeout?: number
  allowInert?: boolean
}

// ---- UI texts ----
// Scenes take every UI text of the page from the shipped English pack by key, so that they hold whatever wording it has
let enPack: Record<string, string> | undefined
// The text of a key, with `<key>.one` for a count of 1 and the placeholders filled from args. An unknown key is an error
function U (key: string, args: Record<string, string | number> = {}): string {
  const pack = enPack ||= shippedPack('en')
  const text = (args.count === 1 ? pack[key + '.one'] : undefined) ?? pack[key]
  if (text === undefined) throw new Error('no such UI text: ' + key)
  return text.replace(/\{([A-Za-z0-9_]+)\}/g, (m, n) => (n in args ? String(args[n]) : n === 'app' ? pack['ui.app.name'] : m))
}
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
// The text of a key as a pattern. A placeholder named in args takes that pattern, any other matches anything
const UR = (key: string, args: Record<string, string> = {}) => U(key).split(/\{([A-Za-z0-9_]+)\}/).map((part, i) => (i % 2 ? args[part] ?? '.*' : esc(part))).join('')
// Matches any one of the texts
const UX = (...keys: string[]) => new RegExp(keys.map(k => UR(k)).join('|'))
// Whether a progress mark says the request is sent (waiting for pickup, sent by a viewer, or without a response)
const sentMark = (pend: string) => ['ui.fleet.mark.wait', 'ui.fleet.mark.sent', 'ui.fleet.mark.late'].some(k => pend.includes(U(k)))

export const scenes: Scene[] = []
// The shared folder in the mock server's sandbox (it holds def/, in/ and out/), and how places in it are written
const SHARED = 'shared'
const PLACE = SHARED + ':'
const scene = (group: string, name: string, need: Need, fn: Scene['fn']) => scenes.push({ group, name, need, fn })

// ---- State of the run (set up by start in the group process) ----
const DIR = process.env.AGENT_FLEET_MOCK_GROUP_DIR || ''    // test folder of this group
const SHOTS = process.env.AGENT_FLEET_MOCK_SHOTS || ''      // folder for screenshots
const allShots = process.env.AGENT_FLEET_MOCK_ALL_SHOTS === '1'   // also capture intermediate screens. Without it, failed scenes are still captured
let mock!: Mock, browser!: Browser, context!: BrowserContext, page!: Page
let second = ''          // ID of the second run
const pageErrors: string[] = []
// Wait times matched to page interaction. Production-like lengths only prolong the pending displays, so keep them as short as still distinguishable
const PACE = {
  delays: { pickup: 600, step: 400, agent: 800, status: 150 },
  tendEvery: 1500,
  env: { AGENT_FLEET_PAGE_WAIT: '1' }
}

// Breakdown of the time spent (milliseconds)
const spent: Record<string, number> = {}
const spend = (kind: string, ms: number) => { spent[kind] = (spent[kind] || 0) + ms }
const timed = (o: any, kind: string, names: string[]) => { for (const n of names) { const f = o[n].bind(o); o[n] = async (...a: unknown[]) => { const t = Date.now(); try { return await f(...a) } finally { spend(kind, Date.now() - t) } } } }
const pause = (ms: number) => new Promise<unknown>(resolve => setTimeout(resolve, ms))
const sleep = (ms: number) => { spend('fixed wait', ms); return pause(ms) }
// Wait until test is true. Returns whether it became true in time (if not, the checks that follow report it)
async function until (test: () => unknown, timeout = 8000, every = 60) {
  const t = Date.now()
  try {
    while (!await test()) { if (Date.now() - t > timeout) return false; await pause(every) }
    return true
  } finally { spend('condition wait', Date.now() - t) }
}
// Wait until the page has painted
const frame = (p = page) => p.evaluate(() => new Promise<unknown>(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
const opened = async () => { await page.locator('aside .side-body').first().waitFor({ timeout: 10000 }); await sleep(100) }

let shotNo = 0
const take = async (name: string, p = page) => { await p.screenshot({ path: join(SHOTS, `${process.env.AGENT_FLEET_MOCK_GROUP}-${String(++shotNo).padStart(2, '0')}-${name.replace(/[/:]/g, '-')}.png`) }) }
const shot = async (name: string, p?: Page) => { if (allShots) await take(name, p) }

// ---- Reading the page ----
const T = (s: string | null | undefined) => (s || '').replace(/\s+/g, ' ').trim()
async function ui (): Promise<Ui> {
  return page.evaluate(() => {
    const T = (s: string | null | undefined) => (s || '').replace(/\s+/g, ' ').trim()
    const tasks: Record<string, TaskRow> = {}
    for (const tr of document.querySelectorAll<HTMLTableRowElement>('tbody tr.rowbtn')) {
      const id = tr.querySelector('td.pin1')?.childNodes[0]?.textContent?.trim()
      if (!id) continue
      if (tasks[id]) tasks[id].dup = true
      else tasks[id] = { chip: T(tr.querySelector<HTMLElement>('td.pin0')?.innerText), pend: T(tr.querySelector<HTMLElement>('td.pin1 .pend')?.innerText), inert: tr.inert, prio: T(tr.querySelectorAll<HTMLElement>('.cellbtn')[0]?.innerText), pin: T(tr.querySelectorAll('td')[4]?.innerText) }
    }
    const runners: Record<string, RunnerRow> = {}
    for (const tr of document.querySelectorAll<HTMLTableRowElement>('tr[id^="row-"]')) {
      const name = tr.id.slice(4)
      if (runners[name]) runners[name].dup = true
      const tds = tr.querySelectorAll('td')
      const btn = tds[4]?.querySelector('button')
      runners[name] = { label: T(tds[0]?.innerText), chip: T(tds[1]?.querySelector<HTMLElement>('.chip')?.innerText), pend: T(tds[1]?.querySelector<HTMLElement>('.pend')?.innerText), inert: tr.inert, btn: btn ? T(btn.innerText) + (btn.disabled ? '[disabled]' : '') : '', cap5: T(tds[6]?.innerText), cap7: T(tds[7]?.innerText) }
    }
    const cards = [...document.querySelectorAll('.wcards')].map(g => [...g.querySelectorAll<HTMLElement>('.wcard')].map(c => c.offsetHeight))
    // Card name rows where the name is squeezed and truncated
    const cut = [...document.querySelectorAll<HTMLElement>('.wcard .wtop')].filter(t => { const n = t.firstElementChild; return n && n.scrollWidth > n.clientWidth + 1 }).map(t => T(t.innerText))
    const hero = document.querySelector<HTMLElement>('.fleet-hero')
    return {
      tasks, runners, cards, cut,
      fleet: T(document.querySelector<HTMLElement>('.fchip')?.innerText),
      hero: hero ? T(hero.innerText) : '',
      heroBtn: hero ? T([...hero.querySelectorAll<HTMLElement>('button.big')].map(b => b.innerText + (b.getAttribute('aria-disabled') === 'true' ? '[disabled]' : '')).join('|')) : '',
      toast: T(document.querySelector<HTMLElement>('.toast')?.innerText),
      openCount: T(document.querySelector<HTMLElement>('.tcnt')?.innerText),
      spinners: document.querySelectorAll('main .pend-wait, main .pend-taken').length,
      banner: T([...document.querySelectorAll<HTMLElement>('.banner')].map(b => b.innerText).join(' / ')),
      side: T(document.querySelector<HTMLElement>('aside .side-body')?.innerText).slice(0, 400),
      alerts: T(document.querySelector<HTMLElement>('.falert')?.innerText)
    }
  })
}
const go = async (tab: string) => { await page.click('#tab-' + tab); await page.waitForSelector(`#tab-${tab}[aria-selected=true]`); await frame() }
const taskRow = (id: string) => page.locator('tbody tr.rowbtn').filter({ has: page.locator('td.pin1', { hasText: new RegExp('^' + id + '(\\s|$)') }) })
const runnerRow = (name: string) => page.locator(`#row-${name}`)
// Scroll into view before clicking and wait for the scroll events to finish (dropdown lists close on scroll)
async function tap (loc: Locator) { await loc.scrollIntoViewIfNeeded(); await frame(); await loc.click() }
async function pick (text: string) { await page.locator('.dd-list [role=option]', { hasText: text }).first().click() }
async function menu (row: Locator, item: string) { await tap(row.locator('button.more')); await page.locator('.dd-list [role=menuitem]', { hasText: item }).click() }
async function confirmPanel () { await page.locator('aside .pfoot button.danger').click() }

// ---- From the status the page reads (the part assets the reference points to), derive what the page should show ----
const TASK_LABEL: Record<string, string> = Object.fromEntries(['done', 'running', 'paused', 'failed', 'pending', 'blocked', 'skipped'].map(k => [k, U(`ui.state.${k}.label`)]))
const RUN_LABEL: Record<string, string> = Object.fromEntries(['alive', 'starting', 'standby', 'stopped', 'idle', 'released'].map(k => [k, U(`ui.worker_state.${k}.label`)]))
function runKey (r: Json) {
  if (r.released) return 'released'
  if (r.stopped === true) return 'stopped'
  if (r.stopped === false) return r.alive ? (r.hold ? 'waiting' : 'alive') : r.standby ? 'standby' : 'starting'
  return r.alive ? 'alive' : 'idle'
}
function dbState (): { sum: Json, tasks: Record<string, Json>, runners: Record<string, Json>, replies: Record<string, Json> } {
  const sum = mock.status() || {}
  const tasks = Object.fromEntries((sum.tasks || []).map((t: Json) => [t.id, t]))
  const runners = Object.fromEntries((sum.runners || []).map((r: Json) => [r.name, r]))
  return { sum, tasks, runners, replies: mock.db.get('status/' + mock.owner)?.data || {} }
}

// ---- Checks ----
// Watch the display and record every change. Ends when `until` holds, the mock session is idle and all requests in the DB are closed
// Truncated card names and unequal card heights seen while watching (likely while a pending display is shown)
const cutSeen = new Set<string>()
async function watch (probe: Probe, until: (v: string) => unknown, { timeout = 90000, shotAt = [] as string[], name = '', quick = false } = {}) {
  const seq: Seen[] = []
  const shotDone = new Set<string>()
  const begun = Date.now()
  const end = Date.now() + timeout
  let last: string | null = null
  while (Date.now() < end) {
    let v: string
    try { const u = await ui(); for (const c of u.cut) cutSeen.add(c); for (const g of u.cards) if (new Set(g).size > 1) cutSeen.add('height ' + g.join(', ')); v = await probe(u) } catch (e) { v = 'ERR ' + (e as Error).message }
    if (v !== last) {
      seq.push({ t: Date.now(), v }); last = v
      for (const s of shotAt) if (!shotDone.has(s) && String(v).includes(s)) { shotDone.add(s); await shot(`${name}-${s.replace(/[()|\s/:,]/g, '')}`) }
    }
    if (until(v) && quick) break   // look at the display while requests are still open
    if (until(v) && !mock.openOps().length && mock.quiet()) break
    await pause(80)
  }
  spend('display change wait', Date.now() - begun)
  return seq
}
const opsText = () => page.locator('main').innerText()
const pasted = () => page.locator('textarea.paste').first().inputValue()
// Appearance of a new display: no horizontal overflow at widths 1400 and 390. With --shots, also capture light and dark
// at: the element to show. Changing the width moves it, so scroll to it before capturing
async function looks (name: string, at = '', p = page) {
  const size = p.viewportSize()!
  for (const width of [1400, 390]) {
    await p.setViewportSize({ width, height: 900 })
    await frame(p)
    for (const colorScheme of allShots ? ['light', 'dark'] as const : []) {
      await p.emulateMedia({ colorScheme })
      await sleep(250)
      if (at) await p.locator(at).first().scrollIntoViewIfNeeded()
      await shot(`${name}-${width}-${colorScheme}`, p)
    }
    const over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    if (over > 1) pageErrors.push(`${name}: overflows horizontally by ${over}px at width ${width}`)
  }
  await p.setViewportSize(size)
  await p.emulateMedia({ colorScheme: 'light' })
  await frame(p)
}
// IDs of the assets fully loaded since the page was opened
const blobs = new WeakMap<Page, Set<string>>()
function track (p: Page) {
  blobs.set(p, new Set())
  p.on('request', q => { if (q.isNavigationRequest()) blobs.set(p, new Set()) })
  p.on('requestfinished', q => { if (q.url().includes('/_blob/')) blobs.get(p)!.add(q.url().split('/').pop()!) })
}
// Whether the page has loaded and shown every part the DB references point to (folder listing parts are loaded when the panel opens, so they are not counted)
async function synced (p = page, timeout = 15000) {
  if (!mock.config.db || mock.core.config.artifact === false) return void await sleep(500)
  await until(async () => {
    const got = blobs.get(p)!
    return mock.db.list('runs').some((d: Json) => Object.entries<string>(d.data.parts || {}).every(([k, id]) => k[0] === 'f' || got.has(id)))
  }, timeout)
  await frame(p)
}
const ready = async (p = page) => { await p.waitForSelector('.topbar', { timeout: 30000 }); await synced(p) }
const reload = async (p = page) => { await p.reload(); await ready(p) }
const visit = async (tab: string) => { await page.goto('about:blank'); await page.goto(mock.url + '#' + tab); await ready() }
// Expected sequence: each entry of `expect` must appear somewhere in seq, in that order (partial match is enough)
function inOrder (seq: Seen[], expect: string[]) {
  let i = 0
  for (const s of seq) if (i < expect.length && String(s.v).includes(expect[i])) i++
  return i === expect.length ? '' : `"${expect[i]}" does not appear in order`
}
// Check after finishing: settle into a state with no spinner, pending count, notice, placeholder row, duplicate row, card height difference or mismatch with the DB.
// Wait until it settles, and if it does not in time return the problems that remain. That it stays settled is checked twice in a row and at the end of the group
async function settled ({ allowInert = false, timeout = 9000 } = {}) {
  let left: string[] = []
  let calm = 0
  await until(async () => {
    left = await leftovers(allowInert)
    calm = left.length || mock.openOps().length || !mock.quiet() ? 0 : calm + 1
    return calm > 1
  }, timeout, 250)
  const problems = left
  if (cutSeen.size) problems.push('card names truncated or heights uneven while pending: ' + [...cutSeen].join(' / '))
  cutSeen.clear()
  if (pageErrors.length) problems.push('page errors: ' + pageErrors.splice(0).join(' / '))
  return problems
}
async function leftovers (allowInert: boolean) {
  const problems: string[] = []
  const u = await ui()
  if (u.spinners) problems.push(`${u.spinners} sent or accepted marks remain`)
  if (u.openCount) problems.push(`pending request count ${u.openCount} remains`)
  if (u.toast) problems.push(`a notice remains: ${u.toast}`)
  if (UX('ui.control_tab.starting', 'ui.control_tab.stopping').test(u.heroBtn) && !UX('ui.fleet.state.starting', 'ui.fleet.state.stopping').test(u.fleet)) problems.push('the Fleet button is still in progress: ' + u.heroBtn)
  for (const [id, x] of Object.entries(u.tasks)) {
    if (x.dup) problems.push(`task ${id} has two rows`)
    if (x.inert && !allowInert) problems.push(`task ${id} is still a placeholder row (cannot be operated)`)
    if (UX('ui.fleet.task_now.skip', 'ui.fleet.task_now.adding', 'ui.fleet.task_now.unskip', 'ui.fleet.task_now.retry').test(x.chip)) problems.push(`task ${id} is still in a temporary state: ${x.chip}`)
  }
  for (const [n, r] of Object.entries(u.runners)) {
    if (r.dup) problems.push(`worker ${n} has two rows`)
    if (r.inert && !allowInert) problems.push(`worker ${n} is still a placeholder row`)
    if (/\[disabled\]/.test(r.btn) && UX('ui.control_tab.starting', 'ui.control_tab.stopping', 'ui.worker_state.adding.label').test(r.btn)) problems.push(`the button of worker ${n} is still in progress: ${r.btn}`)
  }
  for (const c of u.cut) cutSeen.add(c)
  for (const g of u.cards) if (new Set(g).size > 1) problems.push(`worker cards differ in height: ${g.join(', ')}`)
  const s = dbState()
  if (Object.keys(u.tasks).length) {
    for (const [id, t] of Object.entries(s.tasks)) {
      const x = u.tasks[id]
      if (!x) { problems.push(`task ${id} in the DB is missing from the table`); continue }
      if (!x.chip.startsWith(TASK_LABEL[t.state])) problems.push(`task ${id}: the table shows "${x.chip}", the DB has ${t.state}`)
    }
    for (const id of Object.keys(u.tasks)) if (!s.tasks[id]) problems.push(`task ${id} in the table is not in the DB`)
  }
  if (Object.keys(u.runners).length) {
    for (const [n, r] of Object.entries(s.runners)) {
      const x = u.runners[n]
      if (!x) { problems.push(`worker ${n} in the DB is missing from the table`); continue }
      const k = runKey(r)
      if (k !== 'waiting' && !x.chip.startsWith(RUN_LABEL[k])) problems.push(`worker ${n}: the table shows "${x.chip}", the DB has ${k}`)
    }
    for (const n of Object.keys(u.runners)) if (!s.runners[n]) problems.push(`worker ${n} in the table is not in the DB`)
  }
  return problems
}

// The pattern for checking one operation: watch probe right after act; the values must appear in the order of expect and settle satisfying final
async function flow (r: Result, { tab, act, probe, expect, final, shotAt, timeout, allowInert }: Flow) {
  if (tab) await go(tab)
  await act()
  const seq = await watch(probe, v => final(v), { timeout, shotAt: shotAt || expect, name: r.name })
  r.seq = seq.map(s => s.v)
  const miss = inOrder(seq, expect)
  if (miss) r.problems.push(miss + ': ' + r.seq.join(' → '))
  if (!final(seq.at(-1)?.v!)) {
    const s = dbState()
    const last = Object.values(s.replies).sort((a, b) => (a.at < b.at ? 1 : -1))[0] || {}
    r.problems.push('the last display does not match: ' + seq.at(-1)?.v + ` (DB: status generated ${s.sum.generated}, last request ${last.kind} ${last.state} closed at ${last.closed_at})`)
  }
  r.problems.push(...await settled({ allowInert }))
}
const taskProbe = (id: string) => (u: Ui) => { const x = u.tasks[id]; return x ? `${x.chip}|${x.pend}|${x.prio}${x.inert ? '|provisional' : ''}` : 'none' }
const runnerProbe = (n: string) => (u: Ui) => { const x = u.runners[n]; return x ? `${x.chip}|${x.pend}|${x.btn}${x.inert ? '|provisional' : ''}` : 'none' }

// ---- Preconditions of scenes ----
// Options for calling the tool as the other machine, pc-far
const farEnv = () => mock.far
// The text the page shows for a value the tool wrote: a plain text as it is, a message object ({t, a}) through the
// language packs of the status. The checks compare with this, so they hold whatever wording the packs have
function rendered (value: Json, code = 'en'): string {
  if (value == null) return ''
  if (typeof value !== 'object') return String(value)
  const packs = mock.status().i18n.packs
  const find = (k: string): string | undefined => packs[code]?.messages[k] ?? packs.en.messages[k]
  const text = (value.a?.count === 1 && find(value.t + '.one')) || find(value.t) || value.t
  return text.replace(/\{([A-Za-z0-9_]+)\}/g, (m: string, n: string) => (n in (value.a || {}) ? rendered(value.a[n], code) : m))
}
// The reply the tool wrote to a request of a viewer
const replyTo = (viewer: string, test: (o: Json) => unknown) => Object.entries<Json>(mock.db.get('status/' + viewer)?.data || {}).map(([id, o]): Json => ({ id, ...o })).find(test)
// After a change of the machine's settings: wait until the status the page reads satisfies test. The tool sends such a
// change along with its next write, so the session is poked meanwhile, as it is when a person uses the page
async function configured (test: (d: Json) => unknown, what: string) {
  let last = 0
  const ok = await until(async () => {
    const d = mock.status()
    if (d && test(d)) return true
    if (Date.now() - last > 1500) { last = Date.now(); await mock.cli('page', 'poke', '--slug', mock.slug).catch(() => {}) }
    return false
  }, 60000, 150)
  if (!ok) throw new Error('scene preconditions not met: ' + what)
  await synced(); await sleep(150)
}
// Put values over the parts the tool uploads (see `extra` of server.ts), or take them away again with undefined
function overlay (patch: Extra) {
  for (const [k, v] of Object.entries(patch)) { if (v === undefined) delete mock.extra[k as keyof Extra]; else (mock.extra as Json)[k] = v }
  mock.republish()
}
const priorityOf = (id: string): number => mock.status().tasks.find((t: Json) => t.id === id)?.priority || 0
const op = (...a: string[]) => mock.cli('op', mock.run, ...a)
const ENDED = ['done', 'failed', 'skipped']
const showing = async (test: (d: Json) => unknown, what: string) => { if (!await until(() => { const d = mock.status(); return d && test(d) }, 60000, 100)) throw new Error('scene preconditions not met: ' + what) }
const runnerIs = (name: string, keys: string[]) => (d: Json) => { const x = d.runners.find((y: Json) => y.name === name); return !!x && keys.includes(runKey(x)) }
async function showSecond () {
  await page.waitForSelector('#run-menu')
  await page.locator('#run-menu').selectOption({ label: 'Second run' })
  await until(async () => /Second run/.test(await page.locator('.ttl').innerText()) && page.url().includes('@' + second))
  await synced()
}
const PREPARE = {
  // Task priority
  async prio (want: Record<string, number>): Promise<void> {
    for (const [id, n] of Object.entries(want)) if (priorityOf(id) !== n) await op('task.priority', id, 'priority=' + n)
    await showing(() => Object.entries(want).every(([id, n]) => priorityOf(id) === n), 'priority')
  },
  // The page has written a request before, so the requests document exists
  async written (): Promise<void> { mock.db.apply([{ op: 'merge', path: 'requests/' + mock.owner, data: { 'op-cleared-0000': null } }]) },
  // Tasks that are skipped
  async skipped (ids: string[]): Promise<void> {
    const is = (id: string) => mock.status().tasks.find((t: Json) => t.id === id).state === 'skipped'
    for (const id of ids) if (!is(id)) await op('task.skip', id)
    await showing(() => ids.every(is), 'skipped')
  },
  // The Fleet has been started
  async running (): Promise<void> {
    if (mock.status().fleet !== 'running') await op('fleet.start')
    await showing(d => d.fleet === 'running', 'Fleet start')
  },
  // All tasks have finished (ng-01 is stopped)
  async ended (): Promise<void> {
    if (mock.status().tasks.every((t: Json) => ENDED.includes(t.state))) return
    await PREPARE.running()
    await showing(d => d.tasks.every((t: Json) => ENDED.includes(t.state)), 'tasks finishing')
  },
  async done (): Promise<void> {
    if (mock.status().tasks.find((t: Json) => t.id === 'ok-01').state === 'done') return
    await PREPARE.running()
    await showing(d => d.tasks.find((t: Json) => t.id === 'ok-01').state === 'done', 'ok-01 done')
  },
  // State of the added worker w-gamma
  async gamma (state: string): Promise<void> {
    if (!mock.status().runners.some((r: Json) => r.name === 'w-gamma')) await op('worker.add', 'w-gamma', 'host=pc-mock', 'engine=shell')
    await showing(d => d.runners.some((r: Json) => r.name === 'w-gamma'), 'adding w-gamma')
    const released = () => !!mock.status().runners.find((r: Json) => r.name === 'w-gamma').released
    if (released() !== (state === 'released')) await op(state === 'released' ? 'worker.release' : 'worker.unrelease', 'w-gamma')
    await showing(() => released() === (state === 'released'), 'state of w-gamma')
  },
  async betaStopped (): Promise<void> {
    if (!runnerIs('w-beta', ['stopped'])(mock.status())) await op('worker.stop', 'w-beta')
    await showing(runnerIs('w-beta', ['stopped']), 'w-beta stopping')
  },
  // The second run is registered and shown
  async second (): Promise<void> {
    if (!second) {
      second = await mock.startSecond()
      await mock.cli('page', 'set', '--slug', mock.slug, '--add', second)
    }
    if (!page.url().includes('@' + second)) await showSecond()
  }
}

// Put the settings and the page left by a failed scene back to the initial state
async function restore () {
  const c = mock.config
  Object.assign(c.delays, PACE.delays)
  for (const k of ['reject', 'fail', 'agentFail', 'opsConflict', 'statusConflict'] as const) c.faults[k] = 0
  Object.assign(c, { wake: 'available', status: true, tend: true, updater: true, waits: {}, db: true, question: '', statusSkew: 0, pauseAt: [], viewer: { id: mock.owner, isOwner: true, canEdit: true, level: 'interact', can: { 'data.write': true } } })
  mock.core.config.artifact = true
  await fetch(mock.url + '__mock/resume', { method: 'POST' })
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.emulateMedia({ colorScheme: 'light' })
  mock.wakeSession('cleanup of the previous scene')
  await until(() => !mock.openOps().length && mock.quiet(), 20000)
  await page.evaluate(() => localStorage.clear())
  await visit('overview')
  pageErrors.splice(0); cutSeen.clear()
}

// ================= Scenes =================

scene('requests', 'task.priority: set priority to High', { fullToast: true }, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high')) },
  probe: taskProbe('ok-05'),
  expect: [U('ui.fleet.mark.wait'), U('ui.fleet.priority.high')],
  final: v => v === U('ui.state.pending.label') + '||' + U('ui.fleet.priority.high')
}))

scene('requests', 'task.pin: assign a worker', {}, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await taskRow('ok-04').locator('.cellbtn').nth(1).click(); await page.locator('.dd-list [role=option]', { hasText: 'Mock B' }).first().click() },
  probe: u => { const x = u.tasks['ok-04']; return `${x.pend}|${x.pin}` },
  expect: [U('ui.fleet.mark.wait')],
  final: v => v.startsWith('|') && v.includes('Mock B')
}))

scene('requests', 'task.skip: skip a task', {}, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await menu(taskRow('ok-03'), U('ui.fleet.menu.skip')); await confirmPanel() },
  probe: taskProbe('ok-03'),
  expect: [U('ui.fleet.task_now.skip'), U('ui.state.skipped.label') + '|'],
  final: v => v.startsWith(U('ui.state.skipped.label') + '||')
}))

scene('requests', 'task.unskip: include a task again', { skipped: ['ok-03'] }, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await menu(taskRow('ok-03'), U('ui.fleet.menu.unskip')) },
  probe: taskProbe('ok-03'),
  expect: [U('ui.fleet.task_now.unskip'), U('ui.state.pending.label')],
  final: v => v.startsWith(U('ui.state.pending.label') + '||')
}))

scene('requests', 'worker.set: change the usage cap', {}, async r => flow(r, {
  tab: 'control',
  act: async () => { await tap(runnerRow('w-alpha').locator('td').nth(6).locator('button')); await pick(U('ui.common.percent', { value: 80 })) },
  probe: u => { const x = u.runners['w-alpha']; return `${x.pend}|${x.cap5}` },
  expect: ['ui.fleet.mark.wait', 'ui.fleet.mark.applied'].map(k => U(k) + '|' + U('ui.common.percent', { value: 80 })),
  final: v => v === '|' + U('ui.common.percent', { value: 80 })
}))

scene('requests', 'worker.set: change the display name', {}, async r => flow(r, {
  tab: 'control',
  act: async () => {
    await menu(runnerRow('w-beta'), U('ui.fleet.menu.edit_worker'))
    await page.locator('aside input.field').fill('Mock B2')
    await page.locator('aside button', { hasText: new RegExp('^\\s*' + UR('ui.edit_worker.apply') + '\\s*$') }).click()
  },
  probe: u => { const x = u.runners['w-beta']; return `${x.pend}|${x.label}` },
  expect: [U('ui.fleet.mark.wait'), U('ui.fleet.mark.applied')],
  final: v => v === '|Mock B2'
}))

scene('workers', 'worker.add: add a worker (placeholder row)', {}, async r => {
  await go('control')
  await page.locator('.cbar button', { hasText: U('ui.control_tab.add_worker') }).click()
  await page.locator('aside input.field').first().fill('w-gamma')
  await page.locator('aside .dd button').first().click(); await pick('pc-mock')
  await page.locator('aside .dd button').nth(1).click(); await pick(rendered(shellEngine().label))
  // Without the start choice the worker is added and left as it is: the tool starts it only on a start request
  await page.locator('#start-field input').uncheck()
  if (!T(await page.locator('#start-field').innerText()).includes(U('ui.add_worker.start_later_note'))) r.problems.push('the form does not say that the worker stays not started: ' + await page.locator('#start-field').innerText())
  const before = await ui()
  await flow(r, {
    act: async () => { await page.locator('aside .pfoot button.primary').click() },
    // The placeholder row must not change the Fleet state or the number of items to check
    probe: u => runnerProbe('w-gamma')(u) + (u.fleet !== before.fleet || u.alerts !== before.alerts ? `|Fleet or alerts changed: ${u.fleet} ${u.alerts}` : ''),
    expect: [U('ui.worker_state.adding.label'), U('ui.worker_state.idle.label')],
    final: v => v.startsWith(U('ui.worker_state.idle.label') + '||'),
    shotAt: [U('ui.worker_state.adding.label') + '|' + U('ui.fleet.mark.wait'), U('ui.fleet.mark.applied')]
  })
  if (r.seq.some(v => v.includes('Fleet or alerts changed'))) r.problems.push('the placeholder row changed the Fleet state or the number of items to check: ' + r.seq.join(' → '))
})

scene('workers', 'worker.release: retire a worker', { gamma: 'idle' }, async r => flow(r, {
  tab: 'control',
  act: async () => { await menu(runnerRow('w-gamma'), U('ui.fleet.menu.retire')); await confirmPanel() },
  probe: runnerProbe('w-gamma'),
  expect: [U('ui.worker_state.releasing.label'), U('ui.worker_state.released.label')],
  final: v => v.startsWith(U('ui.worker_state.released.label') + '||')
}))

scene('workers', 'worker.unrelease: restore a retired worker', { gamma: 'released' }, async r => flow(r, {
  tab: 'control',
  act: async () => { await menu(runnerRow('w-gamma'), U('ui.fleet.menu.restore')) },
  probe: runnerProbe('w-gamma'),
  expect: [U('ui.fleet.mark.wait'), U('ui.fleet.mark.applied'), U('ui.worker_state.idle.label')],
  final: v => v.startsWith(U('ui.worker_state.idle.label') + '||')
}))

scene('fleet', 'fleet.start: start the Fleet', {}, async r => flow(r, {
  tab: 'control',
  act: async () => { await page.locator('.fleet-hero button', { hasText: U('ui.control_tab.fleet_start') }).click() },
  probe: u => `${u.fleet}|${u.heroBtn}|${sentMark(u.hero) ? 'sent' : u.hero.includes(U('ui.fleet.mark.applied')) ? 'applied' : ''}`,
  expect: [U('ui.fleet.state.starting') + '|' + U('ui.control_tab.starting') + '[disabled]|sent', 'applied', U('ui.fleet.state.running')],
  final: v => UX('ui.fleet.state.running', 'ui.fleet.state.partial', 'ui.fleet.state.done').test(v) && v.includes(U('ui.control_tab.fleet_stop'))
}))

scene('fleet', 'tasks: run to the end (ng-01 stops)', { running: true }, async r => {
  await go('tasks')
  const seq = await watch(u => Object.values(u.tasks).map(x => x.chip.slice(0, 3)).join(','), () => {
    const s = dbState()
    return Object.values(s.tasks).every(t => ['done', 'failed', 'skipped'].includes(t.state))
  }, { timeout: 120000, name: r.name })
  r.seq = seq.map(s => s.v)
  const s = dbState()
  if (s.tasks['ng-01']?.state !== 'failed') r.problems.push('ng-01 does not stop: ' + s.tasks['ng-01']?.state)
  await shot('tasks finished')
  r.problems.push(...await settled())
})

scene('fleet', 'worker.stop: stop a worker', { ended: true }, async r => {
  await flow(r, {
    tab: 'control',
    act: async () => { await tap(runnerRow('w-beta').locator('td').nth(4).locator('button')); await confirmPanel() },
    probe: runnerProbe('w-beta'),
    expect: [U('ui.worker_state.stopping.label'), U('ui.worker_state.stopped_own.label')],
    final: v => v.startsWith(U('ui.worker_state.stopped_own.label') + '||')
  })
  // The chip of a worker stopped on its own is the longest state chip. In each language it stays on one line, is not cut,
  // stays inside the top row of its card and inside its table cell, and does not push the page sideways, from the
  // narrowest screen to a desktop one
  const size = page.viewportSize()!
  for (const code of ['en', 'ja']) {
    await setLanguage(code)
    const label = shippedPack(code)['ui.worker_state.stopped_own.label']
    for (const width of [320, 390, 1440]) {
      await page.setViewportSize({ width, height: 900 }); await frame()
      const found = await page.evaluate(label => {
        const chips = [...document.querySelectorAll<HTMLElement>('main .chip')].filter(c => c.offsetParent && c.innerText.trim() === label)
        const bad: string[] = []
        for (const c of chips) {
          const holder = c.closest<HTMLElement>('.wtop, td') || c.parentElement!
          const box = c.getBoundingClientRect(); const cell = holder.getBoundingClientRect()
          if (holder.scrollWidth > holder.clientWidth + 1) bad.push(`makes its row ${holder.scrollWidth - holder.clientWidth}px too wide`)
          if (c.scrollWidth > c.clientWidth) bad.push(`cut by ${c.scrollWidth - c.clientWidth}px`)
          if (box.height > parseFloat(getComputedStyle(c).lineHeight) + 4) bad.push(`${Math.round(box.height)}px high, more than one line`)
          if (box.right > cell.right + 1 || box.left < cell.left - 1) bad.push(`leaves its cell by ${Math.round(Math.max(box.right - cell.right, cell.left - box.left))}px`)
        }
        return { n: chips.length, bad, over: document.documentElement.scrollWidth - innerWidth }
      }, label)
      if (!found.n) r.problems.push(`no "${label}" chip is shown at width ${width} (${code})`)
      for (const b of found.bad) r.problems.push(`the "${label}" chip at width ${width} (${code}): ${b}`)
      if (found.over > 1) r.problems.push(`the page overflows horizontally by ${found.over}px at width ${width} (${code})`)
    }
  }
  await page.setViewportSize(size); await setLanguage(''); await frame()
})

scene('fleet', 'worker.start: start a worker', { ended: true, betaStopped: true }, async r => flow(r, {
  tab: 'control',
  act: async () => { await tap(runnerRow('w-beta').locator('td').nth(4).locator('button')) },
  probe: runnerProbe('w-beta'),
  expect: [U('ui.worker_state.starting.label') + '|' + U('ui.fleet.mark.wait'), U('ui.fleet.mark.applied')],
  final: v => new RegExp(`^(${UR('ui.worker_state.alive.label')}|${UR('ui.worker_state.standby.label')})\\|\\|`).test(v)
}))

scene('fleet', 'task.retry: retry a stopped task', { ended: true }, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await menu(taskRow('ng-01'), U('ui.fleet.action.retry')); await confirmPanel() },
  probe: taskProbe('ng-01'),
  expect: [U('ui.fleet.task_now.retry')],
  final: v => new RegExp(`^(${UR('ui.state.failed.label')}|${UR('ui.state.running.label')}|${UR('ui.state.pending.label')})\\|\\|`).test(v) && !v.includes(U('ui.fleet.task_now.retry')),
  timeout: 120000
}))

scene('fleet', 'task.rerun: run a finished task again (placeholder row)', { ended: true }, async r => flow(r, {
  tab: 'tasks',
  act: async () => { await menu(taskRow('ok-01'), U('ui.fleet.action.rerun')); await confirmPanel() },
  probe: u => { const x = u.tasks['ok-01-2']; return x ? `${x.chip}|${x.pend}${x.inert ? '|provisional' : ''}` : 'none' },
  expect: [U('ui.fleet.task_now.adding') + '|' + U('ui.fleet.mark.wait'), U('ui.state.running.label')],
  final: v => new RegExp(`^(${UR('ui.state.running.label')}|${UR('ui.state.done.label')})\\|$`).test(v),   // a worker on standby takes the added task at the next periodic job
  shotAt: [U('ui.fleet.task_now.adding')],
  timeout: 120000
}))

scene('agent', 'comment: comment on a task (the agent answers)', {}, async r => {
  await go('tasks')
  await taskRow('ok-02').locator('td.pin1').click()
  await page.locator('#cmt-in').fill('Please check how the result is written')
  await flow(r, {
    act: async () => { await page.locator('.cmtbox button', { hasText: U('ui.comment_box.send') }).click() },
    probe: () => page.evaluate(() => { const c = document.querySelector('.clist .citem'); return c ? (c.querySelector('.cstat')?.textContent || '').trim() + '|' + (c.querySelector('.md') ? 'answered' : '') : 'none' }),
    expect: [U('ui.op_state.requested.label'), U('ui.op_state.accepted.label'), 'answered'],
    final: v => v.endsWith('answered'),
    shotAt: ['answered']
  })
  const md = await page.locator('.clist .citem .md').first().innerHTML()
  if (!/<strong>|<li>/.test(md)) r.problems.push('the Markdown of the answer is not rendered')
  await page.keyboard.press('Escape')
})

scene('agent', 'request: ask to add a task (the agent answers)', {}, async r => {
  await go('tasks')
  await page.locator('.cbar button', { hasText: U('ui.tasks_tab.add') }).click()
  await page.locator('#tq-in').fill('Please add ok-06')
  await flow(r, {
    act: async () => { await page.locator('aside button', { hasText: U('ui.add_task.send') }).click() },
    probe: () => page.evaluate(() => (document.querySelector('aside .chip')?.textContent || 'none').trim()),
    expect: [U('ui.op_state.requested.label'), U('ui.op_state.accepted.label'), U('ui.op_state.applied.label')],
    final: v => v.includes(U('ui.op_state.applied.label'))
  })
  await page.keyboard.press('Escape')
})

scene('fleet', 'alert.resolve: mark an attention item as handled', { ended: true }, async r => {
  const s = dbState()
  if (s.tasks['ng-01']?.state !== 'failed') { r.problems.push('precondition: ng-01 is not stopped (' + s.tasks['ng-01']?.state + ')'); return }
  await go('overview')
  const failedTasks = new RegExp(['', '.one'].map(s => UR('ui.fleet.alert.failed.title' + s, { count: '\\d+' })).join('|'))
  await page.locator('#alerts-sec').locator('..').locator('.rowbtn', { hasText: failedTasks }).first().click()
  await flow(r, {
    act: async () => { await page.locator('aside button', { hasText: U('ui.alert_panel.resolve') }).click() },
    probe: async u => u.alerts + '|' + await page.locator('#alerts-sec').locator('..').locator('.rowbtn', { hasText: failedTasks }).count().then(n => n ? 'has-stopped' : 'no-stopped'),
    expect: ['no-stopped'],
    final: v => v.endsWith('no-stopped')
  })
})

// ---- Fault injection ----
scene('requests', 'reject: show the reason when a request is rejected and restore the value', { prio: { 'ok-02': 0 } }, async r => {
  mock.config.faults.reject = 1
  await flow(r, {
    tab: 'tasks',
    act: async () => { await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.low')) },
    probe: taskProbe('ok-02'),
    expect: [U('ui.fleet.mark.wait') + '|' + U('ui.fleet.priority.low'), U('ui.fleet.mark.rejected') + '|' + U('ui.fleet.priority.normal')],
    final: v => v.includes(U('ui.fleet.mark.rejected') + '|' + U('ui.fleet.priority.normal'))
  })
  const toastSeen = mock.log.some(e => e.kind === 'inject')
  if (!toastSeen) r.problems.push('the rejection was not injected')
})

scene('workers', 'failure: the button comes back when starting a worker fails', { gamma: 'idle' }, async r => {
  await go('control')
  // Stop it first, then make the start fail
  await tap(runnerRow('w-gamma').locator('td').nth(4).locator('button'))
  await watch(runnerProbe('w-gamma'), v => v.startsWith(U('ui.worker_state.standby.label')) || v.startsWith(U('ui.worker_state.alive.label')) || v.startsWith(U('ui.worker_state.starting.label') + '||'), { timeout: 60000 })
  await tap(runnerRow('w-gamma').locator('td').nth(4).locator('button')); await confirmPanel()
  await watch(runnerProbe('w-gamma'), v => v.startsWith(U('ui.worker_state.stopped_own.label') + '||'), { timeout: 60000 })
  mock.config.faults.fail = 1
  const notStarted = [U('ui.worker_state.stopped_own.label'), U('ui.fleet.mark.failed'), U('ui.control_tab.worker_start')].join('|')
  await flow(r, {
    act: async () => { await tap(runnerRow('w-gamma').locator('td').nth(4).locator('button')) },
    probe: runnerProbe('w-gamma'),
    expect: [U('ui.worker_state.starting.label') + '|' + U('ui.fleet.mark.wait'), notStarted],
    final: v => v.startsWith(notStarted)
  })
})

scene('requests', 'version mismatch: catches up even when writing back replies and status is refused', { prio: { 'ok-05': 1 } }, async r => {
  mock.config.faults.opsConflict = 1
  mock.config.faults.statusConflict = 2
  await flow(r, {
    tab: 'tasks',
    act: async () => { await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.normal')) },
    probe: taskProbe('ok-05'),
    expect: [U('ui.fleet.mark.wait')],
    final: v => new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(v)
  })
  const conflicts = mock.log.filter(e => e.kind === 'conflict').length
  if (conflicts < 2) r.problems.push('no mismatch occurred: ' + conflicts)
})

scene('requests', 'clock skew: no waiting mark remains when the status time is earlier than the time of applying', { prio: { 'ok-05': 0 } }, async r => {
  mock.config.statusSkew = 120
  await flow(r, {
    tab: 'tasks',
    act: async () => { await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high')) },
    probe: taskProbe('ok-05'),
    expect: [U('ui.fleet.mark.wait')],
    final: v => new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(v)
  })
  mock.config.statusSkew = 0
})

scene('workers', 'request awaiting another machine: shown as accepted and applied once confirmed', {}, async r => {
  const far = farEnv()
  await mock.cli('op', mock.run, 'worker.add', 'w-far', 'host=pc-far', 'engine=shell')
  await go('control')
  await page.waitForSelector('#row-w-far', { timeout: 30000 })
  await menu(runnerRow('w-far'), U('ui.fleet.menu.retire')); await confirmPanel()
  const seq = await watch(runnerProbe('w-far'), v => v.includes(U('ui.fleet.mark.taken')), { timeout: 30000, quick: true })
  if (!seq.at(-1)!.v.includes(U('ui.fleet.mark.taken'))) r.problems.push('the accepted mark does not appear: ' + seq.at(-1)!.v)
  await mock.cliAs(far, 'tend')
  const back = await watch(runnerProbe('w-far'), v => v.startsWith(U('ui.worker_state.released.label') + '||'), { timeout: 30000 })
  if (!back.at(-1)!.v.startsWith(U('ui.worker_state.released.label') + '||')) r.problems.push('the confirmation by the other machine is not shown: ' + back.at(-1)!.v)
  r.problems.push(...await settled())
})

scene('usage', 'usage reload: reload all old values and show loading / done / failed / no response', {}, async r => {
  // A stand-in for claude, which the tool asks for the usage: by the content of `mode` it answers a value that soon
  // gets old (soon), a new value after a short wait (ok) or a failure (fail)
  const mode = (m: string) => writeFileSync(join(mock.bin, 'mode'), m)
  mode('soon')
  mock.standIn('claude', `#!/usr/bin/env python3
import json, pathlib, sys, time
mode = pathlib.Path(__file__).with_name('mode').read_text()
if mode != 'soon':
    time.sleep(2)
if mode == 'fail':
    sys.exit('Not logged in')
now = time.time()
pct, reset = (.31, now + 2) if mode == 'soon' else (.64, now + 18000)
print(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {'five_hour': {'utilization': pct, 'resetsAt': reset}, 'seven_day': {'utilization': .2, 'resetsAt': now + 400000}}}}))
print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'ok'}))
`)
  const probe = mock.env.AGENT_FLEET_USAGE_PROBE
  mock.env.AGENT_FLEET_USAGE_PROBE = 'on'
  const far = farEnv()
  const note = (name: string) => page.locator(`.wcard:has(.wtop:has-text("${name}")) .wnote`)
  // Capture the card of the worker on the other machine on a wide and a narrow screen
  const farShot = async (what: string) => {
    for (const width of allShots ? [320, 1440] : []) {
      await page.setViewportSize({ width, height: 1000 })
      await sleep(300)
      await note('w-use-far').evaluate(e => e.scrollIntoView({ block: 'center', inline: 'nearest' }))
      await sleep(200)
      await shot(`usage-reload-${what}-${width}`)
    }
  }
  const notes = async () => (await Promise.all(['w-use-1', 'w-use-2', 'w-use-far'].map(async n => {
    const at = note(n)
    if (!await at.count()) return 'none'
    const b = at.locator('.ureload')
    return T(await at.innerText()) + (await b.count() ? (await b.locator('.pend-spin').count() ? '[spinning]' : '[reload]') : '')
  }))).join('|')
  const expect = async (test: (v: string) => unknown, what: string, timeout = 40000) => {
    const end = Date.now() + timeout
    let v = await notes()
    while (!test(v) && Date.now() < end) { await pause(80); v = await notes() }
    spend('display change wait', timeout - (end - Date.now()))
    if (!test(v)) r.problems.push(`${what}: ${v}`)
    return v
  }
  try {
    // Read the usage of the first one before registering the rest. A value read before a later worker was registered must not leave it stuck at "Reading" when shared with it
    await mock.pauseTend()
    for (const [name, host] of [['w-use-1', 'pc-mock'], ['w-use-2', 'pc-mock'], ['w-use-far', 'pc-far']]) {
      await mock.cli('op', mock.run, 'worker.add', name, 'host=' + host, 'engine=claude')
      await mock.cli('op', mock.run, 'worker.stop', name)
      if (name === 'w-use-1') await mock.cli('tend')
    }
    await go('control')
    await mock.cliAs(far, 'tend')
    await mock.cli('tend')
    mock.config.tend = true
    await expect(v => (v.match(new RegExp(esc(U('ui.usage.old', { when: '' }).trim()) + '\\[reload\\]', 'g')) || []).length === 3, 'three old values with reload buttons do not appear')
    // The row height does not depend on the button. The clickable area is at least 38px and does not overlap the neighbouring button
    const size = (p: Page) => p.evaluate(() => [...document.querySelectorAll<HTMLElement>('.wcard')].map(c => { const n = c.querySelector<HTMLElement>('.wnote')!; return [c.offsetHeight, n.offsetHeight, !!n.querySelector('.ureload')] }))
    for (const width of [320, 700, 1400]) {
      await page.setViewportSize({ width, height: 900 })
      await note('w-use-1').evaluate(e => e.scrollIntoView({ block: 'center', inline: 'nearest' }))
      await frame()
      for (const colorScheme of allShots ? ['light', 'dark'] as const : []) {
        await page.emulateMedia({ colorScheme })
        await sleep(300)
        await shot(`usage-reload-${width}-${colorScheme}`)
      }
      const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
      if (over > 1) r.problems.push(`overflows horizontally by ${over}px at width ${width}`)
      const rows = await size(page)
      if (new Set(rows.map(x => x[1])).size > 1 || !rows.some(x => x[2]) || !rows.some(x => !x[2])) r.problems.push(`usage row heights differ at width ${width}: ${JSON.stringify(rows)}`)
      const hit = await note('w-use-1').locator('.ureload').evaluate(b => {
        const q = b.getBoundingClientRect(); const x = q.left + q.width / 2; const y = q.top + q.height / 2
        const mine = (dx: number, dy: number) => b.contains(document.elementFromPoint(x + dx, y + dy))
        const run = b.closest('.wcard')!.querySelector('.wrun-i')?.getBoundingClientRect()
        const free = !run || document.elementFromPoint(run.left + 8, run.top + run.height / 2)?.closest('.wrun-i')
        return { wide: mine(-18, 0) && mine(18, 0), tall: mine(0, -16) && mine(0, 16), free: !!free, cursor: getComputedStyle(b).cursor, label: b.getAttribute('aria-label') }
      })
      if (!hit.wide || !hit.tall || !hit.free || hit.cursor !== 'pointer' || hit.label !== U('ui.usage_note.reload')) r.problems.push(`wrong clickable area or name of the button at width ${width}: ${JSON.stringify(hit)}`)
    }
    await page.setViewportSize({ width: 1440, height: 1000 }); await page.emulateMedia({ colorScheme: 'light' })
    // Clicking one spins all three. Clicking twice still makes one request
    mode('ok')
    const opened = await page.locator('aside .side-body').count()
    await note('w-use-1').locator('.ureload').click()
    await expect(v => (v.match(/\[spinning\]/g) || []).length === 3, 'the three do not switch to loading', 5000)
    await note('w-use-2').locator('.ureload').click({ force: true })
    if (await page.locator('aside .side-body').count() !== opened) r.problems.push('clicking the button opened the worker details')
    await shot('usage-reload-loading')
    // Those of this machine finish and only the one of the other machine remains
    await expect(v => /^[^|]*\d[^|]*\|[^|]*\|.*\[spinning\]$/.test(v) && (v.match(/\[/g) || []).length === 1, 'the two on this machine are not updated first')
    if (!(await page.locator('.wcard:has(.wtop:has-text("w-use-1"))').innerText()).includes('64')) r.problems.push('the new usage does not appear')
    await farShot('waiting-for-other-machine')
    // A machine that has not responded after 5 minutes (advance the clock)
    await page.evaluate(() => { const real = Date.now; (window as any).__now = real; Date.now = () => real() + 6 * 60 * 1000 })
    await expect(v => v.includes(U('ui.usage_note.no_response') + '[reload]'), 'the missing response is not shown')
    await farShot('no-response')
    await page.evaluate(() => { Date.now = (window as any).__now })
    mode('fail')
    await mock.cliAs(far, 'tend')
    await expect(v => new RegExp(UR('ui.usage.failed') + '.*\\[reload\\]$').test(v), 'the read failure is not shown')
    await farShot('failed')
    await go('ops')
    const text = await opsText()
    const why = rendered(replyTo(mock.owner, o => o.kind === 'usage.refresh')?.result)
    if (!text.includes(U('ui.op_kind.usage.refresh')) || !why || !T(text).includes(T(why))) r.problems.push('the request record lacks the kind or the failure reason: ' + why)
    if (text.split(U('ui.op_kind.usage.refresh')).length !== 2) r.problems.push('there is not exactly one request')
    // View without the DB: hand over as text to paste
    mock.config.db = false
    await reload()
    await go('control')
    mode('ok')
    await note('w-use-far').locator('.ureload').click()
    await go('ops')
    await page.locator('tbody tr.rowbtn').first().click()
    const paste = await pasted()
    if (!paste.includes('usage.refresh')) r.problems.push('the text to paste lacks the request: ' + paste.slice(0, 200))
    await mock.cliAs({ stdin: paste }, 'page', 'plan', '--slug', mock.slug, '--text', '-')
    await mock.cliAs(far, 'tend')
    mock.config.db = true
    await reload()
    await go('control')
    await expect(v => !v.includes('['), 'the pasted request does not produce new values')
  } finally {
    mock.config.db = true
    for (const name of ['w-use-1', 'w-use-2', 'w-use-far']) await mock.cli('op', mock.run, 'worker.release', name).catch(() => {})
    await mock.cliAs(far, 'tend').catch(() => {})
    mock.env.AGENT_FLEET_USAGE_PROBE = probe
    mock.standIn('claude')
  }
  r.problems.push(...await settled())
})

scene('agent', 'no_session: the message to Claude does not arrive; it is recorded and delivered at the next read', { prio: { 'ok-04': 0 } }, async r => {
  mock.config.wake = 'no_session'
  const bells = mock.doorbells.length
  await go('tasks')
  await taskRow('ok-04').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(async () => (await ui()).tasks['ok-04'].pend.includes(U('ui.fleet.mark.late')), 10000)
  const x = (await ui()).tasks['ok-04']
  if (!sentMark(x.pend)) r.problems.push('no sent mark: ' + x.pend)
  const title = await taskRow('ok-04').locator('.pend').getAttribute('title')
  if (!x.pend.includes(U('ui.fleet.mark.late')) || !(title || '').includes(U('ui.fleet.note.late'))) r.problems.push('the mark does not say it has not arrived: ' + x.pend + title)
  if (mock.doorbells.length !== bells) r.problems.push('a message that should not arrive was sent')
  await go('ops')
  if (!T(await opsText()).includes(U('ui.ops_tab.why_no_response')) || !(await pasted()).includes('"target":"ok-04"')) r.problems.push('the requests tab lacks the undelivered request or its text')
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
  await looks('message-not-delivered')
  mock.config.wake = 'available'
  await go('tasks')
  mock.wakeSession('next read')
  const seq = await watch(taskProbe('ok-04'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(v), { timeout: 60000 })
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(seq.at(-1)!.v)) r.problems.push('not applied at the next read: ' + seq.at(-1)!.v)
  await go('ops')
  if (await page.locator('textarea.paste').count()) r.problems.push('the text to paste remains after the request was accepted')
  await go('tasks')
  r.problems.push(...await settled())
})

scene('agent', 'message to Claude off: the button works and the request is recorded', { prio: { 'ok-04': 1 } }, async r => {
  mock.config.wake = 'off'
  await go('tasks')
  await taskRow('ok-04').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.normal'))
  await until(async () => sentMark((await ui()).tasks['ok-04'].pend), 5000)
  const x = (await ui()).tasks['ok-04']
  if (!sentMark(x.pend)) r.problems.push('no sent mark: ' + x.pend)
  mock.config.wake = 'available'
  mock.wakeSession('next read')
  await watch(taskProbe('ok-04'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(v), { timeout: 60000 })
  r.problems.push(...await settled())
})

scene('agent', 'reply_limit: resend in a new thread when the thread is full', { prio: { 'ok-02': 0 } }, async r => {
  mock.config.faults.replyLimit = 1
  const before = mock.doorbells.length
  await flow(r, {
    tab: 'tasks',
    act: async () => { await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high')) },
    probe: taskProbe('ok-02'),
    expect: [U('ui.fleet.mark.wait')],
    final: v => new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(v)
  })
  const bell = mock.doorbells[before]
  if (!bell || !bell.fresh) r.problems.push('not resent in a new thread')
})

scene('agent', 'display update missing: show applied-and-waiting and remove it when the update comes', { prio: { 'ok-02': 1 } }, async r => {
  mock.config.status = false
  await go('tasks')
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.normal'))
  const applied = U('ui.fleet.mark.applied')
  const seq = await watch(taskProbe('ok-02'), v => v.includes(applied), { timeout: 30000, shotAt: [applied], name: r.name, quick: true })
  r.seq = seq.map(s => s.v)
  if (!seq.at(-1)!.v.includes(applied)) r.problems.push('the applied-and-waiting mark does not appear: ' + r.seq.join(' → '))
  mock.config.status = true
  const seq2 = await watch(taskProbe('ok-02'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(v), { timeout: 30000 })
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(seq2.at(-1)!.v)) r.problems.push('the mark does not go away with the display update: ' + seq2.at(-1)!.v)
  r.problems.push(...await settled())
})

scene('send-failures', 'DB not writable: fall back to text to paste and apply after pasting', { written: true, prio: { 'ok-05': 0 } }, async r => {
  mock.config.faults.pageWriteFail = 1
  await go('tasks')
  await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.low'))
  await until(async () => (await ui()).tasks['ok-05'].pend.includes(U('ui.fleet.mark.unsent')), 10000)
  const x = (await ui()).tasks['ok-05']
  if (!x.pend.includes(U('ui.fleet.mark.unsent'))) r.problems.push('no unsent mark: ' + x.pend)
  await go('ops')
  const text = await pasted()
  await looks('db-not-writable')
  // Is the text alone enough for an agent that has not seen the page to take in the requests and write back?
  for (const part of ['agent-fleet ops/1', mock.slug, mock.owner, mock.run, 'ok-05', U('ui.op_kind.task.priority'), `page plan --slug ${mock.slug} --text`, 'agent-fleet reply', `status/${mock.owner}`, `page brief --slug ${mock.slug}`, '"priority":-1']) if (!text.includes(part)) r.problems.push('missing from the text to paste: ' + part)
  if (/undefined|null|\[object/.test(text)) r.problems.push('the text to paste has a place without a value')
  // After the user pastes it to the agent (page plan --text), the updater writes the reply and the status
  const f = join(mock.sandbox, 'io', 'paste.txt'); writeFileSync(f, text)
  await mock.cli('page', 'plan', '--slug', mock.slug, '--text', f)
  await go('tasks')
  const seq = await watch(taskProbe('ok-05'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.low') + '$').test(v), { timeout: 30000 })
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.low') + '$').test(seq.at(-1)!.v)) r.problems.push('not applied after pasting: ' + seq.at(-1)!.v)
  r.problems.push(...await settled())
})

scene('send-failures', 'a request that cannot be written to the DB survives a reload and can be sent again', { written: true, prio: { 'ok-05': 0 } }, async r => {
  mock.config.faults.pageWriteFail = 1
  await go('tasks')
  await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(async () => (await ui()).tasks['ok-05'].pend.includes(U('ui.fleet.mark.unsent')), 10000)
  await go('ops')
  const id = JSON.parse((await pasted()).split('\n').at(-1)!).id
  await reload()
  if (!(await pasted()).includes(id)) r.problems.push('lost on reload')
  await page.locator('button', { hasText: U('ui.ops_tab.resend') }).click()
  await go('tasks')
  const seq = await watch(taskProbe('ok-05'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(v), { timeout: 60000 })
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(seq.at(-1)!.v)) r.problems.push('the resent request is not applied: ' + seq.at(-1)!.v)
  const left = await page.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('agent-fleet:') && k !== 'agent-fleet:lang'))
  if (left.length) r.problems.push('applied requests remain in localStorage: ' + left)
  r.problems.push(...await settled())
})

scene('send-failures', 'timeout: show the text to paste when no receipt comes and restore when it arrives late', { prio: { 'ok-02': 0, 'ok-04': 0 } }, async r => {
  mock.config.waits = { receipt_ms: 3000 }
  const pickup = mock.config.delays.pickup
  mock.config.delays.pickup = 7000
  await go('tasks'); await reload()
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await taskRow('ok-04').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.low'))
  const marks = (v: string) => v.split(U('ui.fleet.mark.late')).length - 1
  const late = await watch(u => taskProbe('ok-02')(u) + ' / ' + taskProbe('ok-04')(u), v => marks(v) === 2, { timeout: 8000, quick: true })
  r.seq = late.map(x => x.v)
  if (marks(late.at(-1)!.v) !== 2) r.problems.push('no no-response mark after the wait time: ' + late.at(-1)!.v)
  await go('ops')
  const text = await pasted()
  if (!text.includes('"ok-02"') || !text.includes('"ok-04"') || !text.includes(U('ui.send.paste.intro', { count: 2 }))) r.problems.push('the requests made are not gathered into the text')
  const seq = await watch(async () => String(await page.locator('textarea.paste').count()), v => v === '0', { timeout: 40000 })
  if (seq.at(-1)!.v !== '0') r.problems.push('the text to paste remains after the late acceptance')
  mock.config.delays.pickup = pickup
  // A pasted text that arrives later must not be taken in twice
  const f = join(mock.sandbox, 'io', 'late.txt'); writeFileSync(f, text)
  const again = await mock.cli('page', 'plan', '--slug', mock.slug, '--text', f)
  if (again.accepted.length || again.known !== 2) r.problems.push('the same request was taken in again: ' + JSON.stringify(again))
  await go('tasks')
  const highLow = new RegExp(`\\|\\|${UR('ui.fleet.priority.high')}.*\\|\\|${UR('ui.fleet.priority.low')}$`)
  const v = (await watch(u => taskProbe('ok-02')(u) + taskProbe('ok-04')(u), v => highLow.test(v), { timeout: 20000 })).at(-1)!.v
  if (!highLow.test(v)) r.problems.push('the display after applying does not match: ' + v)
  mock.config.waits = {}
  await reload()
  r.problems.push(...await settled())
})

scene('requests', 'a question of the session: the page shows that it waits for the owner', {}, async r => {
  const question = 'Add 3 tasks for the new files?'
  mock.config.question = question
  await go('tasks'); await taskRow('ok-04').locator('td').nth(1).click(); await opened()
  await page.locator('#cmt-in').fill('Please check the new files')
  await page.locator('.cmtbox button.primary').click()
  const bar = page.locator('.askbar')
  if (!await until(async () => await bar.count() && (await bar.innerText()).includes(question), 30000, 100)) r.problems.push('the question does not appear')
  await shot('asking-bar')
  await bar.locator('button').click()
  if (!T(await page.locator('aside .side-body').first().innerText()).includes(U('ui.op_state.asking.label'))) r.problems.push('the request does not show the state')
  await shot('asking-panel')
  mock.config.question = ''
  if (!await until(async () => !await bar.count(), 30000, 100)) r.problems.push('the bar stays after the answer')
  r.problems.push(...await settled())
})

scene('requests', 'drafts: changes are held and sent together with one message to the session', { prio: { 'ok-05': 0 } }, async r => {
  const begun = new Date().toISOString()   // other scenes of the group leave replies of the same kinds
  const bar = page.locator('.drafts')
  const count = async () => (await bar.count() ? T(await bar.locator('[role=status]').innerText()) : '')
  const says = async (n: number, what: string) => { const want = T(U('ui.app.drafts', { count: n })); if (!await until(async () => await count() === want, 5000, 50)) r.problems.push(`${what}: ${await count() || 'no bar'}`) }
  const prio = async (id: string, key: string) => { await taskRow(id).locator('.cellbtn').first().click(); await pick(U(key)) }
  await go('prefs')
  await page.locator('#batch-check').check()
  await shot('drafts-setting')
  try {
    const bells = mock.doorbells.length
    await go('control')
    for (const value of [80, 70]) { await tap(runnerRow('w-alpha').locator('td').nth(6).locator('button')); await pick(U('ui.common.percent', { value })) }
    await says(1, 'two changes of one setting are not one draft')
    await go('tasks')
    await prio('ok-05', 'ui.fleet.priority.high')
    await menu(taskRow('ok-03'), U('ui.fleet.menu.skip')); await confirmPanel()
    await says(3, 'the changes are not held')
    if (!(await ui()).tasks['ok-05'].pend.includes(U('ui.fleet.mark.draft'))) r.problems.push('the changed task has no draft mark')
    await shot('drafts-bar')
    await page.setViewportSize({ width: 390, height: 800 }); await frame(); await shot('drafts-bar-narrow')
    await page.setViewportSize({ width: 1440, height: 1000 })
    await reload()
    await says(3, 'the drafts are lost on reload')
    if (mock.openOps().length || mock.doorbells.length !== bells) r.problems.push('something was sent before the drafts were')
    await bar.locator('button.primary').click()
    if (!await until(async () => !await bar.count(), 5000, 50)) r.problems.push('the bar stays after sending')
    const sent = () => [['worker.set', 'w-alpha'], ['task.priority', 'ok-05'], ['task.skip', 'ok-03']].map(([kind, target]) => replyTo(mock.owner, o => o.kind === kind && o.target === target && o.state === 'applied' && o.at > begun))
    if (!await until(() => sent().every(Boolean), 40000, 150)) r.problems.push('not all drafts were applied: ' + JSON.stringify(sent()))
    if (mock.doorbells.length !== bells + 1) r.problems.push(`the session was woken ${mock.doorbells.length - bells} times`)
    if (sent()[0]?.args?.usage_cap?.five_hour !== 70) r.problems.push('the last value of the setting was not sent')
    r.problems.push(...await settled())
    // Discard
    await go('tasks')
    await prio('ok-05', 'ui.fleet.priority.low')
    await says(1, 'the change is not held')
    await bar.locator('button.ctl:not(.primary)').click(); await confirmPanel()
    if (!await until(async () => !await bar.count() && !(await ui()).tasks['ok-05'].pend, 5000, 50)) r.problems.push('the draft stays after discarding')
    // A start takes the drafts along
    await prio('ok-05', 'ui.fleet.priority.low')
    await says(1, 'the change is not held')
    await go('control')
    await page.locator('.fleet-hero button.primary').click()
    if (!await until(() => replyTo(mock.owner, o => o.kind === 'fleet.start' && o.at > begun) && replyTo(mock.owner, o => o.kind === 'task.priority' && o.args?.priority === -1 && o.at > begun), 40000, 150)) r.problems.push('the start did not send the draft')
    if (await bar.count()) r.problems.push('the bar stays after the start')
  } finally {
    await go('prefs')
    await page.locator('#batch-check').uncheck()
  }
})

scene('send-failures', 'sendToClaude hangs: show the text to paste after the wait and restore once accepted', { prio: { 'ok-02': 1 } }, async r => {
  mock.config.waits = { send_ms: 2000 }
  await reload()
  mock.config.pauseAt = ['page.call@comments.sendToClaude']
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.normal'))
  const seq = await watch(taskProbe('ok-02'), v => v.includes(U('ui.fleet.mark.late')), { timeout: 8000, quick: true })
  if (!seq.at(-1)!.v.includes(U('ui.fleet.mark.late'))) r.problems.push('the sent mark stays although nothing returns: ' + seq.at(-1)!.v)
  mock.config.pauseAt = []
  mock.wakeSession('next read')
  const back = await watch(taskProbe('ok-02'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(v), { timeout: 40000 })
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.normal') + '$').test(back.at(-1)!.v)) r.problems.push('not restored after acceptance: ' + back.at(-1)!.v)
  await fetch(mock.url + '__mock/resume', { method: 'POST' })
  mock.config.waits = {}
  await reload()
  r.problems.push(...await settled())
})

scene('concurrent-writes', 'two tabs sending at once: both are applied even when written together without a document', { prio: { 'ok-02': 0, 'ok-03': 0 } }, async r => {
  const tab = await context.newPage()
  await tab.goto(mock.url + '#tasks'); await ready(tab)
  await go('tasks')
  mock.db.apply([{ op: 'delete', path: 'requests/' + mock.owner }])
  await sleep(200)
  const row = (p: Page, id: string) => p.locator('tbody tr.rowbtn').filter({ has: p.locator('td.pin1', { hasText: new RegExp('^' + id + '(\\s|$)') }) })
  await row(page, 'ok-02').locator('.cellbtn').first().click(); await row(tab, 'ok-03').locator('.cellbtn').first().click()
  await Promise.all([page.locator('.dd-list [role=option]', { hasText: U('ui.fleet.priority.low') }).first().click(), tab.locator('.dd-list [role=option]', { hasText: U('ui.fleet.priority.low') }).first().click()])
  const seq = await watch(u => taskProbe('ok-02')(u) + ' / ' + taskProbe('ok-03')(u), v => v.split('||' + U('ui.fleet.priority.low')).length === 3, { timeout: 60000 })
  if (seq.at(-1)!.v.split('||' + U('ui.fleet.priority.low')).length !== 3) r.problems.push('one of the requests was lost: ' + seq.at(-1)!.v)
  await tab.close()
  r.problems.push(...await settled())
})

scene('concurrent-writes', 'cancel a request: requests of other tabs survive even with many cleared entries', { prio: { 'ok-02': -1 } }, async r => {
  mock.config.wake = 'no_session'
  const cleared = Object.fromEntries(Array.from({ length: 45 }, (_, i) => [`op-cleared-${String(i).padStart(4, '0')}`, null]))
  mock.db.apply([{ op: 'merge', path: 'requests/' + mock.owner, data: { ...cleared, 'op-othertab-0001': { run: mock.run, kind: 'comment', target: '', args: {}, text: 'Request from another tab', at: new Date().toISOString() } } }])
  await go('tasks')
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(() => mock.openOps().length === 2)
  const doc = mock.db.get('requests/' + mock.owner).data
  if (!doc['op-othertab-0001'] || Object.keys(cleared).some(id => doc[id] !== null)) r.problems.push('other entries changed: ' + JSON.stringify(doc).slice(0, 200))
  mock.db.apply([{ op: 'merge', path: 'requests/' + mock.owner, data: { 'op-othertab-0001': null } }])
  await go('ops')
  await page.locator('tbody tr.rowbtn').first().click()
  await looks('request-details-and-cancel')
  await page.locator('aside button', { hasText: U('ui.op_panel.cancel') }).click()
  await until(() => !mock.openOps().length)
  if (mock.openOps().length) r.problems.push('the cancelled request remains in the DB')
  mock.config.wake = 'available'
  mock.wakeSession('next read')
  await until(() => mock.quiet(), 15000)
  await sleep(1500)   // make sure it is not applied
  await go('tasks')
  const v = taskProbe('ok-02')(await ui())
  if (!new RegExp('\\|\\|' + UR('ui.fleet.priority.low') + '$').test(v)) r.problems.push('the cancelled request was applied or its mark remains: ' + v)
  await reload()
  r.problems.push(...await settled())
})

scene('concurrent-writes', 'late rewrite: do not put back into requests a request processed and cleared while waiting', { prio: { 'ok-02': -1, 'ok-03': -1 } }, async r => {
  mock.config.wake = 'no_session'
  await go('tasks')
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(() => mock.openOps().length === 1)
  const path = 'requests/' + mock.owner
  const [id, body] = Object.entries<Json>(mock.db.get(path).data).find(([, o]) => o)!
  await taskRow('ok-03').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(() => mock.openOps().length === 2)
  await sleep(300)   // the page learns that both have been written
  // Pretend both vanished from the document, stop the first rewrite and keep the second queued
  mock.config.pauseAt = ['page.call@db.update']
  mock.db.apply([{ op: 'set', path, data: { 'op-anything-0001': null } }])
  await until(() => mock.core.state().paused)
  await sleep(300)   // the second one enters the queue
  if (!mock.core.state().paused) r.problems.push('the rewrite could not be stopped')
  mock.config.pauseAt = []
  // The request resent by another tab is processed and cleared
  const status = 'status/' + mock.owner
  mock.db.apply([{ op: 'merge', path: status, data: { [id]: { ...body, state: 'rejected', result: 'test', taken_at: new Date().toISOString(), closed_at: new Date().toISOString() } } }, { op: 'merge', path, data: { [id]: null } }])
  await sleep(300)
  let back = false
  const off = mock.core.on('db', (changed: Json[]) => { if (changed.some(c => c.path === path && c.data?.[id])) back = true })
  await fetch(mock.url + '__mock/resume', { method: 'POST' })
  await until(() => Object.values(mock.db.get(path).data).filter(Boolean).length === 1)
  await sleep(700)   // make sure the finished request does not come back
  off()
  const after = mock.db.get(path).data
  if (back) r.problems.push('the finished request came back into requests')
  if (Object.values(after).filter(Boolean).length !== 1) r.problems.push('the waiting request is not written: ' + JSON.stringify(after))
  mock.config.wake = 'available'
  mock.wakeSession('next read')
  await watch(taskProbe('ok-03'), v => new RegExp('\\|\\|' + UR('ui.fleet.priority.high') + '$').test(v), { timeout: 40000 })
  await reload()
  r.problems.push(...await settled())
})

const taskOf = (run: string, id: string) => mock.status(run).tasks.find((t: Json) => t.id === id)
scene('concurrent-writes', 'updater stopped midway: keep the previous display and the restarted updater catches up', { prio: { 'ok-02': 0 } }, async r => {
  await go('tasks')
  await mock.idle()
  await mock.pauseUpdater()
  mock.config.tend = false
  const before = taskProbe('ok-02')(await ui())
  const conflicts = mock.log.filter(e => e.kind === 'conflict').length
  // Stopped after uploading: the reference is not written, so the display does not change
  await mock.cli('op', mock.run, 'task.priority', 'ok-02', 'priority=1')
  while (!(await mock.cycle('upload')).requests) await sleep(100)   // requests is false while there is nothing to do
  await sleep(500)   // make sure it is not shown
  const held = taskProbe('ok-02')(await ui())
  if (held !== before || before.endsWith('|' + U('ui.fleet.priority.high'))) r.problems.push(`an unwritten status was shown: ${before} → ${held}`)
  // Stopped after writing to the DB but before confirming: the display is new, and the next write recovers from the version mismatch
  while (!(await mock.cycle('write')).requests) await sleep(100)
  await until(async () => taskProbe('ok-02')(await ui()).endsWith('|' + U('ui.fleet.priority.high')))
  if (!taskProbe('ok-02')(await ui()).endsWith('|' + U('ui.fleet.priority.high'))) r.problems.push('the written status is not shown: ' + taskProbe('ok-02')(await ui()))
  await mock.cli('op', mock.run, 'task.priority', 'ok-02', 'priority=0')
  mock.config.updater = true
  const seq = await watch(taskProbe('ok-02'), v => v.endsWith('||' + U('ui.fleet.priority.normal')), { timeout: 30000 })
  if (!seq.at(-1)!.v.endsWith('||' + U('ui.fleet.priority.normal'))) r.problems.push('changes after recovery are not shown: ' + seq.at(-1)!.v)
  if (mock.log.filter(e => e.kind === 'conflict').length === conflicts) r.problems.push('no version mismatch occurred')
  mock.config.tend = true
  r.problems.push(...await settled())
})

scene('status-assets', 'asset loading: when the reference changes read only the changed part assets once each', { prio: { 'ok-02': 0 } }, async r => {
  await go('tasks')
  const read: string[] = []
  const had = Object.values(mock.db.get('runs/' + mock.run).data.parts)
  const onRequest = (q: Request) => { if (q.url().includes('/_blob/')) read.push(q.url().split('/').pop()!) }
  page.on('request', onRequest)
  await mock.cli('op', mock.run, 'task.priority', 'ok-02', 'priority=1')
  const seq = await watch(taskProbe('ok-02'), v => v.endsWith('||' + U('ui.fleet.priority.high')), { timeout: 30000 })
  if (!seq.at(-1)!.v.endsWith('||' + U('ui.fleet.priority.high'))) r.problems.push('the display does not change with the reference: ' + seq.at(-1)!.v)
  if (!read.length || new Set(read).size !== read.length) r.problems.push('assets read: ' + read.join(', '))
  if (read.some(id => had.includes(id))) r.problems.push('assets already held were read again: ' + read.filter(id => had.includes(id)).join(', '))
  // Assets up to the previous reference remain, plus those waiting to be deleted in a batch (fewer than 10)
  const parts = mock.db.list('runs').reduce((a: number, x: Json) => a + Object.keys(x.data.parts).length, 0)
  if (mock.assets.size > parts * 2 + 10) r.problems.push('old assets are not deleted: ' + mock.assets.size)
  page.off('request', onRequest)
  r.problems.push(...await settled())
})

scene('status-assets', 'asset load failure: keep the previous display with its time and recover once readable', { prio: { 'ok-02': 1 } }, async r => {
  mock.config.waits = { retry_ms: [300, 400, 500] }
  await reload(); await go('tasks')
  let broken = true
  const block = (route: Route) => broken ? route.fulfill({ status: 404, body: '' }) : route.continue()
  await page.route('**/_blob/*', block)
  await mock.cli('op', mock.run, 'task.priority', 'ok-02', 'priority=0')
  await page.waitForSelector('.notice.bad', { timeout: 30000 })
  const text = await page.locator('.notice.bad').innerText()
  if (!new RegExp(UR('ui.app.stale', { time: '[^)]*\\d+:\\d\\d' })).test(text)) r.problems.push('failure display: ' + text)
  const applied = U('ui.fleet.mark.applied')
  await until(async () => taskProbe('ok-02')(await ui()).includes(applied))
  // The sent value stays overlaid until the status catches up
  if (!taskProbe('ok-02')(await ui()).includes(applied)) r.problems.push('the previous display is not kept: ' + taskProbe('ok-02')(await ui()))
  await looks('asset-load-failure')
  // If nothing can be read the first time, show the status embedded in the page
  await reload()
  if (!(await ui()).tasks['ok-02']) r.problems.push('the embedded status does not appear')
  broken = false
  const seq = await watch(taskProbe('ok-02'), v => v.endsWith('||' + U('ui.fleet.priority.normal')), { timeout: 30000 })
  if (!seq.at(-1)!.v.endsWith('||' + U('ui.fleet.priority.normal'))) r.problems.push('does not catch up after rereading: ' + seq.at(-1)!.v)
  await until(async () => !await page.locator('.notice.bad').count())
  if (await page.locator('.notice.bad').count()) r.problems.push('the failure display remains after reading succeeded')
  await page.unroute('**/_blob/*', block)
  mock.config.waits = {}
  await reload(); await go('tasks')
  pageErrors.splice(0)
  r.problems.push(...await settled())
})

scene('status-assets', 'assets arriving out of order: show neither a late old status nor a reference with a smaller rev', { prio: { 'ok-02': 0 } }, async r => {
  await mock.idle(); await mock.pauseUpdater()
  const ref = mock.db.get('runs/' + mock.run)
  const made: Record<string, Record<string, string>> = {}
  const make = (id: string, priority: number) => { const d = mock.status(); d.tasks.find((t: Json) => t.id === 'ok-02').priority = priority; made[id] = mock.writeStatus(id, d) }
  make('slow-old', 1); make('fast-new', -1); make('small-rev', 1)
  const slow = async (route: Route) => { if (route.request().url().includes('slow-old')) await sleep(800); await route.continue() }
  await page.route('**/_blob/*', slow)
  const point = (id: string, rev: number) => mock.db.apply([{ op: 'set', path: 'runs/' + mock.run, data: { ...ref.data, parts: made[id] || ref.data.parts, rev } }])
  point('slow-old', ref.data.rev + 1); await sleep(200); point('fast-new', ref.data.rev + 2)
  await sleep(1500)   // watch until after the slow asset has arrived
  if (!taskProbe('ok-02')(await ui()).endsWith('|' + U('ui.fleet.priority.low'))) r.problems.push('a late old status was shown: ' + taskProbe('ok-02')(await ui()))
  point('small-rev', ref.data.rev - 1); await sleep(500)
  if (!taskProbe('ok-02')(await ui()).endsWith('|' + U('ui.fleet.priority.low'))) r.problems.push('a reference with a smaller rev was shown')
  await page.unroute('**/_blob/*', slow)
  mock.config.updater = true
  point('', ref.data.rev)
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

scene('outputs', 'outputs: show the location only for finished tasks and let it be copied', { ended: true }, async r => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const place = PLACE + 'out/ok-01/'
  await go('tasks')
  await taskRow('ok-01').locator('td.pin1').click()
  const side = page.locator('aside .side-body')
  if (await side.locator('.ptext').innerText() !== place) r.problems.push('wrong location: ' + await side.locator('.ptext').innerText())
  if (!/result\.md\s*3 B/.test(await side.locator('.files').innerText())) r.problems.push('wrong file list: ' + await side.locator('.files').innerText())
  await side.locator('.cpath button').first().click()
  if (await page.evaluate(() => navigator.clipboard.readText()) !== place) r.problems.push('wrong clipboard content')
  await side.locator('.cpath').scrollIntoViewIfNeeded()
  await looks('outputs-task', 'aside .files')
  // Where the clipboard cannot be used, the location is left selected
  await page.evaluate(() => { navigator.clipboard.writeText = () => Promise.reject(new Error('unavailable')) })
  await side.locator('.cpath button').first().click(); await until(async () => await side.locator('.cnote[role=status]').count())
  if (await page.evaluate(() => getSelection()!.toString().trim()) !== place) r.problems.push('the location is not selected')
  if (!T(await side.locator('.cnote[role=status]').innerText()).includes(U('ui.copy_path.selected'))) r.problems.push('no guidance for copying by hand')
  await page.keyboard.press('Escape')
  await taskRow('ng-01').locator('td.pin1').click(); await opened()
  if (await side.locator('.ptext').count()) r.problems.push('an unfinished task has an output location')
  await page.keyboard.press('Escape')
  const worker = taskOf(mock.run, 'ok-01').runner
  await go('control')
  await runnerRow(worker).locator('td').first().click(); await opened()
  await side.locator('.cpath.small').first().scrollIntoViewIfNeeded()
  await looks('outputs-worker', 'aside .cpath.small')
  await side.locator('.cpath.small button').first().click(); await sleep(200)
  if (!new RegExp('^' + PLACE + 'out/ok-0\\d(-\\d)?/$').test(await side.locator('.cpath.small .ptext').first().innerText())) r.problems.push('cannot select a location in the worker list')
  await page.keyboard.press('Escape')
  await go('job')
  // The job folder is shown as the place the tool wrote, which every machine can resolve
  const folder = mock.status().job.def_dir
  if (!folder || !T(await page.locator('main dl').innerText()).includes(T(U('ui.job.folder.label') + ' ' + folder))) r.problems.push('the job tab does not show the job folder: ' + JSON.stringify(folder))
  if (await page.locator('main .ptext').last().innerText() !== PLACE + 'out/') r.problems.push('wrong location on the job tab')
  await looks('outputs-job')
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

// ---- Links, places and other values that come with the status ----
// Wait until the status the page reads satisfies test and the page has loaded it
const published = async (test: (d: Json) => unknown, what: string) => { await showing(test, what); await synced(); await sleep(150) }
const hrefs = (at: Page | Locator) => at.locator('a[href]').evaluateAll(a => a.map(x => x.getAttribute('href')))
// A link provider as a machine registers it: the folder URL, and templates for folders and files below it
const DRIVE = {
  provider: 'command',
  label: 'Example Drive',
  folder: 'https://files.example.com/team/Shared%20Files/out',
  child: '{base}/{path}',
  file: 'https://files.example.com/view?id={path}&parent={parent}&name={name}'
}
const sameLinks = (d: Json) => JSON.stringify(d.links) === JSON.stringify(mock.extra.links || { input: null, output: null })
// The setting that makes the tool write DRIVE for the output place: a command of the user's own that prints the LinkSpec
const driveSetting = () => ({ provider: 'command', root: PLACE + 'out', command: ['sh', '-c', `printf '%s' '${JSON.stringify({ folder: DRIVE.folder, child: DRIVE.child, file: DRIVE.file, label: DRIVE.label })}'`] })

scene('outputs', 'links: folder, child and file links come from the templates of the link provider', { done: true }, async r => {
  const side = page.locator('aside .side-body')
  try {
    await go('tasks')
    await taskRow('ok-01').locator('td.pin1').click(); await opened()
    if (await page.locator('a[href^="https://"]').count()) r.problems.push('there is a link without a link provider')
    await page.keyboard.press('Escape')
    // The machine gets a link provider for the output place; the tool writes its LinkSpec into the status
    mock.settings.links = [driveSetting()]; mock.writeSettings()
    await configured(d => JSON.stringify(d.links) === JSON.stringify({ input: null, output: DRIVE }), 'links in the status')
    await taskRow('ok-01').locator('td.pin1').click(); await opened()
    const links = await hrefs(side.locator('.cpath'))
    if (links.join() !== DRIVE.folder + '/ok-01') r.problems.push('wrong link to the task folder: ' + links.join(', '))
    if (T(await side.locator('.cpath a[href]').innerText()) !== DRIVE.label) r.problems.push('the link does not carry the label of the provider: ' + await side.locator('.cpath a[href]').innerText())
    if (await side.locator('.ptext').innerText() !== PLACE + 'out/ok-01/') r.problems.push('no location to copy')
    if (!(await side.locator('.whint').innerText()).includes(`agent-fleet where "${PLACE}out/ok-01"`)) r.problems.push('no hint on how to get the path on a machine: ' + await side.locator('.whint').innerText())
    await looks('link-provider-task', 'aside .files')
    await side.locator('.files .frow', { hasText: 'draft#2' }).click(); await opened()   // the link on the file view
    const file = new URL((await side.locator('.cpath a[href]').first().getAttribute('href'))!)
    const q = file.searchParams
    const dir = 'ok-01/report 1'
    if (file.origin + file.pathname !== 'https://files.example.com/view' || q.get('id') !== dir + '/draft#2 50%?.md' || q.get('parent') !== dir || q.get('name') !== 'draft#2 50%?.md') r.problems.push('wrong file link: ' + file)
    await page.keyboard.press('Escape')
    await page.keyboard.press('Escape')
    await go('control'); await runnerRow(taskOf(mock.run, 'ok-01').runner).locator('td').first().click(); await opened()
    if (!await side.locator('.cpath.small a[href^="https://"]').count()) r.problems.push('no link in the worker list')
    await looks('link-provider-worker', 'aside .cpath.small')
    await page.keyboard.press('Escape')
    await go('job'); await looks('link-provider-job')
    const onJob = await hrefs(page.locator('main'))
    if (onJob.join() !== DRIVE.folder) r.problems.push('wrong links on the job tab: ' + onJob.join(', '))
  } finally {
    delete mock.settings.links; mock.writeSettings()
    await configured(d => !d.links.output, 'the status without links')
  }
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

scene('outputs', 'links: only the folder link without child and file templates; only copy path without a provider or https', { done: true }, async r => {
  const side = page.locator('aside .side-body')
  // What the job tab and the details of ok-01 link to with these links in the status
  // These LinkSpecs are put over the status: the tool itself never writes a URL that is not https, and the page must
  // not rely on that
  const seen = async (links: Json) => {
    overlay({ links })
    await published(sameLinks, 'links in the status')
    await page.keyboard.press('Escape')
    await go('job')
    const job = await hrefs(page.locator('main'))
    const copy = await page.locator('main .cpath button').first().count()
    await go('tasks')
    await taskRow('ok-01').locator('td.pin1').click(); await opened()
    const out = { job, task: await hrefs(side), place: await side.locator('.ptext').innerText(), copy: copy && await side.locator('.cpath button').first().count() }
    await page.keyboard.press('Escape')
    return out
  }
  const expect = (what: string, got: { job: (string | null)[], task: (string | null)[], place: string, copy: number }, job: string[], task: string[]) => {
    if (got.job.join() !== job.join() || got.task.join() !== task.join()) r.problems.push(`${what}: links on the job tab [${got.job.join(', ')}], in the task details [${got.task.join(', ')}]`)
    if (got.place !== PLACE + 'out/ok-01/' || !got.copy) r.problems.push(`${what}: the location cannot be copied`)
  }
  try {
    const inFolder = 'https://files.example.com/in'
    const asMessage = { t: 'msg.engine.field.model', a: {} }   // a label written as a message object
    expect('folder only', await seen({ input: { ...DRIVE, label: 'Team drive', folder: inFolder, child: null, file: null }, output: { ...DRIVE, label: asMessage, child: null, file: null } }), [inFolder, DRIVE.folder], [])
    await go('job')
    const labels = (await page.locator('main a[href]').allInnerTexts()).map(T)
    if (labels.join() !== 'Team drive,' + rendered(asMessage)) r.problems.push('wrong link labels (a plain label and a message): ' + labels.join(', '))
    await looks('links-folder-only')
    expect('child template only', await seen({ input: null, output: { ...DRIVE, file: null } }), [DRIVE.folder], [DRIVE.folder + '/ok-01'])
    expect('a template that gives no https URL', await seen({ input: null, output: { ...DRIVE, child: 'javascript:{path}', file: 'http://files.example.com/{path}' } }), [DRIVE.folder], [])
    expect('a folder URL that is not https', await seen({ input: { ...DRIVE, folder: 'http://files.example.com/in' }, output: { ...DRIVE, folder: 'javascript:alert(1)' } }), [], [])
    expect('no link provider', await seen({ input: null, output: null }), [], [])
  } finally {
    overlay({ links: undefined })
    await published(sameLinks, 'the status without links')
  }
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

scene('outputs', 'outputs: a location that is not synced and long paths with many files', { done: true }, async r => {
  // ok-02 really wrote 57 files under long names. The place below the home folder is put over the status: a real run
  // there would write into the home folder of the person who runs the checks
  const home = '~/work/2026-12-22_split-run-test/outputs-kept-in-a-folder-with-a-very-long-name/out'
  try {
    overlay({ job: { output_shared: false }, places: { input: PLACE + 'in', output: home } })
    await published(d => d.places.output === home && d.job.output_shared === false && d.tasks.find((t: Json) => t.id === 'ok-02').files_more === 7, 'the unsynced location')
    await go('tasks')
    await taskRow('ok-02').locator('td.pin1').click(); await opened()
    const text = await page.locator('aside .side-body').innerText()
    if (!text.includes(U('ui.task_panel.local_only', { host: 'pc-mock' })) || !text.includes(U('ui.task_panel.files', { count: 57, n: 57 }))) r.problems.push('the unsynced location or the count is not shown')
    if (await page.locator('aside .ptext').innerText() !== home + '/ok-02/') r.problems.push('wrong location: ' + await page.locator('aside .ptext').innerText())
    if (await page.locator('aside .whint').count()) r.problems.push('a location below the home folder has a hint for looking it up')
    await page.locator('aside .files summary').click()
    await page.locator('aside .cpath').scrollIntoViewIfNeeded()
    await looks('outputs-unsynced-location', 'aside .files .frow')
    await page.keyboard.press('Escape')
    await go('job'); await looks('job-unsynced-location')
  } finally {
    overlay({ job: undefined, places: undefined })
    await published(d => d.places.output === PLACE + 'out' && d.job.output_shared !== false, 'the synced location')
  }
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

// ---- Languages ----
const LANG_DIR = new URL('../../skills/dispatch-tasks/scripts/agent_fleet/lang/', import.meta.url)
const uiPack = (code: string): Record<string, string> => JSON.parse(readFileSync(new URL(code + '/ui.json', LANG_DIR), 'utf8'))
const stampIn = (code: string, at: string) => new Intl.DateTimeFormat(code, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'UTC' }).format(new Date(at))
// The viewer's own language is chosen in the settings tab ('' = follow the run); afterwards the scene is back on its tab
const setLanguage = async (code: string) => {
  const tab = await page.locator('[role=tab][aria-selected=true]').getAttribute('id')
  await page.keyboard.press('Escape'); await page.click('#tab-prefs'); await page.locator('#lang-menu').selectOption(code); await frame()
  if (tab && tab !== 'tab-prefs') { await page.click('#' + tab); await frame() }
}
// The language the page is drawn in
const shownLanguage = (p: Page = page) => p.evaluate(() => document.documentElement.dataset.lang || '')
// Whether the page shows the texts of a pack, and dates in the format of its language code
async function languageProblems (what: string, pack: Record<string, string>, code: string, p = page) {
  const want = { tab: pack['ui.tab.tasks.label'], state: pack['ui.state.pending.label'], updated: T(pack['ui.app.updated'].replace('{time}', stampIn(code, mock.status().generated))), document: Intl.NumberFormat.supportedLocalesOf([code])[0] || 'en', menu: code }
  let got = {}
  const same = () => JSON.stringify(got) === JSON.stringify(want)
  await until(async () => {
    got = await p.evaluate(() => {
      const T = (s: string | null | undefined) => (s || '').replace(/\s+/g, ' ').trim()
      return { tab: T(document.querySelector<HTMLElement>('#tab-tasks')?.innerText), state: T(document.querySelector<HTMLElement>('tbody tr.rowbtn td.pin0')?.innerText), updated: T(document.querySelector<HTMLElement>('.tupd')?.innerText), document: document.documentElement.lang, menu: document.documentElement.dataset.lang }
    })
    return same()
  }, 5000)
  return same() ? [] : [`${what}: the page shows ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`]
}
// The note under the engine choice of the add-worker form for the shell engine, and what the tool wrote for it (msg.*)
const shellEngine = () => mock.status().engines.find((e: Json) => e.name === 'shell')
async function engineNote (code: string) {
  await go('control')
  await page.locator('.cbar button').first().click()
  await page.locator('#engine-field .dd button').click(); await pick(rendered(shellEngine().label, code))
  const text = T(await page.locator('#engine-field .fnote').last().innerText())
  await page.keyboard.press('Escape')
  await go('tasks')
  return text
}

scene('language', 'language: switch between English and Japanese; the choice is kept and requests still work', { prio: { 'ok-05': 0 } }, async r => {
  const EN = uiPack('en')
  const JA = uiPack('ja')
  await visit('tasks')
  r.problems.push(...await languageProblems('at first', EN, 'en'))
  await setLanguage('ja')
  r.problems.push(...await languageProblems('after choosing Japanese', JA, 'ja'))
  if (await page.evaluate(() => localStorage.getItem('agent-fleet:lang')) !== 'ja') r.problems.push('the choice is not saved')
  await looks('language-ja-tasks')
  for (const tab of ['overview', 'control', 'job', 'events', 'ops']) { await go(tab); await looks('language-ja-' + tab) }
  await go('tasks')
  // What the tool wrote follows the language too
  const note = await engineNote('ja')
  if (note !== T(rendered(shellEngine().isolation, 'ja'))) r.problems.push('a text of the tool is not shown in Japanese: ' + note)
  await reload()
  r.problems.push(...await languageProblems('after a reload', JA, 'ja'))
  // A request made in Japanese goes through the same marks
  const high = JA['ui.fleet.priority.high']
  await taskRow('ok-05').locator('.cellbtn').first().click(); await pick(high)
  const seq = await watch(taskProbe('ok-05'), v => v.endsWith('||' + high), { timeout: 40000 })
  if (!seq.at(-1)!.v.endsWith('||' + high) || priorityOf('ok-05') !== 1) r.problems.push('the request made in Japanese is not applied: ' + seq.map(s => s.v).join(' → '))
  if (!seq.some(s => s.v.includes(JA['ui.fleet.mark.wait']))) r.problems.push('the waiting mark is not in Japanese: ' + seq.map(s => s.v).join(' → '))
  await setLanguage('en')
  r.problems.push(...await languageProblems('back in English', EN, 'en'))
  r.problems.push(...await settled())
})

scene('language', 'settings: the top bar has no language menu; the settings tab keeps the viewer\'s own language or follows the run', {}, async r => {
  const en = shippedPack('en'); const ja = shippedPack('ja')
  const fill = (text: string, a: Record<string, string>) => text.replace(/\{(\w+)\}/g, (m, k) => a[k] ?? m)
  const saved = () => page.evaluate(() => localStorage.getItem('agent-fleet:lang'))
  const note = async () => T(await page.locator('#own-language p').innerText())
  try {
    await setLanguage('')
    await go('prefs')
    if (await page.locator('header #lang-menu, header select:not(#run-menu)').count()) r.problems.push('the top bar holds a language menu')
    // The last place of the top bar is the run switcher; with one run it shows that run
    const last = page.locator('header .tools > *').last().locator('#run-menu')
    const runs = await page.locator('#run-menu option').allInnerTexts()
    if (!await last.count() || runs.length !== 1 || T(runs[0]) !== T(mock.status().job.title) || T(await page.locator('#run-menu option:checked').innerText()) !== T(mock.status().job.title)) r.problems.push('the top bar does not end with the switcher showing the one run: ' + runs.join(', '))
    if (T(await page.locator('#tab-prefs .tl').innerText()) !== en['ui.tab.settings.label']) r.problems.push('wrong name of the settings tab: ' + await page.locator('#tab-prefs').innerText())
    const runName = mock.status().i18n.packs[mock.status().i18n.default]?.name
    const first = T(await page.locator('#lang-menu option').first().innerText())
    if (await page.locator('#lang-menu').inputValue() !== '' || first !== fill(en['ui.settings_tab.language_of_run'], { name: runName })) r.problems.push(`without a choice the menu does not show the language of the run: “${first}”`)
    if (await note() !== en['ui.settings_tab.language_note_run'] || await saved() !== null) r.problems.push('wrong note or saved value without a choice: ' + await note() + ' / ' + await saved())
    await looks('settings-follow-run')
    await page.locator('#lang-menu').selectOption('ja'); await frame()
    if (await shownLanguage() !== 'ja' || await saved() !== 'ja' || await note() !== ja['ui.settings_tab.language_note_own']) r.problems.push('choosing a language does not switch and save it: ' + await shownLanguage() + ' / ' + await saved() + ' / ' + await note())
    await looks('settings-own-language')
    await reload()
    if (await shownLanguage() !== 'ja' || !await page.locator('#tab-prefs[aria-selected=true]').count() || await page.locator('#lang-menu').inputValue() !== 'ja') r.problems.push('after a reload the choice or the settings tab is gone')
    // Back to the language of the run: the saved choice is forgotten
    await page.locator('#lang-menu').selectOption(''); await frame()
    if (await shownLanguage() !== mock.status().i18n.default || await saved() !== null || await note() !== en['ui.settings_tab.language_note_run']) r.problems.push('following the run again does not forget the choice: ' + await shownLanguage() + ' / ' + await saved())
  } finally {
    await setLanguage('en')
  }
  await go('tasks')
  r.problems.push(...await settled())
})

scene('language', 'language: a third registered language, its fallback to English, and the order of the defaults', {}, async r => {
  const EN = uiPack('en')
  const XA = Object.fromEntries(Object.entries(EN).map(([k, v]) => [k, pseudo(v)]))
  const packs = mock.status().i18n
  // The pack as the user registered it, and the same pack without the name of the history tab: a pack registered
  // before the tool got new texts lacks them
  const packFile = join(mock.sandbox, 'config', 'lang', PSEUDO + '.json')
  const full = readFileSync(packFile, 'utf8')
  const usual = (language: string) => { mock.settings.language = language; mock.writeSettings() }
  const other = async (locale: string) => {   // the language a new viewer with this browser language gets
    const c = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale, timezoneId: 'UTC' })
    const p = await c.newPage()
    await p.goto(mock.url + '#tasks'); await p.waitForSelector('#tab-tasks', { timeout: 30000 })
    await pause(600)
    const code = await shownLanguage(p)
    await c.close()
    return code
  }
  try {
    await visit('tasks')
    await go('prefs')
    const options = (await page.locator('#lang-menu option').evaluateAll(o => o.map(x => `${(x as HTMLOptionElement).value}=${x.textContent!.trim()}`))).slice(1)
    await go('tasks')
    if (options.join() !== Object.entries<Json>(packs.packs).map(([code, p]) => `${code}=${p.name}`).join()) r.problems.push('the menu does not list the packs of the status: ' + options.join(', '))
    await setLanguage(PSEUDO)
    r.problems.push(...await languageProblems('after choosing the third language', XA, PSEUDO))
    await looks('language-third')
    // Texts the pack lacks come from English; texts of the tool in the pack are used
    const some = JSON.parse(full)
    for (const k of Object.keys(some.messages)) if (k.startsWith('ui.tab.events')) delete some.messages[k]
    writeFileSync(packFile, JSON.stringify(some))
    await configured(d => !('ui.tab.events.label' in d.i18n.packs[PSEUDO].messages), 'the pack without some texts')
    const tabs = await page.locator('#tab-events, #tab-ops').allInnerTexts()
    if (tabs.map(T).join() !== [EN['ui.tab.events.label'], XA['ui.tab.ops.label']].join()) r.problems.push('a text missing from the pack does not fall back to English: ' + tabs.join(', '))
    const note = await engineNote(PSEUDO)
    if (note !== T(pseudo(rendered(shellEngine().isolation)))) r.problems.push('a text of the tool is not shown in the third language: ' + note)
    // Without a saved choice the default of the status is used: the language of the machine's settings
    usual(PSEUDO)
    await configured(d => d.i18n.default === PSEUDO, 'the default language in the status')
    await page.evaluate(() => localStorage.clear())
    await visit('tasks')
    r.problems.push(...await languageProblems('with the default of the status', XA, PSEUDO))
    if (await other('ja-JP') !== PSEUDO) r.problems.push('the default of the status does not come before the browser language')
    // A saved choice comes before the default of the status
    await setLanguage('ja')
    await reload()
    if (await shownLanguage() !== 'ja') r.problems.push('the saved choice does not come before the default of the status')
    // Without both, the browser language decides; a language without a pack gives English
    overlay({ i18n: { ...mock.status().i18n, default: 'xx' } })   // put over the status: the tool does not name a language it has no pack for
    await published(d => d.i18n.default === 'xx', 'a default without a pack')
    const [ja, fr] = [await other('ja-JP'), await other('fr-FR')]
    if (ja !== 'ja' || fr !== 'en') r.problems.push(`the browser language is not used: ja-JP gives ${ja}, fr-FR gives ${fr}`)
  } finally {
    writeFileSync(packFile, full)
    usual('en')
    overlay({ i18n: undefined })
    await configured(d => d.i18n.default === 'en' && 'ui.tab.events.label' in d.i18n.packs[PSEUDO].messages, 'the usual languages')
    await page.evaluate(() => localStorage.clear())
    await visit('tasks')
  }
  r.problems.push(...await languageProblems('at the end', EN, 'en'))
  r.problems.push(...await settled())
})

// ---- Optional items and engines ----

scene('language', 'settings: the owner sets the language of the run for everyone; the page follows unless the viewer chose a language', {}, async r => {
  const packs = () => mock.status().i18n
  const before = packs().default
  const to = async (code: string) => { await page.locator('#run-lang-menu').selectOption(code); await frame() }
  try {
    await setLanguage('')
    await go('prefs')
    const options = await page.locator('#run-lang-menu option').evaluateAll(o => o.map(x => (x as HTMLOptionElement).value))
    const beforeName = packs().packs[before].name
    if (packs().run !== null || await page.locator('#run-lang-menu').inputValue() !== '' || options.join() !== ['', ...Object.keys(packs().packs)].join() || T(await page.locator('#run-lang-menu option').first().innerText()) !== U('ui.settings_tab.run_language_default_now', { name: beforeName })) r.problems.push(`without a language set for the run the menu does not show its default and the registered languages: “${await page.locator('#run-lang-menu option:checked').innerText()}” of ${options.join()}`)
    if (T(await page.locator('#run-language p').innerText()) !== U('ui.settings_tab.run_language_note')) r.problems.push('wrong note under the run language')
    await to(PSEUDO)
    if (!await page.locator('#run-lang-menu').isDisabled() || !await until(() => !!mock.openOps().length || !!replyTo(mock.owner, o => o.kind === 'run.set'), 5000, 50)) r.problems.push('the change was not sent as a request, or the menu stays usable while it waits')
    await looks('settings-run-language-sent')
    // The tool applies the request, and the next status names the language
    if (!await until(() => packs().default === PSEUDO, 60000, 150)) r.problems.push('the status does not name the new language: ' + packs().default)
    const sent = replyTo(mock.owner, o => o.kind === 'run.set')
    if (sent?.state !== 'applied' || sent?.args?.language !== PSEUDO) r.problems.push('wrong request or reply: ' + JSON.stringify(sent ?? null))
    if (!await until(async () => await shownLanguage() === PSEUDO && !await page.locator('#run-lang-menu').isDisabled() && await page.locator('#run-lang-menu').inputValue() === PSEUDO, 30000, 150)) r.problems.push('the page does not follow the new language of the run: ' + await shownLanguage())
    await looks('settings-run-language-applied')
    // A viewer's own choice still comes first
    await page.locator('#lang-menu').selectOption('ja'); await frame()
    if (await shownLanguage() !== 'ja' || await page.locator('#run-lang-menu').inputValue() !== PSEUDO) r.problems.push('the own choice does not come before the language of the run')
    await page.locator('#lang-menu').selectOption(''); await frame()
    await go('ops')
    if (!await until(async () => T(await opsText()).includes(pseudo(U('ui.op_kind.run.set'))), 10000, 150)) r.problems.push('the requests tab does not list the change')
    await go('prefs')
    // Back to the default of the run: the request carries an empty language, and the status no longer names one for the run
    if (packs().run !== PSEUDO || T(await page.locator('#run-lang-menu option').first().innerText()) !== pseudo(U('ui.settings_tab.run_language_default'))) r.problems.push('with a language set, the status or the first choice is wrong: ' + packs().run + ' / ' + await page.locator('#run-lang-menu option').first().innerText())
    await to('')
    if (!await until(() => packs().run === null && packs().default === before, 60000, 150)) r.problems.push('the language of the run was not cleared: ' + JSON.stringify([packs().run, packs().default]))
    const cleared = replyTo(mock.owner, o => o.kind === 'run.set' && o.args?.language === '')
    if (cleared?.state !== 'applied') r.problems.push('wrong reply to the clearing request: ' + JSON.stringify(cleared ?? null))
    if (!await until(async () => await shownLanguage() === before && await page.locator('#run-lang-menu').inputValue() === '' && !await page.locator('#run-lang-menu').isDisabled(), 30000, 150)) r.problems.push('the page does not return to the default of the run: ' + await shownLanguage())
  } finally {
    if (packs().run !== null) {
      await synced()
      await op('run.set', 'language=')
      await showing(d => d.i18n.run === null, 'the run without a language of its own')
    }
    await setLanguage('en')
  }
  await go('tasks')
  r.problems.push(...await settled())
})

scene('additions', 'UI items: overview cards, task column and details, worker details, in every format', {}, async r => {
  const text = (at: string) => page.locator(at).first().innerText().then(T)
  // The items as a person registers them: in the settings of the machine, and one in a file of a plugin folder.
  // A value is a template (filled from the run, a task's vars or a worker) or what a command prints
  const asKey = 'msg.engine.field.account'   // a label written as the key of a text in the language packs
  const prints = (values: unknown) => `printf '%s' '${JSON.stringify(values)}'`
  const settings = [
    { id: 'backlog', where: 'overview', label: asKey, format: 'number', value: '12345' },
    { id: 'coverage', where: 'overview', label: 'Coverage', format: 'percent', value: '87.5' },
    { id: 'board', where: 'overview', label: { en: 'Review board', [PSEUDO]: 'Board (third language)' }, format: 'link', value: 'https://board.example.com/r/{run_id}', text: 'Board 1' },
    { id: 'health', where: 'overview', label: 'Health', format: 'badge', value: 'steady' },
    { id: 'note', where: 'overview', label: 'Note', format: 'text', value: 'Checked by hand' },
    { id: 'reviewer', where: 'task', label: 'Reviewer', format: 'text', value: '{reviewer}' },
    { id: 'score', where: 'task', label: { en: 'Score' }, format: 'percent', value: '{score}' },
    { id: 'ticket', where: 'task', label: 'Ticket', format: 'link', value: 'https://tickets.example.com/{ticket}', text: '{ticket}' },
    { id: 'seat', where: 'worker', label: 'Seat', format: 'badge', command: prints({ worker: { 'w-alpha': 'A-1' } }), every: 1 }
  ]
  const inPlugin = join(mock.plugins, 'ui', 'throughput.yaml')
  const count = settings.length + 1
  const check = async (what: string, at: string, want: string) => { const got = await text(at).catch(() => 'none'); if (got !== want) r.problems.push(`${what}: "${got}", expected "${want}"`) }
  try {
    await visit('overview')
    if (await page.locator('#ui-items').count()) r.problems.push('the overview has an items section without items')
    mock.settings.ui_items = settings
    writeFileSync(inPlugin, JSON.stringify({ id: 'throughput', where: 'worker', label: 'msg.engine.field.model', format: 'number', command: prints({ worker: { 'w-alpha': 1234.5 } }), every: 1 }))   // JSON is also YAML
    mock.writeSettings()
    await configured(d => d.ui_items.defs.length === count && d.ui_items.values.worker['w-alpha']?.throughput === 1234.5 && d.ui_items.values.worker['w-alpha']?.seat === 'A-1', 'UI items in the status')
    const real = mock.status().ui_items
    // Overview: one card per item, in the order of the definitions
    const cards = await page.locator('#ui-items .uicard').evaluateAll(c => c.map(x => `${(x as HTMLElement).dataset.item}: ${x.querySelector<HTMLElement>('.uic-l')!.innerText.trim()} = ${x.querySelector<HTMLElement>('.uic-v')!.innerText.trim()}`))
    const wantCards = [`backlog: ${rendered({ t: asKey })} = 12,345`, 'coverage: Coverage = 87.5%', 'board: Review board = Board 1', 'health: Health = steady', 'note: Note = Checked by hand']
    if (cards.join(' | ') !== wantCards.join(' | ')) r.problems.push('wrong cards on the overview: ' + cards.join(' | '))
    if (await page.locator('#ui-items [data-item=board] a').getAttribute('href') !== 'https://board.example.com/r/' + mock.run) r.problems.push('the link item is not a link')
    if (!await page.locator('#ui-items [data-item=health] [data-format=badge]').count()) r.problems.push('the badge item is not drawn as a badge')
    await page.locator('#ui-items').scrollIntoViewIfNeeded()
    await looks('ui-items-overview', '#ui-items')
    // Tasks: one column per item, and the same values in the details
    await go('tasks')
    const heads = await page.locator('thead th[data-item]').evaluateAll(h => h.map(x => `${(x as HTMLElement).dataset.item}: ${(x as HTMLElement).innerText.trim()}`))
    if (heads.join() !== 'reviewer: Reviewer,score: Score,ticket: Ticket') r.problems.push('wrong item columns: ' + heads.join(', '))
    const cell = (id: string, item: string) => `tbody tr.rowbtn:has(td.pin1:text-matches("^${id}(\\\\s|$)")) td[data-item=${item}]`
    await check('text item of ok-01', cell('ok-01', 'reviewer'), 'R. Example')
    await check('percent item of ok-01', cell('ok-01', 'score'), '92%')
    await check('link item of ok-01', cell('ok-01', 'ticket') + ' a[href="https://tickets.example.com/T-1"]', 'T-1')
    await check('item of a task without values', cell('ok-03', 'score'), '—')
    await looks('ui-items-tasks')
    await page.locator(cell('ok-01', 'ticket') + ' a').evaluate(a => a.addEventListener('click', e => e.preventDefault()))
    await page.locator(cell('ok-01', 'ticket') + ' a').click()
    await sleep(300)
    if (await page.locator('aside .side-body').count()) r.problems.push('following a link item opened the task details')
    await taskRow('ok-01').locator('td.pin1').click(); await opened()
    await check('text item in the task details', 'aside dd[data-item=reviewer]', 'R. Example')
    await check('percent item in the task details', 'aside dd[data-item=score]', '92%')
    await check('link item in the task details', 'aside dd[data-item=ticket] a[href="https://tickets.example.com/T-1"]', 'T-1')
    await page.locator('aside dd[data-item=ticket]').scrollIntoViewIfNeeded()
    await looks('ui-items-task-details', 'aside dd[data-item=ticket]')
    await page.keyboard.press('Escape')
    // Workers: fields in the details
    await go('control')
    await runnerRow('w-alpha').locator('td').first().click(); await opened()
    await check('badge item in the worker details', 'aside dd[data-item=seat] [data-format=badge]', 'A-1')
    await check('number item in the worker details', 'aside dd[data-item=throughput]', '1,234.5')
    if (!await page.locator('aside dt', { hasText: rendered({ t: 'msg.engine.field.model' }) }).count()) r.problems.push('the label written as a message is not shown in the worker details')
    await page.locator('aside dd[data-item=seat]').scrollIntoViewIfNeeded()
    await looks('ui-items-worker-details', 'aside dd[data-item=seat]')
    await page.keyboard.press('Escape')
    await runnerRow('w-beta').locator('td').first().click(); await opened()
    await check('item of a worker without values', 'aside dd[data-item=seat]', '—')
    await page.keyboard.press('Escape')
    // Labels follow the language: a message, a text per language, and a plain text that stays
    await go('overview')
    await setLanguage(PSEUDO)
    const labels = await page.locator('#ui-items .uic-l').allInnerTexts()
    if (labels.map(T).join(' | ') !== [rendered({ t: asKey }, PSEUDO), 'Coverage', 'Board (third language)', 'Health', 'Note'].join(' | ')) r.problems.push('labels in the third language: ' + labels.join(' | '))
    await setLanguage('en')
    // Values the tool never writes are put over the status (it drops a link that is not https, and an empty text):
    // the page must show them as text all the same
    overlay({ ui_items: { ...real, values: { ...real.values, task: { ...real.values.task, 'ok-02': { reviewer: '', ticket: { url: 'javascript:alert(1)', text: 'not a link' } } } } } })
    await published(d => d.ui_items.values.task['ok-02']?.ticket, 'values put over the status')
    await go('tasks')
    await check('empty text item of ok-02', cell('ok-02', 'reviewer'), '—')
    await check('link item of ok-02 that is not https', cell('ok-02', 'ticket'), 'not a link')
    if (await page.locator(cell('ok-02', 'ticket') + ' a').count()) r.problems.push('a value that is not an https URL became a link')
  } finally {
    delete mock.settings.ui_items
    rmSync(inPlugin, { force: true })
    mock.writeSettings()
    overlay({ ui_items: undefined })
    await configured(d => !d.ui_items.defs.length, 'the status without UI items')
    await page.evaluate(() => localStorage.clear())
  }
  await visit('tasks')
  if (await page.locator('thead th[data-item]').count()) r.problems.push('item columns remain without items')
  r.problems.push(...await settled())
})

scene('additions', 'engines: the add-worker form comes from the engines in the status, with an unavailable engine', {}, async r => {
  const form = page.locator('aside')
  const engine = async (name: string) => { await page.locator('#engine-field .dd button').click(); if (name) await pick(name) }
  const submit = form.locator('.pfoot button.primary')
  // The engines the tool reports: the built-in ones, and two that a plugin folder of the mock declares (server.ts):
  // "Robot arm", whose program is not installed, and "Crane", with a number field and a choice field
  const spec = (name: string) => mock.status().engines.find((e: Json) => e.name === name)
  const sidecar = rendered(spec('sidecar').label)
  const account = rendered(spec('sidecar').fields.find((f: Json) => f.key === 'account').label)
  try {
    await mock.cliAs(mock.far, 'tend')
    await configured(d => d.engines.find((e: Json) => e.name === 'sidecar')?.hosts['pc-far'], 'the engines of the second machine')
    if (spec('sidecar').hosts['pc-far'].available !== false || spec('sidecar').hosts['pc-mock'].available !== true) r.problems.push('the status does not tell the machines apart: ' + JSON.stringify(spec('sidecar').hosts))
    await go('control')
    await page.locator('.cbar button', { hasText: U('ui.control_tab.add_worker') }).click()
    await form.locator('input.field').first().fill('w-side')
    await form.locator('.dd button').first().click(); await pick('pc-mock')
    await engine('')
    const options = (await page.locator('.dd-list [role=option]').allInnerTexts()).map(T)
    const listed = mock.status().engines
    if (options.length !== listed.length || options.some((o, i) => !o.startsWith(rendered(listed[i].label)))) r.problems.push('the engine choice does not list the engines of the status: ' + options.join(' | '))
    if (options.some((o, i) => o.includes(U('ui.fleet.engine.unavailable_short')) !== (listed[i]?.hosts['pc-mock']?.available === false)) || !options.some(o => o.includes(U('ui.fleet.engine.unavailable_short')))) r.problems.push('the unavailable engine is not marked: ' + options.join(' | '))
    // The icon comes from the status; a name that is not an icon, or none, gives the generic icon
    const icons = await page.locator('.dd-list [role=option]').evaluateAll(o => o.map(x => (x.querySelector('svg')?.getAttribute('class') || '').split(' ').find(c => c.startsWith('lucide-') && c !== 'lucide-icon') || 'none'))
    const iconOf = (name: string) => icons[listed.findIndex((e: Json) => e.name === name)]
    if (iconOf('shell') !== 'lucide-square-terminal' || iconOf('robot') !== 'lucide-bot' || iconOf('crane') !== 'lucide-bot') r.problems.push('the engine icons do not follow the status: ' + icons.join(', '))
    await looks('engines-choice')
    // An engine the machine reported as unavailable: the reason is shown and the worker cannot be added
    await pick('Robot arm')
    const why = T(await page.locator('#engine-field').innerText())
    const reason = T(rendered(spec('robot').hosts['pc-mock'].reason))
    if (!why.includes(U('ui.fleet.error.engine_unavailable', { engine: 'Robot arm', host: 'pc-mock' })) || !reason || !why.includes(reason)) r.problems.push('the reason for the unavailable engine is not shown: ' + why)
    if (await submit.getAttribute('aria-disabled') !== 'true') r.problems.push('a worker with an unavailable engine can be added')
    await looks('engines-unavailable', '#engine-field')
    // Each machine reports its own engines: on the second machine the program of one engine is missing
    await form.locator('.dd button').first().click()
    await page.locator('.dd-list [role=option]').last().click()   // a machine that has no worker in the run yet is typed in
    await form.locator('input.field').nth(1).fill('pc-far')
    await engine('')
    const far = (await page.locator('.dd-list [role=option]').allInnerTexts()).map(T)
    if (!far.some(o => o.startsWith(sidecar) && o.includes(U('ui.fleet.engine.unavailable_short'))) || far.some(o => o.startsWith(rendered(spec('shell').label)) && o.includes(U('ui.fleet.engine.unavailable_short')))) r.problems.push('the engines of the second machine are not marked by what it reported: ' + far.join(' | '))
    await pick(sidecar)
    const farWhy = T(rendered(spec('sidecar').hosts['pc-far'].reason))
    if (!farWhy || !T(await page.locator('#engine-field').innerText()).includes(farWhy)) r.problems.push('the reason of the second machine is not shown: ' + T(await page.locator('#engine-field').innerText()))
    await form.locator('.dd button').first().click(); await pick('pc-mock')
    // The fields of an engine: a number and a choice
    await engine('Crane')
    if (await form.locator('dd[data-field]').count() !== 2 || !await form.locator('dd[data-field=grip] .dd button').count()) r.problems.push('the fields of the engine are not shown')
    await form.locator('dd[data-field=grip] .dd button').click()
    const grips = (await page.locator('.dd-list [role=option]').allInnerTexts()).map(T)
    if (grips.join() !== 'soft,firm') r.problems.push('wrong options of the choice field: ' + grips.join(', '))
    await page.keyboard.press('Escape')
    await form.locator('dd[data-field=speed] input').fill('fast'); await form.locator('dd[data-field=speed] input').blur()
    if (!await form.locator('dd[data-field=speed] .ferr').count()) r.problems.push('a number field accepts text')
    // A required text field, and the note on how the engine isolates a worker
    await engine(sidecar)
    if (!await form.locator('dd[data-field=account] input').count() || !await form.locator('dt', { hasText: account }).count()) r.problems.push('the text field of the engine is not shown')
    if (!T(await page.locator('#engine-field').innerText()).includes(T(rendered(spec('sidecar').isolation)))) r.problems.push('the isolation note of the engine is not shown')
    if (await submit.getAttribute('aria-disabled') !== 'true') r.problems.push('a required field of the engine can be left empty')
    await submit.click({ force: true })
    if (!(await form.locator('dd[data-field=account]').innerText()).includes(U('ui.fleet.error.field_required', { name: account }))) r.problems.push('no message for the empty required field: ' + await form.locator('dd[data-field=account]').innerText())
    await form.locator('dd[data-field=account] input').fill('team-a')
    await looks('engines-fields', 'aside dd[data-field=account]')
    // A machine that has not reported its engines
    await form.locator('.dd button').first().click()
    await page.locator('.dd-list [role=option]').last().click()
    await form.locator('input.field').nth(1).fill('pc-new')
    if (!(await page.locator('#engine-field').innerText()).includes(U('ui.add_worker.engine_unknown'))) r.problems.push('no note for a machine that has not reported its engines')
    await form.locator('.dd button').first().click(); await pick('pc-mock')
    await flow(r, {
      act: async () => { await submit.click() },
      probe: runnerProbe('w-side'),
      expect: [U('ui.worker_state.adding.label'), U('ui.worker_state.idle.label')],
      final: v => v.startsWith(U('ui.worker_state.idle.label') + '||')
    })
    const w = mock.status().runners.find((x: Json) => x.name === 'w-side')
    if (w?.engine !== 'sidecar' || w.account !== 'team-a') r.problems.push('the request did not carry the engine and its field: ' + JSON.stringify(w))
    if (!T(await runnerRow('w-side').innerText()).includes(sidecar) || !T(await runnerRow('w-side').innerText()).includes('team-a')) r.problems.push('the worker row does not show the engine with its field: ' + T(await runnerRow('w-side').innerText()))
    await runnerRow('w-side').locator('td').first().click(); await opened()
    if (T(await form.locator('dd[data-field=account]').innerText()) !== 'team-a') r.problems.push('the worker details do not show the field of the engine')
    await page.keyboard.press('Escape')
    // Another list of engines changes the form; a worker of an engine not listed keeps its name. It is put over the
    // status: a machine always lists the engines of its own workers
    overlay({
      engines: [{
        name: 'winch',
        label: { en: 'Winch' },
        reads_usage: false,
        measures_cost: false,
        icon: null,
        fields: [{ key: 'speed', label: 'Speed', type: 'number', required: true }, { key: 'grip', label: { t: 'msg.engine.field.model' }, type: 'select', options: [{ value: 'soft', label: 'Soft' }, { value: 'firm', label: 'Firm' }], required: false }],
        isolation: 'Runs in a cage.',
        hosts: { 'pc-mock': { available: true, reason: '' } }
      }]
    })
    await published(d => d.engines.length === 1, 'another engine list')
    if (!(await runnerRow('w-alpha').innerText()).includes('shell')) r.problems.push('a worker of an engine not listed does not show the engine name')
    await page.locator('.cbar button', { hasText: U('ui.control_tab.add_worker') }).click()
    await form.locator('.dd button').first().click(); await pick('pc-mock')
    await engine('')
    const winch = (await page.locator('.dd-list [role=option]').allInnerTexts()).map(T)
    await pick('Winch')
    if (winch.join() !== 'Winch' || await form.locator('dd[data-field]').count() !== 2 || !(await page.locator('#engine-field').innerText()).includes('Runs in a cage.')) r.problems.push('the form does not follow the new engine list: ' + winch.join(', '))
    await form.locator('dd[data-field=grip] .dd button').click()
    const labelled = (await page.locator('.dd-list [role=option]').allInnerTexts()).map(T)
    if (labelled.join() !== 'Soft,Firm') r.problems.push('options with labels are not shown by their labels: ' + labelled.join(', '))
    await page.keyboard.press('Escape')
    await page.keyboard.press('Escape')
  } finally {
    overlay({ engines: undefined })
    await published(d => d.engines.length > 1, 'the usual engine list')
    await op('worker.release', 'w-side').catch(() => {})
    await showing(d => !d.runners.some((x: Json) => x.name === 'w-side' && !x.released), 'retiring w-side')
  }
  await reload(); await go('control')
  r.problems.push(...await settled())
})

scene('additions', 'worker.add with “Start it once it is added”: the page sends the start request when the worker is listed', {}, async r => {
  const form = page.locator('aside')
  const state = () => mock.status().runners.find((x: Json) => x.name === 'w-go')
  try {
    await go('control')
    await page.locator('.cbar button', { hasText: U('ui.control_tab.add_worker') }).click()
    // The choice is on while the Fleet runs and off while no worker is started
    const started = mock.status().runners.some((x: Json) => x.stopped === false && !x.released)
    if (await form.locator('#start-field input').isChecked() !== started) r.problems.push(`the start choice does not follow the Fleet (a worker is started: ${started})`)
    await form.locator('input.field').first().fill('w-go')
    await form.locator('.dd button').first().click(); await pick('pc-mock')
    await form.locator('.dd button').nth(1).click(); await pick(rendered(mock.status().engines.find((e: Json) => e.name === 'shell').label))
    await form.locator('#start-field input').check()
    if (!T(await form.locator('#start-field').innerText()).includes(U('ui.add_worker.start_now_note'))) r.problems.push('the form does not say when the worker starts: ' + await form.locator('#start-field').innerText())
    await form.locator('.pfoot button.primary').click()
    if (!await until(() => state()?.stopped === false, 60000, 150)) r.problems.push('the added worker was not started: ' + JSON.stringify(state() || null))
    // The start request follows the add: it is sent after the tool listed the worker, never together with the add
    const mine = Object.values<Json>(mock.db.get('status/' + mock.owner)?.data || {}).filter(o => o?.target === 'w-go')
    const [add, start] = ['worker.add', 'worker.start'].map(k => mine.find(o => o.kind === k))
    if (mine.length !== 2 || !add || !start || start.state !== 'applied' || Date.parse(start.at) < Date.parse(add.closed_at)) r.problems.push('wrong requests for the added worker: ' + JSON.stringify(mine.map(o => [o.kind, o.state, o.at, o.closed_at])))
    await synced()
    const chip = (await ui()).runners['w-go']?.chip
    if (!chip || UX('ui.worker_state.idle.label', 'ui.worker_state.adding.label').test(chip)) r.problems.push('the row of the started worker shows: ' + chip)
  } finally {
    if (state()) { await op('worker.stop', 'w-go').catch(() => {}); await op('worker.release', 'w-go').catch(() => {}) }
    await showing(d => !d.runners.some((x: Json) => x.name === 'w-go' && !x.released), 'retiring w-go').catch(() => {})
  }
  await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('additions', 'history: changes of a pin, a worker name and a worker account are listed; a message inside a message is rendered', {}, async r => {
  const en = shippedPack('en')
  const row = (name: string) => mock.status().runners.find((x: Json) => x.name === name)
  try {
    await op('worker.add', 'w-ev', 'host=pc-mock', 'engine=sidecar', 'account=team-a')
    await showing(() => !!row('w-ev'), 'adding w-ev')
    const task = mock.status().tasks.find((x: Json) => x.state === 'pending')
    if (!task) throw new Error('scene preconditions not met: no pending task to pin')
    await op('worker.set', 'w-ev', 'label=Night shift')
    await op('worker.set', 'w-ev', 'account=team-b')
    await op('task.pin', task.id, 'runner=w-ev')
    const whats = ['task.pin_changed', 'worker.renamed', 'worker.account_changed']
    await showing(d => whats.every(w => d.events.some((e: Json) => e.what === w)), 'the three changes in the history')
    for (const e of mock.status().events.filter((e: Json) => whats.includes(e.what))) if (e.text !== '') r.problems.push(`the row of ${e.what} carries a text: ` + JSON.stringify(e.text))
    await synced(); await go('events')
    for (const w of whats) if (!await until(async () => T(await page.locator('main').innerText()).includes(en[`ui.kind.${w}.label`]), 10000, 150)) r.problems.push('the history does not show ' + w)
    await looks('history-changes')
    // The tool refuses an engine that cannot run on the machine; the reason sits inside the result as a message of its own
    // The request comes from the page's viewer (as from another tab), so the reply lands in the requests tab
    mock.db.apply([{ op: 'merge', path: 'requests/' + mock.owner, data: { 'op-noengine-0001': { run: mock.run, kind: 'worker.add', target: 'w-none', args: { host: 'pc-mock', engine: 'robot', concurrency: 1 }, text: '', at: new Date().toISOString() } } }])
    mock.wakeSession('a request written from another tab')
    // The machine named in the request makes the final check when it tends the run
    await until(async () => { await mock.cli('tend').catch(() => {}); return !!replyTo(mock.owner, o => o.id === 'op-noengine-0001' && ['rejected', 'failed'].includes(o.state)) }, 45000, 500)
    const refused = replyTo(mock.owner, o => o.id === 'op-noengine-0001')
    const inner = Object.values<Json>(refused?.result?.a || {}).find(v => v && typeof v === 'object' && v.t)
    if (!inner) r.problems.push('the result of the refused request holds no message inside a message: ' + JSON.stringify(refused?.result ?? null))
    else {
      await go('ops')
      const want = T(rendered(refused.result))
      if (!await until(async () => T(await opsText()).includes(want), 15000, 150)) r.problems.push(`the requests tab does not show “${want}”`)
      if (!want.includes(T(rendered(inner))) || /\{[a-z_]+\}/.test(want)) r.problems.push('the inner message is not filled in: ' + want)
    }
  } finally {
    const task = mock.status().tasks.find((x: Json) => x.pin_runner === 'w-ev')
    if (task) await op('task.pin', task.id).catch(() => {})
    if (row('w-ev')) await op('worker.release', 'w-ev').catch(() => {})
    await showing(() => !row('w-ev') || !!row('w-ev').released, 'retiring w-ev').catch(() => {})
  }
  await go('tasks')
  r.problems.push(...await settled())
})

scene('additions', 'cost: a worker whose engine does not measure cost shows “not measured” and stays out of the totals', {}, async r => {
  const UI = uiPack('en')
  try {
    // A worker of an engine that reports no cost (the status says so in engines[].measures_cost)
    await op('worker.add', 'w-nocost', 'host=pc-mock', 'engine=codex')
    await showing(d => d.runners.some((x: Json) => x.name === 'w-nocost'), 'the added worker')
    if (mock.status().engines.find((e: Json) => e.name === 'codex').measures_cost !== false) r.problems.push('the engine of the check measures cost')
    await go('control')
    await page.waitForSelector('#row-w-nocost', { timeout: 30000 })
    await runnerRow('w-nocost').locator('td').first().click(); await opened()
    const details = T(await page.locator('aside .side-body').innerText())
    if (!details.includes(UI['ui.fleet.cost.not_measured'])) r.problems.push('the worker details do not say that the cost is not measured: ' + details.slice(0, 300))
    await page.keyboard.press('Escape')
    // The cost section appears once some cost is measured, which no engine of the mock does: costs are put over the status,
    // one for a worker that measures and one for the worker that does not (to see that it is left out)
    overlay({
      base: b => ({
        ...b,
        engines: b.engines.map((e: Json) => (e.name === 'shell' ? { ...e, measures_cost: true } : e)),
        runners: b.runners.map((x: Json) => (x.name === 'w-alpha' ? { ...x, cost_usd: 1.25 } : x.name === 'w-nocost' ? { ...x, cost_usd: 9 } : x)),
        totals: { ...b.totals, cost_usd: 1.25 }
      })
    })
    await published(d => d.totals.cost_usd === 1.25 && d.runners.find((x: Json) => x.name === 'w-nocost')?.cost_usd === 9, 'costs in the status')
    await go('overview')
    const rows = (await page.locator('.cbr').allInnerTexts()).map(T)
    const row = (name: string) => rows.find(x => x.includes(name)) || 'none'
    if (!row('w-nocost').includes(UI['ui.overview_tab.not_measured']) || /\d/.test(row('w-nocost').replace('w-nocost', ''))) r.problems.push('the worker that does not measure cost shows an amount: ' + row('w-nocost'))
    if (!row('Mock A').includes('1.25')) r.problems.push('the measured cost of a worker is not shown: ' + row('Mock A'))
    if (!row('pc-mock').includes('1.25') || row('pc-mock').includes('10.25')) r.problems.push('the total of the machine counts the worker that does not measure cost: ' + row('pc-mock'))
    await page.locator('h2.sec', { hasText: UI['ui.overview_tab.cost'] }).locator('.hq, button').first().hover()
    await sleep(300)
    if (!T(await page.locator('body').innerText()).includes(T(UI['ui.fleet.cost.help_unmeasured']))) r.problems.push('the help of the cost section does not explain the workers that are left out')
    await page.locator('.cbr').first().scrollIntoViewIfNeeded()
    await looks('cost-not-measured')
    await page.mouse.move(0, 0)
  } finally {
    overlay({ base: undefined })
    await op('worker.release', 'w-nocost').catch(() => {})
    await showing(d => !d.runners.some((x: Json) => x.name === 'w-nocost' && !x.released) && !d.totals.cost_usd, 'the status without the added costs')
  }
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

scene('additions', 'worker panel: how a worker was stopped, and the cap its machine sets', {}, async r => {
  const row = (name: string) => mock.status().runners.find((x: Json) => x.name === name)
  const field = async (name: string) => T(await page.locator(`aside dd[data-field="${name}"]`).innerText({ timeout: 5000 }).catch(() => ''))
  const panel = async (name: string) => { await page.keyboard.press('Escape'); await go('control'); await runnerRow(name).locator('td').first().click(); await opened() }
  try {
    await op('worker.add', 'w-own', 'host=pc-mock', 'engine=shell')
    await showing(() => !!row('w-own'), 'adding w-own')
    await op('fleet.start')
    await showing(() => row('w-own').stopped === false && row('w-alpha').stopped === false, 'the started Fleet')
    await synced(); await panel('w-own')
    if (await page.locator('aside dd[data-field="stopped-by"]').count()) r.problems.push('a started worker shows how it was stopped')
    // Stopped on its own, then the Fleet is stopped and started: the worker stays stopped
    await op('worker.stop', 'w-own')
    await showing(() => row('w-own').stopped_by === 'worker', 'w-own stopped on its own')
    await op('fleet.stop')
    await showing(() => row('w-alpha').stopped_by === 'fleet' && row('w-own').stopped_by === 'worker', 'the stopped Fleet')
    await synced(); await panel('w-own')
    if (await field('stopped-by') !== U('ui.worker_panel.stopped_by_worker')) r.problems.push('wrong text for a worker stopped on its own: ' + await field('stopped-by'))
    await looks('worker-stopped-on-its-own', 'aside dl')
    await panel('w-alpha')
    if (await field('stopped-by') !== U('ui.worker_panel.stopped_by_fleet')) r.problems.push('wrong text for a worker stopped with the Fleet: ' + await field('stopped-by'))
    await op('fleet.start')
    await showing(() => row('w-alpha').stopped === false, 'the Fleet started again')
    if (row('w-own').stopped !== true || row('w-own').stopped_by !== 'worker') r.problems.push('starting the Fleet changed the worker stopped on its own: ' + JSON.stringify([row('w-own').stopped, row('w-own').stopped_by]))
    await synced(); await panel('w-own')
    if (await field('stopped-by') !== U('ui.worker_panel.stopped_by_worker')) r.problems.push('after the Fleet started, the worker stopped on its own shows: ' + await field('stopped-by'))
    // The owner of the machine sets a cap of their own; the panel shows it next to the cap of the run
    if (await page.locator('aside dd[data-field="cap-local"]').count()) r.problems.push('a machine cap is shown without one')
    mock.settings.usage_cap = { five_hour: 70, seven_day: 80 }; mock.writeSettings()
    await configured(d => JSON.stringify(d.runners.find((x: Json) => x.name === 'w-alpha').usage_cap_local) === JSON.stringify({ five_hour: 70, seven_day: 80 }), 'the cap of the machine in the status')
    await panel('w-alpha')
    const cap = await field('cap-local')
    if (!cap.includes('70') || !cap.includes('80') || !cap.includes(T(U('ui.worker_panel.cap_local_note', { host: 'pc-mock' })))) r.problems.push('wrong display of the cap of the machine: ' + cap)
    await looks('worker-machine-cap', 'aside dl')
  } finally {
    delete mock.settings.usage_cap; mock.writeSettings()
    if (row('w-own')) await op('worker.release', 'w-own').catch(() => {})
    await configured(d => d.runners.every((x: Json) => x.usage_cap_local === 'none') && (!row('w-own') || !!row('w-own').released), 'the status without a machine cap')
  }
  await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('additions', 'workers on an older version: the one that is stopped and the one that is only reported', {}, async r => {
  const field = async (name: string) => T(await page.locator(`aside dd[data-field="${name}"]`).innerText({ timeout: 5000 }).catch(() => ''))
  const panel = async (name: string) => { await page.keyboard.press('Escape'); await go('control'); await runnerRow(name).locator('td').first().click(); await opened() }
  // Every worker of the mock runs this version, so the versions are put over the status
  const versions: Record<string, Json> = {
    'w-alpha': { stopped: true, alive: false, stopped_by: 'version', tool_version: { version: '', state: 'unsupported', needed: '0.4.0' } },
    'w-beta': { tool_version: { version: '0.3.1', state: 'old', needed: '', restart: true } }
  }
  try {
    overlay({ base: b => ({ ...b, old_machines: [{ host: 'pc-lead', version: '' }], runners: b.runners.map((x: Json) => ({ ...x, ...versions[x.name] })) }) })
    await published(d => d.runners.some((x: Json) => x.stopped_by === 'version'), 'the older versions in the status')
    await panel('w-alpha')
    const host = mock.status().runners.find((x: Json) => x.name === 'w-alpha').host
    if (await field('stopped-by') !== T(U('ui.worker_panel.stopped_by_version', { host }))) r.problems.push('wrong text for a worker stopped for its version: ' + await field('stopped-by'))
    if (!(await field('version')).includes(T(U('ui.worker_panel.version_unrecorded')))) r.problems.push('an unrecorded version shows: ' + await field('version'))
    if (!T(await runnerRow('w-alpha').innerText()).includes(T(U('ui.worker_state.stopped_version.label')))) r.problems.push('the list does not say that an update is required')
    await looks('worker-version-stopped', 'aside dl')
    await panel('w-beta')
    if (!(await field('version')).includes('0.3.1')) r.problems.push('the version of an older worker shows: ' + await field('version'))
    if (!(await field('version')).includes(T(U('ui.worker_panel.version_restart', { host })))) r.problems.push('an updated machine is asked for an update: ' + await field('version'))
    await page.keyboard.press('Escape'); await go('overview')
    for (const type of ['version_stopped', 'version_old', 'version_machines']) {
      const row = page.locator('.rowbtn', { hasText: U(`ui.fleet.alert.${type}.title`, { n: 1 }) }).first()
      if (!await row.count()) { r.problems.push('no item needing attention: ' + type); continue }
      await row.click(); await opened()
      await looks('alert-' + type, 'aside .side-body')
      await page.keyboard.press('Escape')
    }
  } finally {
    overlay({ base: undefined })
    await published(d => !d.runners.some((x: Json) => x.stopped_by === 'version'), 'the status without older versions')
  }
  await go('tasks')
  r.problems.push(...await settled())
})

// ---- Folders and files of inputs and outputs ----
const FILES = join(DIR, 'sandbox', SHARED, 'in', 'materials')
const sideBody = () => page.locator('aside .side-body')
const openIn = async (...names: string[]) => {   // from the job tab, open the input folder and select the names in order
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
  await go('job')
  await page.locator('main .cpath button', { hasText: U('ui.job_tab.open_folder') }).first().click()
  for (const name of names) {
    const row = sideBody().locator('.frow', { has: page.locator('.fname', { hasText: name }) }).first()
    await row.waitFor({ timeout: 30000 })
    if (await row.getAttribute('aria-expanded') !== 'true') await row.click()
  }
}
const sideText = async (re: RegExp, timeout = 60000) => {   // wait until the panel text matches re and return the displays seen on the way in order
  const seen: string[] = []
  for (const end = Date.now() + timeout; Date.now() < end; await pause(100)) {
    const t = await sideBody().innerText().catch(() => '')
    if (t !== seen.at(-1)) seen.push(t)
    if (re.test(t)) break
  }
  return seen
}
const opsCount = () => Object.values(mock.db.get('requests/' + mock.owner)?.data || {}).filter(o => (o as Json)?.kind === 'file.open').length

// The word "Japanese" written in Japanese; the text file below holds it in CP932
const CP932_WORD = new RegExp('\u65e5\u672c\u8a9e')

scene('files', 'file: open from the folder tree and show Markdown and text', {}, async r => {
  mkdirSync(join(FILES, 'sub'), { recursive: true })
  writeFileSync(join(FILES, 'readme.md'), '---\ntitle: Settings\n---\n# Heading 1\n\nBody with **emphasis**, an [external link](https://example.com/) and a [relative link](./b.md).\n\n| Col A | Col B |\n|---|---|\n| 1 | 2 |\n\n<script>window.hacked = 1</script><img src=x onerror="window.hacked = 2"><a href="javascript:window.hacked = 3">dangerous link</a><style>body { display: none }</style>\n')
  writeFileSync(join(FILES, 'sub', 'record.txt'), Buffer.from([0x93, 0xfa, 0x96, 0x7b, 0x8c, 0xea, 0x0a]))   // CP932_WORD in CP932
  writeFileSync(join(FILES, 'ledger.xlsx'), 'PK')
  const listed = Object.keys((await ui()).tasks).length
  await openIn('materials')
  const tree = (await sideText(/ledger\.xlsx/)).at(-1)!
  if (!new RegExp('sub\\s*' + UR('ui.file_tree.count.one')).test(tree) || !/readme\.md/.test(tree)) r.problems.push('wrong tree: ' + tree)
  await looks('file-tree', 'aside .frow')
  await sideBody().locator('.frow', { hasText: 'readme.md' }).click()
  const seq = await sideText(/Heading 1/)
  r.seq = seq
  const receiving = UX('ui.file_panel.sending.text', 'ui.file_panel.refreshing')
  if (!seq.some(t => t.includes(U('ui.file_panel.asking.text'))) || !seq.some(t => receiving.test(t)) || !/Heading 1/.test(seq.at(-1)!)) r.problems.push('wrong displays until it opens: ' + seq.join(' → '))
  const found = await page.evaluate(() => ({ hacked: (window as any).hacked, table: !!document.querySelector('.doc table'), bad: document.querySelectorAll('.doc script, .doc img, .doc style, .doc a[href^="javascript"]').length, links: [...document.querySelectorAll('.doc a[href]')].map(a => a.getAttribute('href')) }))
  if (found.hacked || found.bad || !found.table || found.links.join() !== 'https://example.com/') r.problems.push('wrong Markdown display: ' + JSON.stringify(found))
  await looks('file-markdown')
  await sideBody().locator('.seg button', { hasText: U('ui.file_panel.source') }).click()
  if (!/# Heading 1/.test((await sideText(/# Heading 1/, 3000)).at(-1)!)) r.problems.push('the source does not appear')
  await page.locator(`aside button[aria-label="${U('ui.side_panel.back_label')}"]`).first().click()
  await sideBody().locator('.frow', { hasText: 'ledger.xlsx' }).click()
  if (!(await sideBody().innerText()).includes(U('ui.file_panel.binary.title')) || opsCount()) r.problems.push('wrong display of a non-text kind, or its content was requested')
  if (await sideBody().locator('.ptext').innerText() !== PLACE + 'in/materials/ledger.xlsx') r.problems.push('wrong file location')
  await openIn('sub', 'record.txt')
  const text = (await sideText(CP932_WORD)).at(-1)!
  if (!CP932_WORD.test(text) || !/CP932/.test(text)) r.problems.push('cannot read the CP932 text: ' + text)
  if ((await ui()).toast) r.problems.push('just opening a file raised a notice: ' + (await ui()).toast)
  await go('ops')
  if (/file\.open|record\.txt/.test(await opsText())) r.problems.push('the request to open a file appears in the request record')
  // After a reload it returns to the open file. The content reuses the asset already sent
  await go('job'); await sleep(400)   // wait for the open location to be remembered (after 200 ms)
  const bells = mock.doorbells.length
  await reload()
  const again = (await sideText(CP932_WORD, 8000)).at(-1)!
  if (!CP932_WORD.test(again) || mock.doorbells.length !== bells) r.problems.push('after the reload the open file does not come back or was requested again: ' + again)
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  if (listed && Object.keys((await ui()).tasks).length !== listed) r.problems.push('the number of tasks changed')
  r.problems.push(...await settled())
})

scene('files', 'links: the file template word {/parent} is empty for a file directly in the folder and “/folder” below it', {}, async r => {
  mkdirSync(FILES, { recursive: true })
  const TOP = join(FILES, '..', 'top.md')
  writeFileSync(TOP, '# Top\n')
  writeFileSync(join(FILES, 'deep.md'), '# Deep\n')
  // A provider of the tool whose file template uses the word: the viewer of a document library takes the file and its folder
  const SITE = '/sites/team/Shared Documents/in'
  const fileLink = async () => new URL((await sideBody().locator('.cpath a[href]').first().getAttribute('href', { timeout: 15000 }))!).searchParams
  try {
    mock.settings.links = [{ provider: 'sharepoint', root: PLACE + 'in', url: 'https://files.example.com' + SITE }]; mock.writeSettings()
    await configured(d => d.links.input?.file?.includes('{/parent}'), 'links of the input place in the status')
    await openIn('top.md'); await sideText(/Top/)
    const top = await fileLink()
    if (top.get('parent') !== SITE || top.get('id') !== SITE + '/top.md') r.problems.push('wrong link of a file directly in the folder: ' + top)
    await openIn('materials', 'deep.md'); await sideText(/Deep/)
    const deep = await fileLink()
    if (deep.get('parent') !== SITE + '/materials' || deep.get('id') !== SITE + '/materials/deep.md') r.problems.push('wrong link of a file in a folder below: ' + deep)
  } finally {
    delete mock.settings.links; mock.writeSettings()
    await configured(d => !d.links.input, 'the status without links')
    rmSync(TOP, { force: true }); rmSync(join(FILES, 'deep.md'), { force: true })
  }
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('files', 'file: when updated while open it keeps the old content until the new one arrives', {}, async r => {
  mkdirSync(FILES, { recursive: true })
  const path = join(FILES, 'update.txt')
  writeFileSync(path, 'content of the first round\n')
  await openIn('materials', 'update.txt')
  if (!/content of the first round/.test((await sideText(/content of the first round/)).at(-1)!)) r.problems.push('the initial content does not appear')
  const had = mock.assets.size
  await page.clock.install()   // advance the clock to pass the interval for requesting again (2 minutes)
  await page.clock.resume()
  await page.clock.fastForward(130000)
  await sleep(1100)
  writeFileSync(path, 'content of the second round here\n')
  const seq = await sideText(/content of the second round/)
  r.seq = seq
  if (!/content of the second round/.test(seq.at(-1)!)) r.problems.push('the new content does not appear: ' + seq.join(' → '))
  if (!seq.some(t => t.includes(U('ui.file_panel.refreshing')) && /content of the first round/.test(t))) r.problems.push('during the update the old content and the updating notice do not appear')
  if (mock.assets.size > had + 12) r.problems.push('assets keep increasing: ' + mock.assets.size)
  await reload(); await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('file-kinds', 'file: distinguish large / vanished / content not sent / outside the folder / link', {}, async r => {
  mkdirSync(FILES, { recursive: true })
  writeFileSync(join(FILES, 'readme.md'), 'readme')
  writeFileSync(join(FILES, 'large.log'), 'x'.repeat((1 << 20) + 1))
  writeFileSync(join(FILES, 'vanishing.txt'), 'content before removal')
  writeFileSync(join(FILES, '.env'), 'TOKEN=hush-secret')
  writeFileSync(join(FILES, 'image-inside.txt'), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0, 0, 0, 0]))
  symlinkSync(join(mock.sandbox, SHARED, 'def', 'job.yaml'), join(FILES, 'link.yaml'))
  const see = async (name: string, re: RegExp) => {
    await openIn('materials', name)
    const t = (await sideText(re, 40000)).at(-1)!
    if (!re.test(t)) r.problems.push(`wrong display of ${name}: ${t}`)
  }
  await see('large.log', UX('ui.file_panel.large.title'))
  await looks('file-large')
  await see('.env', UX('ui.file_panel.withheld.title'))
  await see('link.yaml', UX('ui.file_panel.link.title'))
  if (opsCount()) r.problems.push('the content was requested for kinds known from the list')
  await see('image-inside.txt', UX('ui.file_panel.binary.title'))
  await see('vanishing.txt', /content before removal/)
  rmSync(join(FILES, 'vanishing.txt'))
  const gone = (await sideText(UX('ui.file_panel.gone.title'))).at(-1)!
  if (!UX('ui.file_panel.gone.title').test(gone)) r.problems.push('wrong display of a vanished file: ' + gone)
  await looks('file-vanished')
  // Asking past the page for files outside the folder or that may contain keys does not deliver the content
  const at = new Date().toISOString()
  const ask = (target: string) => ({ run: mock.run, kind: 'file.open', target, args: {}, text: '', at })
  mock.db.apply([{ op: 'merge', path: 'requests/' + mock.owner, data: { 'op-outside-001': ask('in:../def/job.yaml'), 'op-outside-002': ask('in:materials/link.yaml'), 'op-outside-003': ask('in:materials/.env') } }])
  mock.db.apply([{ op: 'merge', path: 'requests/u_guest', data: { 'op-outside-004': ask('in:materials/readme.md') } }])
  mock.wakeSession('requests for files outside the folder')
  const reply = (id: string, who = mock.owner) => mock.db.get('status/' + who)?.data[id]
  for (const end = Date.now() + 30000; Date.now() < end && !(reply('op-outside-003') && reply('op-outside-004', 'u_guest'));) await sleep(200)
  const states = [1, 2, 3].map(i => reply('op-outside-00' + i)).map(o => `${o?.state}:${o?.why}:${o?.asset}`).join(' ')
  if (states !== 'failed:denied: failed:denied: failed:withheld:') r.problems.push('wrong replies for files outside the folder: ' + states)
  if (reply('op-outside-004', 'u_guest')?.state !== 'rejected') r.problems.push('a request from a non-owner was not rejected')
  if ([...mock.assets].some(id => /hush-secret/.test(JSON.stringify(unpack(readFileSync(mock.blob(id), 'utf8')))))) r.problems.push('the content of .env went into an asset')
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('files', 'file: job-definition values that point to files are file rows, not task names, and nothing overlaps', {}, async r => {
  mkdirSync(FILES, { recursive: true })
  writeFileSync(join(FILES, 'request.md'), '# Request\n')
  const LONG = 'a-folder-with-a-rather-long-name/another-folder-below-it/requests-of-the-week/'
  const outside = (id: string) => `~/work/${LONG}${id}_request.md`
  const row = (id: string) => mock.status().tasks.findIndex((x: Json) => x.id === id)
  const changed = (id: string, vars: Json, after: string[]) => ({ [row(id)]: { ...mock.status().tasks[row(id)], vars, after } })
  // Whether two elements of the panel cover each other
  const overlaps = () => page.evaluate(() => {
    const out: string[] = []
    for (const box of document.querySelectorAll('aside .ev-fix, aside .hr > div, aside .fplace')) {
      const parts = [...box.children].map(x => { const g = document.createRange(); g.selectNodeContents(x); return { text: x.textContent, own: x.getBoundingClientRect(), r: g.getBoundingClientRect() } })
      for (const a of parts) for (const b of parts) if (a !== b && a.r.width && b.r.width && a.r.left < b.r.right - 1 && b.r.left < a.r.right - 1 && a.r.top < b.r.bottom - 1 && b.r.top < a.r.bottom - 1) out.push(`${a.text} / ${b.text}`)
    }
    return out
  })
  const clear = async (what: string) => {
    for (const width of [1440, 700, 390]) {
      await page.setViewportSize({ width, height: 1000 }); await frame()
      const found = await overlaps()
      if (found.length) r.problems.push(`${what}: texts overlap at width ${width}: ` + found.join(', '))
    }
    await page.setViewportSize({ width: 1440, height: 1000 }); await frame()
  }
  try {
    overlay({
      job: { columns: ['request'], column_labels: { request: 'Request' } },
      base: b => ({
        ...b,
        tasks: { ...b.tasks, ...changed('ok-04', { request: outside('ok-04') }, ['ok-05']), ...changed('ok-05', { request: PLACE + 'in/materials/request.md' }, []) },
        events: { ...b.events, rows: [...b.events.rows, ...['ok-04', 'ok-05'].map(id => [new Date().toISOString(), 'w-alpha', 'pc-mock', 'task.resumed', id, ''])] }
      })
    })
    await go('events')
    const history = (id: string) => page.locator('main .evrow', { has: page.locator('button', { hasText: new RegExp(`^${id}$`) }) }).first()
    await history('ok-04').waitFor({ timeout: 15000 })
    await history('ok-04').click(); await opened()
    if (await sideBody().locator('.ev-task .lnk').first().innerText() !== 'ok-04') r.problems.push('a path is used as the name of a task')
    if (await sideBody().locator('.ev-task .fname').innerText() !== 'ok-04_request.md' || await sideBody().locator('.ev-task .cpath button').count() !== 1) r.problems.push('a file outside the folders is not a file row that can be copied')
    await clear('history details')
    await looks('event-file')
    await page.keyboard.press('Escape')
    await history('ok-05').click(); await opened()
    await sideBody().locator('.ev-task .frow', { hasText: 'request.md' }).click()
    if (!/materials\/request\.md/.test((await sideText(/request\.md/, 5000)).at(-1)!)) r.problems.push('a file below the input folder does not open')
    await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
    await go('tasks')
    if (await taskRow('ok-04').locator('.cut', { hasText: /^ok-04_request\.md$/ }).count() !== 1) r.problems.push('the task table does not show the file by its name')
    await taskRow('ok-05').locator('td.pin1').click(); await opened()
    if (!/ok-04/.test(await sideBody().innerText())) r.problems.push('the task that waits for this one is not listed')
    await clear('task details')
    await looks('task-file', 'aside .hr')
    await page.keyboard.press('Escape')
  } finally {
    overlay({ job: undefined, base: undefined })
    await page.setViewportSize({ width: 1440, height: 1000 })
  }
  await reload(); await go('tasks')
  r.problems.push(...await settled())
})

scene('files', 'file: not reaching the session and DB not writable', { written: true }, async r => {
  mkdirSync(FILES, { recursive: true })
  writeFileSync(join(FILES, 'unreached.txt'), 'content that arrived late')
  writeFileSync(join(FILES, 'unwritable.txt'), 'content after writing works')
  mock.config.wake = 'no_session'
  await openIn('materials', 'unreached.txt')
  if (!UX('ui.file_panel.late.title').test((await sideText(UX('ui.file_panel.late.title'), 15000)).at(-1)!)) r.problems.push('the display for not arriving does not appear')
  await looks('file-not-reaching-session')
  mock.config.wake = 'available'
  mock.wakeSession('next time the session runs')
  if (!/content that arrived late/.test((await sideText(/content that arrived late/)).at(-1)!)) r.problems.push('the content that arrived later does not appear')
  mock.config.faults.pageWriteFail = 1
  await openIn('materials', 'unwritable.txt')
  if (!UX('ui.file_panel.unsent.title').test((await sideText(UX('ui.file_panel.unsent.title'), 15000)).at(-1)!)) r.problems.push('the display for not writable does not appear')
  await sideBody().locator('button', { hasText: U('ui.file_panel.reload') }).click()
  if (!/content after writing works/.test((await sideText(/content after writing works/)).at(-1)!)) r.problems.push('loading again does not show it')
  await reload(); await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('outputs', 'file: open from the outputs in the task details', { done: true }, async r => {
  await go('tasks')
  await taskRow('ok-01').locator('td.pin1').click()
  await sideBody().locator('.files .frow', { hasText: 'result.md' }).click()
  if (!/\bok\b/.test((await sideText(/UTF-8[\s\S]*ok/)).at(-1)!)) r.problems.push('the output content does not appear')
  if (await sideBody().locator('.ptext').innerText() !== PLACE + 'out/ok-01/result.md') r.problems.push('wrong output location')
  await page.keyboard.press('Escape')
  await sideBody().locator('.cpath button', { hasText: U('ui.task_panel.show_folder') }).click()
  if (!/result\.md/.test((await sideText(/result\.md/, 15000)).at(-1)!)) r.problems.push('the output folder is not open')
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
  r.problems.push(...await settled())
})

scene('file-kinds', 'non-owner: no operations and only comments can be sent; requests of others are hidden', { ended: true }, async r => {
  const bells = mock.doorbells.length
  mock.config.viewer = { id: 'u_guest', isOwner: false, canEdit: false }
  mock.config.waits = { receipt_ms: 1500 }
  const ownerOnly = new RegExp(['ui.add_worker.start', 'ui.control_tab.fleet_start', 'ui.control_tab.fleet_stop', 'ui.control_tab.worker_start', 'ui.control_tab.worker_stop', 'ui.control_tab.add_worker', 'ui.tasks_tab.add', 'ui.alert_panel.start_fleet', 'ui.alert_panel.start_worker', 'ui.alert_panel.add_worker', 'ui.alert_panel.resolve', 'ui.fleet.menu.close_run'].map(k => `\\b${UR(k)}\\b`).join('|'))
  for (const tab of ['overview', 'tasks', 'control', 'ops']) {
    await visit(tab)
    const found = await page.evaluate(source => [...document.querySelectorAll<HTMLElement>('main button')].filter(b => new RegExp(source).test(b.innerText) || b.matches('.more')).map(b => b.innerText || b.ariaLabel), ownerOnly.source)
    if (found.length) r.problems.push(`the ${tab} tab has owner-only operations: ${found.join(', ')}`)
    const live = await page.evaluate(() => [...document.querySelectorAll<HTMLButtonElement>('main .cellbtn, main input[type=range], main .dd > button')].filter(b => !b.disabled && b.getAttribute('aria-disabled') !== 'true' && b.closest('td')).length)
    if (live) r.problems.push(`the ${tab} tab has ${live} usable selection fields`)
    if (!(await page.locator('.notice').innerText()).includes(U('ui.app.commenter'))) r.problems.push('no explanation for non-owners')
    if (tab === 'control') await looks('non-owner-fleet')
    if (tab === 'ops' && await page.locator('tbody tr').count()) r.problems.push('requests of others are visible')
  }
  // Only the owner sets the language of the run; another viewer keeps the choice of their own language
  await go('prefs')
  if (await page.locator('#run-lang-menu').count() || !await page.locator('#lang-menu').count()) r.problems.push('the settings of a non-owner show the language of the run, or lack their own language')
  await go('tasks')
  await taskRow('ok-02').locator('td.pin1').click()
  await page.locator('#cmt-in').fill('A comment from someone else')
  await looks('non-owner-comment-input')
  await page.locator('.cmtbox button', { hasText: U('ui.comment_box.send') }).click()
  await sleep(2000)   // make sure no message is sent
  if (mock.doorbells.length !== bells) r.problems.push("a non-owner's page sent a message that wakes the session")
  await page.keyboard.press('Escape')
  await go('ops')
  const text = await opsText()
  if (!UX('ui.ops_tab.why_commenter_db', 'ui.fleet.note.guest').test(text)) r.problems.push('no explanation of when it arrives')
  if (!UX('ui.send.paste.viewer_other').test(await pasted())) r.problems.push('no text to send to the owner')
  await looks('non-owner-request-record')
  // Even if an operation request is written past the page, the tool rejects it and replies to the sender
  mock.db.apply([{ op: 'merge', path: 'requests/u_guest', data: { 'op-forged-0001': { run: mock.run, kind: 'fleet.close', target: '', args: {}, text: '', at: new Date().toISOString(), by: mock.owner } } }])
  mock.wakeSession("the owner's session ran")
  // The text of the empty list of processed requests names the states too, so it is left out
  const has = (v: string, state: string) => v.split(U('ui.ops_tab.done_text')).join('').includes(U(`ui.op_state.${state}.label`))
  const seq = await watch(async () => await opsText(), v => has(v, 'rejected') && has(v, 'applied'), { timeout: 40000 })
  if (!has(seq.at(-1)!.v, 'applied')) r.problems.push('the reply to the comment does not arrive')
  const reason = rendered(replyTo('u_guest', o => o.id === 'op-forged-0001')?.result)
  if (!reason || !T(seq.at(-1)!.v).includes(T(reason))) r.problems.push('the reason for rejection does not reach the sender: ' + reason)
  if (mock.status().fleet === 'closed') r.problems.push('a non-owner request closed the run')
  const shared = JSON.stringify([mock.status(), mock.db.dump().filter((d: Json) => d.path.startsWith('runs/') || d.path === 'status/' + mock.owner)])
  if (/A comment from someone else|u_guest/.test(shared)) r.problems.push('the comment or the user ID went into a document of others')
  await looks('non-owner-reply')
})

scene('file-kinds', 'view-only viewer: neither operations nor a comment field', {}, async r => {
  mock.config.viewer = { id: 'u_reader', isOwner: false, canEdit: false, level: 'view', can: { 'data.write': false } }
  await visit('tasks')
  await taskRow('ok-02').locator('td.pin1').click()
  await opened()
  if (await page.locator('#cmt-in').count()) r.problems.push('there is a comment field')
  if (await page.locator('main button.more, aside button.more, aside .cellbtn:not([disabled])').count()) r.problems.push('there are operation buttons')
  if (!(await page.locator('.notice').innerText()).includes(U('ui.app.viewer'))) r.problems.push('no explanation that this is view-only')
  await looks('view-only-task-details')
  await page.keyboard.press('Escape')
  mock.config.viewer = { id: mock.owner, isOwner: true, canEdit: true, level: 'interact', can: { 'data.write': true } }
  mock.config.waits = {}
  await visit('tasks')
  r.problems.push(...await settled())
})

scene('status-assets', 'two runs on one page: switch and send requests only to the selected run', {}, async r => {
  await go('tasks')
  second = await mock.startSecond()
  await sleep(500)   // make sure it does not become selectable
  if (await page.locator('#run-menu option').count() !== 1) r.problems.push('an unregistered run is selectable')
  await mock.cli('page', 'set', '--slug', mock.slug, '--add', second)
  await showSecond()
  const first = taskOf(mock.run, 'ok-02').priority
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await looks('second-run')
  const seq = await watch(taskProbe('ok-02'), v => v === U('ui.state.pending.label') + '||' + U('ui.fleet.priority.high'), { timeout: 40000 })
  if (seq.at(-1)!.v !== U('ui.state.pending.label') + '||' + U('ui.fleet.priority.high')) r.problems.push('not applied to the second run: ' + seq.at(-1)!.v)
  if (taskOf(mock.run, 'ok-02').priority !== first) r.problems.push('the priority in the first run changed')
  if (!page.url().includes('@' + second)) r.problems.push('the URL lacks the run ID: ' + page.url())
  await go('ops')
  if (await page.locator('tbody tr.rowbtn').count() !== 1) r.problems.push('requests of another run are mixed in')
  // Reopening by URL shows the same run
  await reload()
  if (!/Second run/.test(await page.locator('.ttl').innerText())) r.problems.push('reopening shows another run')
  // Each run has its own language: the page is drawn in the language of the run on screen
  try {
    await mock.cli('op', second, 'run.set', 'language=ja')
    if (!await until(async () => await shownLanguage() === 'ja', 60000, 150)) r.problems.push('the page does not follow the language of the second run: ' + await shownLanguage())
    await page.locator('#run-menu').selectOption({ index: 0 }); await frame()
    if (!await until(async () => await shownLanguage() === 'en', 15000, 100)) r.problems.push('the first run is drawn in the language of the second: ' + await shownLanguage())
    await looks('runs-with-languages')
    await page.locator('#run-menu').selectOption({ label: 'Second run' }); await frame()
    if (!await until(async () => await shownLanguage() === 'ja', 15000, 100)) r.problems.push('back on the second run its language is not used: ' + await shownLanguage())
  } finally {
    await mock.cli('op', second, 'run.set', 'language=').catch(() => {})
    if (!await until(async () => await shownLanguage() === 'en', 60000, 150)) r.problems.push('the second run did not return to English')
    await synced()
  }
})

scene('status-assets', 'unregistered run: it leaves the page even while shown and the remaining run is shown', { second: true }, async r => {
  await mock.cli('page', 'set', '--slug', mock.slug, '--remove', second)
  await page.waitForFunction(() => document.querySelectorAll('#run-menu option').length === 1, null, { timeout: 15000 }).catch(() => {})
  await shot('run-unregistered')
  if (await page.locator('#run-menu option').count() !== 1) r.problems.push('the removed run remains among the choices')
  if (/Second run/.test(await page.locator('.ttl').innerText())) r.problems.push('the removed run is still shown')
  if (!UX('ui.fleet.toast.run_removed').test((await ui()).toast)) r.problems.push('the removal is not announced')
  if (mock.db.dump().some((d: Json) => d.path.startsWith('runs/' + second))) r.problems.push('the document of the removed run remains in the DB')
  await go('tasks')
  r.problems.push(...await settled())
})

scene('status-assets', 'number of subscriptions with many runs: stays at 3 as runs increase', {}, async r => {
  const extra = Array.from({ length: 80 }, (_, i) => `many-${String(i).padStart(3, '0')}`)
  const tab = await context.newPage()
  // Wrap the DB of window.claude and count the subscriptions not yet released
  await tab.addInitScript(() => {
    let real: any
    ;(window as any).__subs = new Set()
    const wrap = (path: string, ref: any): any => new Proxy({}, { get: (_, k) => k !== 'onSnapshot' ? (typeof ref[k] === 'function' ? ref[k].bind(ref) : ref[k]) : (...a: unknown[]) => { const key = { path }; (window as any).__subs.add(key); const stop = ref.onSnapshot(...a); return () => { (window as any).__subs.delete(key); stop() } } })
    Object.defineProperty(window, 'claude', { get: () => real, set: (v: any) => { real = { use: async (n: string) => { const x = await v.use(n); return n !== 'db' || !x ? x : { doc: (p: string) => wrap(p, x.doc(p)), collection: (p: string) => wrap(p, x.collection(p)) } } } } })
  })
  const base = mock.db.get(`runs/${mock.run}`).data
  mock.db.apply(extra.map(id => ({ op: 'set', path: 'runs/' + id, data: { ...base, title: 'Run ' + id } })))
  await tab.goto(mock.url + '#tasks'); await tab.waitForSelector('#run-menu'); await ready(tab)
  const subs = () => tab.evaluate(() => [...(window as any).__subs].map((s: { path: string }) => s.path))
  const one = await subs()
  if (one.length !== 3) r.problems.push(`${one.length} subscriptions: ${one.join(', ')}`)
  for (const id of extra.slice(0, 3)) { await tab.locator('#run-menu').selectOption({ label: 'Run ' + id }); await sleep(400) }
  const after = await subs()
  if (after.length !== 3) r.problems.push('subscriptions after switching: ' + after.join(', '))
  await tab.close()
  mock.db.apply(extra.map(id => ({ op: 'delete', path: 'runs/' + id })))
  r.problems.push(...await settled())
})

scene('send-failures', 'page opened as a file: the request survives a reload and the text points to the artifact', { prio: { 'ok-02': 0 } }, async r => {
  mock.core.config.artifact = false
  await reload()
  await go('tasks')
  await taskRow('ok-02').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await go('ops')
  const text = await pasted()
  await looks('page-opened-as-file')
  if (!text.includes(mock.slug) || !text.includes('"target":"ok-02"')) r.problems.push('the text to paste lacks the artifact or the request')
  await reload()
  if (!(await pasted()).includes(JSON.parse(text.split('\n').at(-1)!).id)) r.problems.push('lost on reload')
  await page.locator('tbody tr.rowbtn').first().click()
  await page.locator('aside button', { hasText: U('ui.op_panel.cancel') }).click()
  if (await page.locator('textarea.paste').count()) r.problems.push('the cancelled request remains')
  mock.core.config.artifact = true
  await reload()
  await go('tasks')
  r.problems.push(...await settled())
})

scene('fleet', 'fleet.stop: stop the Fleet', { running: true }, async r => flow(r, {
  tab: 'control',
  act: async () => { await page.locator('.fleet-hero button', { hasText: U('ui.control_tab.fleet_stop') }).click(); await confirmPanel() },
  probe: u => `${u.fleet}|${u.heroBtn}`,
  expect: [U('ui.fleet.state.stopping')],
  final: v => v.includes(U('ui.fleet.state.stopped')) && v.includes(U('ui.control_tab.fleet_start'))
}))

scene('agent', 'failed agent request: show the reason', {}, async r => {
  mock.config.faults.agentFail = 1
  await go('tasks')
  await taskRow('ok-03').locator('td.pin1').click()
  await page.locator('#cmt-in').fill('Checking a failure')
  await flow(r, {
    act: async () => { await page.locator('.cmtbox button', { hasText: U('ui.comment_box.send') }).click() },
    probe: () => page.evaluate(() => (document.querySelector('.clist .citem .cstat')?.textContent || 'none').trim()),
    expect: [U('ui.op_state.requested.label'), U('ui.op_state.failed.label')],
    final: v => v.includes(U('ui.op_state.failed.label'))
  })
  await page.keyboard.press('Escape')
})

scene('send-failures', 'view without the DB (use(db) is null): hand over by pasting', { prio: { 'ok-04': 0 } }, async r => {
  mock.config.db = false
  await reload()
  await go('tasks')
  await taskRow('ok-04').locator('.cellbtn').first().click(); await pick(U('ui.fleet.priority.high'))
  await until(async () => (await ui()).tasks['ok-04'].pend.includes(U('ui.fleet.mark.unsent')), 10000)
  const x = (await ui()).tasks['ok-04']
  if (!x.pend.includes(U('ui.fleet.mark.unsent'))) r.problems.push('no unsent mark: ' + x.pend)
  mock.config.db = true
  // Once the DB is usable and the page is reopened, the kept request can be sent again. Here it is cancelled
  await reload()
  await go('ops')
  await page.locator('tbody tr.rowbtn').first().click()
  await page.locator('aside button', { hasText: U('ui.op_panel.cancel') }).click()
  await go('tasks')
  r.problems.push(...await settled())
})

scene('fleet', 'fleet.refresh: refresh the status from the Fleet menu', {}, async r => {
  await go('control')
  const item = page.locator('.dd-list [role=menuitem]', { hasText: U('ui.op_kind.fleet.refresh') })
  await page.locator('.fleet-hero button.more').click()
  await shot('fleet-menu')
  await item.click()
  if (!await until(async () => await page.locator('.fleet-hero .pend').count() > 0, 5000, 50)) r.problems.push('the Fleet state shows no progress of the request')
  await page.locator('.fleet-hero button.more').click()
  if (await item.getAttribute('aria-disabled') !== 'true') r.problems.push('the item can be pressed again while the request is on its way')
  await page.keyboard.press('Escape')
  if (!await until(() => replyTo(mock.owner, o => o.kind === 'fleet.refresh')?.state === 'applied', 40000, 150)) r.problems.push('the request was not applied')
  // The mark goes away when a status that includes the request arrives
  if (!await until(async () => await page.locator('.fleet-hero .pend').count() === 0, 40000, 150)) r.problems.push('no new status arrived after the request')
  r.problems.push(...await settled())
})

scene('fleet', 'fleet.close: close the run', {}, async r => flow(r, {
  tab: 'control',
  act: async () => { await page.locator('.fleet-hero button.more').click(); await page.locator('.dd-list [role=menuitem]', { hasText: U('ui.fleet.menu.close_run') }).click(); await confirmPanel() },
  probe: u => `${u.fleet}|${u.banner}`,
  expect: [U('ui.fleet.state.closed')],
  final: v => v.includes(U('ui.fleet.state.closed')) && v.includes(U('ui.control_tab.closed'))
}))

// ================= Group process =================
// ---- Added tabs, file openers and replaced labels: all from a plugin folder the machine's settings name ----
const PLUGIN = join(DIR, 'sandbox', 'config', 'tabs-plugin')
// Write the files of the plugin folder, name it in the settings and wait until the status shows it
async function plugin (files: Record<string, string>, shows: (d: Json) => unknown) {
  rmSync(PLUGIN, { recursive: true, force: true })
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(join(PLUGIN, name, '..'), { recursive: true })
    writeFileSync(join(PLUGIN, name), text)
  }
  mock.settings.plugin_dirs = [mock.plugins, PLUGIN]; mock.writeSettings()
  await configured(shows, 'the status with the plugin folder')
}
async function unplug (shows: (d: Json) => unknown) {
  mock.settings.plugin_dirs = [mock.plugins]; mock.writeSettings()
  rmSync(PLUGIN, { recursive: true, force: true })
  await configured(shows, 'the status without the plugin folder')
}
const BUILTIN_TABS = ['overview', 'tasks', 'control', 'job', 'events', 'ops', 'prefs']
const tabIds = () => page.evaluate(() => [...document.querySelectorAll('.tabs [role=tab]')].map(b => b.id.slice(4)))
const selectedTab = () => page.locator('.tabs [role=tab][aria-selected=true]').getAttribute('id')
const ACTION = 'Re-run the check on every flagged task'
const QUALITY = (): Record<string, string> => ({
  'ui/quality.yaml': JSON.stringify([
    { id: 'finished', where: 'overview', label: 'Finished tasks', format: 'number', value: '{done}' },
    { id: 'reviewed_by', where: 'task', label: 'Reviewed by', value: '{reviewer}' },
    { id: 'quality', where: 'tab', label: { en: 'Quality', ja: 'Quality' }, icon: 'BadgeCheck', command: ['cat', join(PLUGIN, 'report.json')], every: 1, blocks: [
      { kind: 'values', items: ['finished', 'no_such_item'] },
      { kind: 'table', rows: 'task', columns: ['id', 'state', 'reviewed_by', 'no_such_column'] },
      { kind: 'table', rows: 'command', id: 'by_author' },
      { kind: 'markdown', id: 'summary' },
      { kind: 'action', label: 'Re-check flagged', text: ACTION }
    ] }
  ]),
  'report.json': JSON.stringify({ tab: {
    by_author: { columns: [{ label: 'Author', format: 'text' }, { label: 'Share', format: 'percent' }], rows: [['Aoki', 92], ['Baba', 40]] },
    summary: '# Summary\n\n**Two** authors.\n\n<script>window.hacked = 1</script><img src=x onerror="window.hacked = 2"><a href="javascript:window.hacked = 3">bad link</a>'
  } })
})
const qualityShown = (d: Json) => d.ui_items.values.tab?.quality?.summary && d.ui_items.values.tab.quality.by_author
const noTabs = (d: Json) => !d.ui_items.tabs

scene('tabs', 'tabs: a status without tabs shows the seven built-in tabs', {}, async r => {
  const ids = await tabIds()
  if (ids.join() !== BUILTIN_TABS.join()) r.problems.push('wrong tabs: ' + ids)
  await visit('x-quality')
  if (await selectedTab() !== 'tab-overview') r.problems.push('the address of a tab that does not exist does not show the overview: ' + await selectedTab())
  await go('tasks')
  r.problems.push(...await settled())
})

scene('tabs', 'tabs: a declared tab appears, draws its blocks and survives a reload', { done: true }, async r => {
  try {
    await plugin(QUALITY(), qualityShown)
    const ids = await tabIds()
    if (ids.join() !== [...BUILTIN_TABS.slice(0, -1), 'x-quality', 'prefs'].join()) r.problems.push('wrong tabs: ' + ids)
    await go('x-quality')
    const main = page.locator('main')
    await main.locator('.md h1', { hasText: 'Summary' }).waitFor({ timeout: 10000 })
    const cards = await main.locator('[data-block=values] .uicard').allInnerTexts()
    if (cards.length !== 1 || !/Finished tasks\s+\d/.test(cards[0])) r.problems.push('wrong values block: ' + cards)
    const rows = main.locator('[data-block=rows] table')
    const head = (await rows.locator('th').allInnerTexts()).join('|')
    if (head !== [U('ui.tasks_tab.id'), U('ui.tasks_tab.state'), 'Reviewed by'].join('|')) r.problems.push('wrong columns of the task table: ' + head)
    if (await rows.locator('tbody tr').count() !== mock.status().tasks.length || !T(await rows.locator('tbody tr').first().innerText()).includes('R. Example')) r.problems.push('wrong rows of the task table')
    const command = T(await main.locator('[data-block=command] table').innerText())
    if (!/Author Share Aoki 92% Baba 40%/.test(command)) r.problems.push('wrong table of the command: ' + command)
    const found = await page.evaluate(() => ({ hacked: (window as any).hacked, bad: document.querySelectorAll('main .md script, main .md img, main .md a[href^="javascript"]').length, strong: document.querySelector('main .md strong')?.textContent }))
    if (found.hacked || found.bad || found.strong !== 'Two') r.problems.push('wrong Markdown display: ' + JSON.stringify(found))
    await looks('tab-quality')
    await reload()
    await main.locator('.md h1', { hasText: 'Summary' }).waitFor({ timeout: 10000 })
    if (await selectedTab() !== 'tab-x-quality' || !page.url().includes('#x-quality')) r.problems.push('the tab does not survive a reload: ' + await selectedTab() + ' ' + page.url())
    // On a narrow screen the tab row scrolls and keeps the selected tab in view
    await page.setViewportSize({ width: 390, height: 800 })
    await reload()
    const inView = await page.evaluate(() => { const t = document.getElementById('tab-x-quality')!.getBoundingClientRect(); return t.left >= -1 && t.right <= innerWidth + 1 })
    if (!inView) r.problems.push('the selected tab is out of view on a narrow screen')
    await page.setViewportSize({ width: 1440, height: 1000 })
  } finally {
    await unplug(noTabs)
  }
  await go('tasks')
  r.problems.push(...await settled())
})

scene('tabs', 'tabs: the action of a tab sends a request shown as pending; a non-owner has no button', {}, async r => {
  try {
    await plugin(QUALITY(), qualityShown)
    const block = () => page.locator('main [data-block=action]')
    await flow(r, {
      tab: 'x-quality',
      act: async () => { await block().locator('button').click() },
      probe: async () => T(await block().innerText()),
      expect: [U('ui.fleet.mark.wait')],
      final: v => v === 'Re-check flagged'
    })
    const sent = Object.values<Json>(mock.db.get('status/' + mock.owner)?.data || {}).filter(o => o?.kind === 'request' && o.text === ACTION && o.state === 'applied')
    if (sent.length !== 1) r.problems.push(`${sent.length} applied requests with the text of the action, expected 1`)
    r.problems.push(...await settled())
    mock.config.viewer = { id: 'u_guest', isOwner: false, canEdit: false }
    await visit('x-quality')
    await page.locator('main .md h1').waitFor({ timeout: 10000 })
    if (await block().count() || await page.locator('main button').count()) r.problems.push('a non-owner sees the button of an action')
  } finally {
    mock.config.viewer = { id: mock.owner, isOwner: true, canEdit: true, level: 'interact', can: { 'data.write': true } }
    await unplug(noTabs)
  }
  await visit('tasks')
  r.problems.push(...await settled())
})

const OUTPUTS = join(DIR, 'sandbox', SHARED, 'out', 'handmade')
const openOutput = async (name: string) => {
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
  await go('job')
  await page.locator('main .cpath button', { hasText: U('ui.job_tab.open_folder') }).nth(1).click()
  for (const part of ['handmade', name]) {
    const row = sideBody().locator('.frow', { has: page.locator('.fname', { hasText: part }) }).first()
    await row.waitFor({ timeout: 30000 })
    if (await row.getAttribute('aria-expanded') !== 'true') await row.click()
  }
}
scene('tabs', 'opener: a .docx in the output folder shows its converted Markdown and the name of the opener', { done: true }, async r => {
  mkdirSync(OUTPUTS, { recursive: true })
  // A .docx is a zip file: binary, which is what an opener is used for
  const zip = (body: string) => Buffer.concat([Buffer.from([0x50, 0x4b, 3, 4, 0, 0, 0, 0]), Buffer.from(body)])
  writeFileSync(join(OUTPUTS, 'report.docx'), zip('body of the report'))
  writeFileSync(join(OUTPUTS, 'large.docx'), Buffer.concat([zip(''), Buffer.alloc(1 << 20)]))
  const binary = async (when: string) => {
    await openOutput('report.docx')
    if (!(await sideText(UX('ui.file_panel.binary.title'), 15000)).at(-1)!.includes(U('ui.file_panel.binary.title'))) r.problems.push(`${when}: the box for a file that is not text does not appear`)
  }
  try {
    await binary('without an opener')
    if (opsCount()) r.problems.push('the content was requested without an opener')
    await plugin({
      'openers/office.yaml': JSON.stringify({ id: 'office', label: { en: 'Office documents' }, match: ['*.docx'], command: ['sh', join(PLUGIN, 'convert.sh')], as: 'markdown' }),
      'convert.sh': 'printf \'# Converted heading\\n\\n\'\nwc -c < "$1"\n'
    }, d => d.job.openers?.length)
    const via = U('ui.file_panel.via', { name: 'Office documents' })
    for (const name of ['report.docx', 'large.docx']) {
      await openOutput(name)
      const text = (await sideText(/Converted heading/)).at(-1)!
      if (!text.includes(via)) r.problems.push(`${name}: the opener is not named: ${text.slice(0, 300)}`)
      if (!await sideBody().locator('.md h1', { hasText: 'Converted heading' }).count()) r.problems.push(`${name}: the Markdown of the opener is not rendered`)
    }
    await looks('file-opener')
  } finally {
    await page.keyboard.press('Escape'); await page.keyboard.press('Escape')
    await unplug(d => !d.job.openers)
  }
  await binary('after the opener is removed')
  rmSync(OUTPUTS, { recursive: true, force: true })
  await page.keyboard.press('Escape'); await page.keyboard.press('Escape'); await go('tasks')
  r.problems.push(...await settled())
})

scene('tabs', "override: a label a plugin's language pack replaces is shown, and goes back when the pack is gone", {}, async r => {
  const label = async () => T(await page.locator('#tab-job .tl').innerText())
  try {
    await plugin({ 'lang/en.json': JSON.stringify({ meta: { code: 'en', name: 'English' }, messages: { 'ui.tab.job.label': 'Work order', 'ui.app.name': 'Paper Mill' } }) }, d => d.i18n.overrides?.en?.['ui.tab.job.label'])
    if (!await until(async () => await label() === 'Work order')) r.problems.push('the replaced label is not shown: ' + await label())
    // the tool's own name, inside other texts
    overlay({ base: b => ({ ...b, old_machines: [{ host: 'pc-lead', version: '0.3.1' }] }) })
    await published(d => d.old_machines.length === 1, 'an older machine in the status')
    await go('overview')
    await page.locator('.rowbtn', { hasText: U('ui.fleet.alert.version_machines.title', { n: 1 }) }).first().click(); await opened()
    const told = T(await page.locator('aside .side-body').innerText())
    if (!told.includes('Update Paper Mill') || told.includes('agent-fleet')) r.problems.push('the text does not use the name the pack gives the tool: ' + told.slice(0, 200))
    await page.keyboard.press('Escape')
  } finally {
    overlay({ base: undefined })
    await published(d => !d.old_machines?.length, 'the status without the older machine')
    await sleep(2000)   // the page takes a status only with a later revision, which counts in seconds
    await unplug(d => !d.i18n.overrides)
  }
  if (!await until(async () => await label() === U('ui.tab.job.label'))) r.problems.push('the label does not go back: ' + await label())
  r.problems.push(...await settled())
})

async function start () {
  mock = await startMock({ dir: DIR, verbose: !!process.env.VERBOSE, ...PACE })
  const mac = process.platform === 'darwin'
  browser = await chromium.launch({ executablePath: process.env.CHROME || (mac ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : 'google-chrome'), headless: true })
  context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: 'en-US', timezoneId: 'UTC' })
  await context.addInitScript(() => {
    // Dismiss the notice that disappears after 5 seconds early (with __fullToast keep its length)
    const real = window.setTimeout
    window.setTimeout = ((fn: TimerHandler, ms?: number, ...a: unknown[]) => real(fn, ms === 5000 && !(window as any).__fullToast ? 1000 : ms, ...a)) as typeof window.setTimeout
  })
  context.on('page', track)
  page = await context.newPage()
  timed(page, 'loading', ['reload', 'goto'])
  timed(page, 'screenshots', ['screenshot'])
  timed(mock, 'direct tool calls', ['cli', 'cliAs'])
  page.on('pageerror', e => pageErrors.push(e.message))
  page.on('console', m => { if (m.type() === 'error' && !/404/.test(m.text())) pageErrors.push(m.text()) })
  await page.goto(mock.url + '#overview')
  await ready()
  await shot('initial-display')
}

async function runScene ({ name, need, fn }: Scene): Promise<Result> {
  const r: Result = { name, ok: true, problems: [], seq: [] }
  const t0 = Date.now()
  const before = { ...spent }
  try {
    const { fullToast, ...rest } = need
    for (const [k, v] of Object.entries(rest)) await (PREPARE[k as keyof typeof PREPARE] as (want: unknown) => Promise<void>)(v)
    if (Object.keys(rest).length) await synced()
    if (fullToast) await page.evaluate(() => { (window as any).__fullToast = true })
    r.prepared = Date.now() - t0
    await fn(r)
    // A record text is a string or a message object; neither a raw object nor a message key may reach the screen
    const raw = (await page.locator('body').innerText().catch(() => '')).match(/\[object Object\]|\{"t":|\bmsg\.[a-z_]+\.[a-z_.]+/)
    if (raw) r.problems.push('a record text is shown raw: ' + raw[0])
    if (fullToast) await page.evaluate(() => { (window as any).__fullToast = false })
  } catch (e) {
    r.problems.push('exception: ' + String((e as Error)?.message || e).split('\n').slice(0, 6).join(' / '))
  }
  r.ok = !r.problems.length
  r.ms = Date.now() - t0
  r.spent = Object.fromEntries(Object.entries(spent).map(([k, v]) => [k, v - (before[k] || 0)]).filter(x => x[1]))
  if (!r.ok) {
    await take('failed-' + name).catch(() => {})
    await restore().catch(e => r.problems.push('exception during cleanup: ' + String((e as Error)?.message || e).split('\n')[0]))
  }
  return r
}

if (process.env.AGENT_FLEET_MOCK_GROUP) {
  let ending = false
  const end = async (code: number) => {
    if (ending) return
    ending = true
    setTimeout(() => process.exit(code), 15000).unref()
    await browser?.close().catch(() => {})
    await mock?.stop().catch(() => {})
    process.exit(code)
  }
  process.on('SIGINT', () => end(2))
  process.on('SIGTERM', () => end(2))
  process.on('disconnect', () => end(2))   // check.ts has finished
  const send = (m: object) => new Promise<void>(resolve => process.connected ? process.send!(m, resolve as any) : resolve())
  try {
    const t0 = Date.now()
    await start()
    await send({ kind: 'ready', ms: Date.now() - t0 })
    const names = JSON.parse(process.env.AGENT_FLEET_MOCK_SCENES!)
    for (const s of scenes.filter(x => names.includes(x.name))) {
      if (ending) break
      await send({ kind: 'result', result: await runScene(s) })
    }
    // Once settled, it must not break later
    if (!ending) {
      await pause(2500)
      const late = pageErrors.splice(0)
      const u = await ui()
      if (u.spinners || u.toast || u.openCount) late.push(`marks ${u.spinners}, pending ${u.openCount || 0}, notice "${u.toast}" remain`)
      if (late.length) await take('failed-end-of-group')
      await send({ kind: 'result', result: { name: 'end of group: the display stays settled', ok: !late.length, problems: late, seq: [], ms: 2500, spent: {} } })
      await send({ kind: 'log', log: mock.log })
    }
  } catch (e) {
    await send({ kind: 'crash', text: String((e as Error)?.stack || e) })
  }
  if (process.env.AGENT_FLEET_MOCK_KEEP === '1' && !ending) await send({ kind: 'keep', url: mock?.url })
  else await end(0)
}
