// Runs the agent-fleet progress page on the artifact runtime stand-in (runtime.ts) against the real tool
// (skills/dispatch-tasks/scripts/agent-fleet), with a ledger, settings and state of its own in a test folder.
// The runtime stand-in serves the page, the DB and the messages; this file plays the agent side:
// - the page: index.html made by `agent-fleet snapshot` (made again on every load)
// - the updater: follows the steps of `agent-fleet page brief` with the real commands
//   (page next -> upload the assets, read the requests in the DB -> page plan -> write the DB -> the next page next
//   confirms; on a version mismatch, page versions)
// - the main session: on a message from the page it calls page poke; on a notice about requests for an agent it
//   answers them with reply
// - assets: the files in sandbox/static/_blob/, which the runtime stand-in serves at /_blob/<id>
// - the periodic step: the real tend, at a fixed interval
// The test folder is made again on every start (agent-fleet-page-mock/sandbox under the temp folder; change it with
// AGENT_FLEET_MOCK_DIR). The real settings, ledger and timers of the machine are never touched.
// Run alone: node server.ts [--port 8765]. Stop with Ctrl+C (the workers it started stop too)
import { spawn, type ChildProcess } from 'node:child_process'
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { deflateSync, inflateSync } from 'node:zlib'
import { startMock as startCore } from './runtime.ts'

const HERE = dirname(fileURLToPath(import.meta.url))
const PACKAGE = resolve(HERE, '../../skills/dispatch-tasks/scripts')
const TOOL = join(PACKAGE, 'agent-fleet')
const SLUG = 'mock-page'
const HOST = 'pc-mock'
const FAR = 'pc-far'
const OWNER = 'u_viewer'
const SESSION = 'mock-session'
// The DB rules the artifact declares. The package's page-capabilities.json is the one place that states them
const RULES = JSON.parse(readFileSync(join(PACKAGE, 'agent_fleet', 'page-capabilities.json'), 'utf8')).db.rules
const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))
const iso = () => new Date().toISOString()

type Json = any
export type Env = Record<string, string | undefined>
export interface CallOptions extends Env { stdin?: string }
export interface Delays { pickup: number, step: number, agent: number, status: number }
export interface Faults { reject: number, fail: number, agentFail: number, opsConflict: number, statusConflict: number, replyLimit?: number, sendError?: number, pageWriteFail?: number }
export interface FleetConfig {
  delays: Delays
  tendEvery: number
  tend: boolean
  status: boolean
  updater: boolean
  waits: Record<string, unknown>
  question: string
  statusSkew: number
  faults: Faults
  [more: string]: any
}
export interface MockOptions { dir?: string, port?: number, verbose?: boolean, delays?: Partial<Delays>, tendEvery?: number, env?: Env }
// What a check puts over the parts the tool wrote, for situations a real run on one machine cannot produce
export interface Extra { links?: Json, ui_items?: Json, engines?: Json, places?: Json, i18n?: Json, job?: Json, base?: (base: Json) => Json }

// ---- Packed text (the contract's `fdz1:` form) ----
export const pack = (value: unknown): string => 'fdz1:' + deflateSync(Buffer.from(JSON.stringify(value)), { level: 6 }).toString('base64')
export function unpack (text: string): Json {
  const s = text.trim()
  return s.startsWith('fdz1:') ? JSON.parse(inflateSync(Buffer.from(s.slice(5), 'base64')).toString('utf8')) : JSON.parse(s)
}

// A pseudo-language made from English: accented letters, same placeholders. The mock registers it as a user's own pack
const ACCENTS: Record<string, string> = { a: 'á', e: 'é', i: 'í', o: 'ó', u: 'ú', c: 'ç', n: 'ñ', y: 'ý', A: 'Á', E: 'É', I: 'Í', O: 'Ó', U: 'Ú', C: 'Ç', N: 'Ñ', Y: 'Ý' }
export const pseudo = (text: unknown): string => String(text).split(/(\{[A-Za-z0-9_]+\})/).map((s, i) => i % 2 ? s : s.replace(/[aeioucnyAEIOUCNY]/g, c => ACCENTS[c])).join('')
export const PSEUDO = 'en-XA'
export const PSEUDO_NAME = 'Pseudo (accented)'
// The shipped texts of a language: every file of its folder merged
export function shippedPack (code: string): Record<string, string> {
  const dir = join(PACKAGE, 'agent_fleet', 'lang', code)
  const all: Record<string, string> = {}
  for (const name of readdirSync(dir).filter(n => n.endsWith('.json')).sort()) Object.assign(all, JSON.parse(readFileSync(join(dir, name), 'utf8')))
  return all
}

// ---- The job of the checks ----
// The engine is a shell command, so a run costs nothing. ng-01 writes a result that fails the done check, so it stops (used to check retrying)
export const JOB = {
  schema: 'agent-fleet.job/1',
  name: 'mock-fleet',
  title: 'Mock run',
  description: 'A run in a test folder, for checking the page from sending a request until the display updates',
  input: { dir: 'shared:in' },
  output: { dir: 'shared:out' },
  tasks: {
    id_pattern: '^[a-z]+-\\d\\d$',
    list: [
      { id: 'ok-01', vars: { name: 'Short task 1', secs: 3, expect: 'ok', reviewer: 'R. Example', score: 92, ticket: 'T-1' } },
      { id: 'ok-02', vars: { name: 'Short task 2', secs: 3, expect: 'ok' } },
      { id: 'ok-03', vars: { name: 'Short task 3', secs: 3, expect: 'ok' } },
      { id: 'ok-04', vars: { name: 'Short task 4', secs: 3, expect: 'ok' } },
      { id: 'ok-05', vars: { name: 'Short task 5', secs: 3, expect: 'ok' } },
      { id: 'ng-01', vars: { name: 'Failing task', secs: 1, expect: 'never' } }
    ]
  },
  order: { sort: ['priority desc', 'id asc'] },
  parallel: { max_total: 2 },
  assignment: { claim_settle_seconds: 0 },
  done: { files: ['result.md'], command: 'grep -qF -- "{expect}" result.md' },
  limits: { timeout_minutes: 5, retries: 0 },
  runners: [
    { name: 'w-alpha', host: HOST, engine: 'shell', concurrency: 1, usage_cap: { five_hour: 90, seven_day: 95 }, label: 'Mock A' },
    { name: 'w-beta', host: HOST, engine: 'shell', concurrency: 1, usage_cap: { five_hour: 90, seven_day: 95 }, label: 'Mock B' }
  ],
  page: { columns: [{ key: 'name', label: 'Name' }] },
  // ok-01 also writes a file whose name needs encoding in a URL; ok-02 writes more files than a status lists, under long names
  engine_command: [
    'sleep {secs}',
    "printf 'ok\\n' > result.md",
    'case {task_id} in',
    "  ok-01) mkdir -p 'report 1' && yes x | head -c 2048 > 'report 1/draft#2 50%?.md' ;;",
    '  ok-02) i=1; while [ $i -le 56 ]; do mkdir -p "report/chapter-$i" && printf \'%s\\n\' "$i" > "report/chapter-$i/an-output-file-with-a-very-long-name_$i.txt"; i=$((i+1)); done ;;',
    'esac',
    ''
  ].join('\n')
}
// Engines a plugin folder declares: one whose program is not installed, and one that runs, with a number and a choice field
const DECLARED_ENGINES = {
  robot: 'name: robot\nlabel: Robot arm\nicon: Bot\nexecutable: robot-arm-that-is-not-installed\ncommand: robot-arm-that-is-not-installed {prompt}\n',
  crane: 'name: crane\nlabel: Crane\nicon: NoSuchIconName\nexecutable: sh\ncommand: sh -c true {prompt}\nfields:\n  - {key: speed, label: Speed, type: number, required: true}\n  - {key: grip, label: Grip, type: select, options: [soft, firm], required: false}\n'
}

// Settings of the mock. delays are in milliseconds. A fault is used up once per count
export function fleetConfig (): FleetConfig {
  return {
    // pickup: from the message until the session acts on it, step: from page plan until the DB write,
    // agent: until the agent answers a request, status: pause after a round that wrote something
    delays: { pickup: 2000, step: 1500, agent: 2500, status: 800 },
    tendEvery: 4000,
    tend: true,               // false: stop the periodic step (requests stay accepted)
    status: true,             // false: do not upload the status (the display update does not come)
    updater: true,            // false: stop the updater (after the round in progress)
    waits: {},                // values that replace the page's wait times (receipt_ms and so on), used from the next load
    question: '',             // the agent asks the user this about a request and goes on once it is emptied
    statusSkew: 0,            // write the status time (generated) this many seconds earlier (the session machine's clock is behind)
    faults: {
      reject: 0,              // break the arguments of the next request before the tool sees it, so that it is rejected
      fail: 0,                // do not hand the next request to the tool; write a failed reply
      agentFail: 0,           // close the next agent request with reply --failed
      opsConflict: 0,         // just before writing replies, pretend another writer wrote (version_mismatch)
      statusConflict: 0       // the same just before writing a status reference
    }
  }
}

// Join the parts into a status (the shape of the parts is the tool's parts.py)
const EVENT_KEYS = ['at', 'runner', 'host', 'what', 'task', 'text']
export function joinStatus (parts: Record<string, string>, read: (id: string) => Json): Json {
  const { count, events: rest, tasks: changed, ...base } = read(parts.base)
  const inOrder = (kind: string) => Object.keys(parts).filter(k => new RegExp(`^${kind}\\d+$`).test(k)).sort((a, b) => +a.slice(1) - +b.slice(1)).map(k => read(parts[k]))
  const tasks: Json[] = Array(count)
  for (const p of inOrder('t')) p.rows.forEach((x: Json, i: number) => { if (p.from + i < count) tasks[p.from + i] = x })
  for (const [i, x] of Object.entries(changed)) tasks[+i] = x
  const events = [...inOrder('e'), rest].flatMap(p => p.rows).map((row: Json[]) => Object.fromEntries(EVENT_KEYS.map((k, i) => [k, row[i]])))
  return { ...base, ...(parts.i18n ? { i18n: read(parts.i18n) } : {}), job: read(parts.job), tasks, events }
}
// Split a status into the parts base, job, i18n and t0 (all tasks, all events in base)
export function splitStatus (d: Json): Record<string, Json> {
  const { job, tasks, events, i18n, ...base } = d
  return {
    ...(i18n ? { i18n } : {}),
    base: { ...base, count: tasks.length, tasks: {}, events: { from: 0, rows: events.map((e: Json) => EVENT_KEYS.map(k => e[k])) } },
    job,
    t0: { from: 0, rows: tasks }
  }
}

export async function startMock (opts: MockOptions = {}) {
  const base = resolve(opts.dir || process.env.AGENT_FLEET_MOCK_DIR || join(tmpdir(), 'agent-fleet-page-mock'))
  const sandbox = join(base, 'sandbox')
  const shared = join(sandbox, 'shared')
  // opts: delays and tendEvery are values of fleetConfig; env replaces environment variables given to the tool (the checks use it to go faster)
  const fleet = fleetConfig()
  Object.assign(fleet.delays, opts.delays)
  if (opts.tendEvery) fleet.tendEvery = opts.tendEvery
  let core: Json = null
  let RUN = ''
  const say = (kind: string, text: string) => core.say(kind, text)

  // ---- The test folder ----
  rmSync(sandbox, { recursive: true, force: true })
  for (const d of ['shared/def', 'shared/in', 'shared/out', 'config/plugins/engines', 'config/plugins/ui', 'state', 'work', 'far/state', 'far/work', 'bin', 'page', 'io', 'static/_blob']) mkdirSync(join(sandbox, d), { recursive: true })
  writeFileSync(join(shared, 'def', 'job.yaml'), JSON.stringify(JOB, null, 2) + '\n')   // JSON is also YAML
  const plugins = join(sandbox, 'config', 'plugins')
  for (const [name, text] of Object.entries(DECLARED_ENGINES)) writeFileSync(join(plugins, 'engines', name + '.yaml'), text)
  const notices = join(sandbox, 'notices.jsonl')
  writeFileSync(notices, '')
  const agents = join(sandbox, 'agents.json')
  writeFileSync(agents, JSON.stringify([{ sessionId: SESSION, pid: 1, name: 'mock' }]))
  // The agent programs count as installed whatever the machine has: stand-ins that do nothing come first on PATH
  const bin = join(sandbox, 'bin')
  const standIn = (name: string, body = '#!/bin/sh\nexit 1\n') => { writeFileSync(join(bin, name), body); chmodSync(join(bin, name), 0o755) }
  for (const name of ['claude', 'codex', 'opencode', 'sidecar-agent']) standIn(name)
  // The settings of this machine and of a second machine (pc-far) that shares the ledger. JSON is also YAML
  const settings: Record<string, Json> = {
    host: HOST,
    language: 'en',
    ledger: 'shared:ledger',
    events: 'shared:ledger/events',
    roots: { shared },
    work_dir: join(sandbox, 'work'),
    plugin_dirs: [plugins],
    notify: { session: SESSION }
  }
  const configFile = join(sandbox, 'config', 'config.yaml')
  const farFile = join(sandbox, 'far', 'config.yaml')
  const writeSettings = () => {
    writeFileSync(configFile, JSON.stringify(settings, null, 2) + '\n')
    const { notify, ...rest } = settings
    // On the second machine the program of the sidecar engine is not where its settings say, so the engine cannot run there
    writeFileSync(farFile, JSON.stringify({ ...rest, host: FAR, work_dir: join(sandbox, 'far', 'work'), engines: { sidecar: { executable: join(sandbox, 'far', 'sidecar-agent-that-is-missing') } } }, null, 2) + '\n')
  }
  writeSettings()
  const inherited = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith('AGENT_FLEET_') && !k.startsWith('XDG_')))
  const env: Env = {
    ...inherited,
    PATH: bin + delimiter + (process.env.PATH || ''),
    AGENT_FLEET_CONFIG: configFile,
    XDG_STATE_HOME: join(sandbox, 'state'),
    AGENT_FLEET_TIMER: 'off',
    AGENT_FLEET_SPAWN: 'direct',
    AGENT_FLEET_PAGE_TICK: '0.2',
    AGENT_FLEET_PAGE_REREAD: '3',
    AGENT_FLEET_PAGE_GAP: '1',
    AGENT_FLEET_PAGE_LOOSE_GAP: '1',
    AGENT_FLEET_PAGE_SCAN: '2',
    AGENT_FLEET_PAGE_SCAN_CHANGED: '1',
    AGENT_FLEET_PAGE_ROUNDS: '100000',
    AGENT_FLEET_PAGE_WAIT: '5',
    AGENT_FLEET_USAGE_PROBE: 'off',
    AGENT_FLEET_NOTIFY_SECONDS: '0',
    AGENT_FLEET_AGENTS_JSON: agents,
    AGENT_FLEET_SENDER: `'${process.execPath}' '${join(HERE, 'notice.ts')}'`,
    AGENT_FLEET_MOCK_NOTICES: notices,
    ...opts.env
  }
  // The environment of the second machine: its own settings and state, and no session to notify
  const far: Env = { AGENT_FLEET_CONFIG: farFile, XDG_STATE_HOME: join(sandbox, 'far', 'state'), AGENT_FLEET_NOTIFY: 'off' }
  const calls = new Set<ChildProcess>()      // running tool processes, ended together on stop
  const cli = (...args: string[]) => cliAs({}, ...args)
  // more: environment variables to replace (to call as the other machine, for example). stdin: the text given on standard input
  function cliAs ({ stdin = '', ...more }: CallOptions, ...args: string[]): Promise<Json> {
    return new Promise((resolve, reject) => {
      const p = spawn(TOOL, args, { env: { ...env, ...more } as NodeJS.ProcessEnv, cwd: sandbox })
      calls.add(p)
      p.on('error', reject)
      p.stdin.on('error', () => {})
      p.stdin.end(stdin)
      let out = ''; let err = ''
      p.stdout.on('data', b => { out += b })
      p.stderr.on('data', b => { err += b })
      p.on('close', code => {
        calls.delete(p)
        if (code) return reject(new Error(`agent-fleet ${args.join(' ')}: ${err.trim()}`))
        try { resolve(JSON.parse(out)) } catch { resolve(out) }
      })
    })
  }

  // A language a user registered with `lang add` (which takes only a pack that has every key)
  const packFile = join(sandbox, 'io', PSEUDO + '.json')
  writeFileSync(packFile, JSON.stringify({ meta: { code: PSEUDO, name: PSEUDO_NAME }, messages: Object.fromEntries(Object.entries(shippedPack('en')).filter(([k]) => k !== 'lang.name').map(([k, v]) => [k, pseudo(v)])) }))
  const added = await cli('lang', 'add', packFile)
  if (!added.installed) throw new Error('the test language pack was not registered: ' + JSON.stringify(added.errors?.slice(0, 3)))

  // ---- Assets ----
  const blob = (id: string) => join(sandbox, 'static', '_blob', id)
  const assets = new Set<string>()
  let assetNo = 0
  const newId = () => `a${String(++assetNo).padStart(4, '0')}-${Math.random().toString(36).slice(2, 10)}`
  // Upload a part. With a clock skew, the status time in the base part is moved back
  function uploadAsset (path: string): string {
    const id = newId()
    const text = readFileSync(path, 'utf8')
    let d: Json = null
    try { if (fleet.statusSkew) d = unpack(text) } catch {}
    if (d && typeof d === 'object' && d.generated && d.runners) writeFileSync(blob(id), pack({ ...d, generated: new Date(Date.parse(d.generated) - fleet.statusSkew * 1000).toISOString() }))
    else writeFileSync(blob(id), text)
    assets.add(id)
    return id
  }
  const deleteAsset = (id: string) => { assets.delete(id); rmSync(blob(id), { force: true }) }

  // ---- What a check puts over the status ----
  // The tool decides what a status holds. For a situation a real run in the test folder cannot produce, a check sets
  // `extra`: the references the mock writes to the DB then point to changed copies of the base, job and language parts
  const extra: Extra = {}
  const changedOf = new Map<string, string>()   // asset the tool uploaded -> its changed copy under the current extra
  const originOf = new Map<string, string>()    // changed copy -> the asset the tool uploaded
  function over (name: string, d: Json): Json {
    if (name === 'base') {
      const { job, i18n, base: change, ...top } = extra
      const merged = { ...d, ...top }
      return change ? change(merged) : merged
    }
    if (name === 'job') return { ...d, ...extra.job }
    return extra.i18n
  }
  const applies = (name: string) => (name === 'base' ? ['links', 'ui_items', 'engines', 'places', 'base'].some(k => (extra as Json)[k] !== undefined) : name === 'job' ? !!extra.job : name === 'i18n' ? !!extra.i18n : false)
  function shownParts (parts: Record<string, string>): Record<string, string> {
    return Object.fromEntries(Object.entries(parts).map(([name, given]) => {
      const id = originOf.get(given) ?? given
      if (!applies(name) || !existsSync(blob(id))) return [name, id]
      let changed = changedOf.get(id)
      if (!changed) {
        changed = newId()
        writeFileSync(blob(changed), pack(over(name, unpack(readFileSync(blob(id), 'utf8')))))
        assets.add(changed); changedOf.set(id, changed); originOf.set(changed, id)
      }
      return [name, changed]
    }))
  }
  // Use the current `extra` from now on: write the references again where the parts they should point to differ
  function republish () {
    changedOf.clear()
    for (const doc of core.db.list('runs')) {
      const parts = shownParts(doc.data.parts || {})
      if (JSON.stringify(parts) === JSON.stringify(doc.data.parts)) continue
      core.db.apply([{ op: 'merge', path: doc.path, data: { rev: Math.max((doc.data.rev || 0) + 1, Math.floor(Date.now() / 1000)), parts } }])
      say('extra', doc.path)
    }
  }

  // ---- The updater ----
  const db = () => core.db
  const forced = new Map<string, Record<string, Json>>()     // viewer -> replies to requests made to fail (not in the ledger)
  const bumps = new Map<string, number>()      // document path -> how often a failed reply was added (the difference from the version the tool knows)
  const reply = (viewer: string, id: string) => db().get('status/' + viewer)?.data[id]
  // Requests not finished yet (no reply, or accepted)
  const openOps = (): Json[] => db().list('requests').flatMap((row: Json) => Object.entries(row.data).filter(([id, o]) => o && [undefined, 'accepted'].includes(reply(row.id, id)?.state)).map(([id, o]) => ({ id, viewer: row.id, ...(o as Json) })))
  let called = false           // woken, and the requests not read yet
  // The requests handed to the tool. In a round without a wake-up nothing is read (to make "the message did not arrive"). Faults that reject or fail a request are injected here
  function readRequests (): Record<string, Record<string, Json>> {
    const out: Record<string, Record<string, Json>> = {}
    if (!called) return out
    called = false
    for (const row of db().list('requests')) {
      const items: Record<string, Json> = out[row.id] = {}
      for (const [id, o] of Object.entries<Json>(row.data)) {
        const f = fleet.faults
        if (!o || forced.get(row.id)?.[id]) continue
        if (!reply(row.id, id) && f.fail > 0) {
          f.fail--
          forced.set(row.id, { ...forced.get(row.id), [id]: { ...o, state: 'failed', result: 'The mock could not apply this request (test)', taken_at: iso(), closed_at: iso(), host: HOST } })
          say('inject', `failed ${o.kind} ${id}`)
        } else if (!reply(row.id, id) && f.reject > 0) {
          f.reject--
          items[id] = { ...o, args: { broken: true } }
          say('inject', `rejected ${o.kind} ${id}`)
        } else items[id] = o
      }
    }
    return out
  }
  const versionsOf = (kind: string): string[] => db().list(kind).map((d: Json) => `${d.path}=${d.version - (bumps.get(d.path) || 0)}`)
  // The DB write. A document that got a failed reply differs from the version the tool knows, so the version is adjusted
  // A reference to a status points to the changed copies of its parts while a check has set `extra`
  const dbWrite = (ops: Json[]) => db().write(ops.map(op => ({
    ...op,
    ...(op.path.startsWith('runs/') && op.data?.parts ? { data: { ...op.data, parts: shownParts(op.data.parts) } } : {}),
    ...(bumps.get(op.path) ? { ifVersion: (op.ifVersion || 0) + bumps.get(op.path)! } : {})
  })))
  function writeForced () {
    for (const [viewer, items] of forced) {
      const path = 'status/' + viewer
      const have = db().get(path)
      if (Object.keys(items).every(id => have?.data[id])) continue
      db().write([{ op: 'merge', path, ...(have ? { ifVersion: have.version } : {}), data: items }])
      bumps.set(path, (bumps.get(path) || 0) + 1)
    }
  }
  const written: number[] = []           // sizes (bytes) of the ops given to the DB write
  let ok = ''
  let first = true
  let stop: Json = null
  // One round of the updater. hold stops it part-way (upload: after uploading, write: after the DB write)
  async function cycle (hold = ''): Promise<Json> {
    const next = await cli('page', 'next', '--slug', SLUG, ...(first ? ['--start'] : []), ...(ok ? ['--ok', ok] : []))
    ok = ''; first = false
    if (next.stop) { stop = next.stop; first = true; say('stop', String(next.stop.reason)); return next }
    if (!next.requests) return next
    say('next', next.why.join(', '))
    const pairs: string[] = []
    for (const f of fleet.status ? next.upload : []) pairs.push('--asset', `${f.key}=${uploadAsset(f.path)}`)
    for (const id of next.delete) deleteAsset(id)
    if (hold === 'upload') return next
    const requests = readRequests()
    if (!pairs.length && !next.write && !Object.values(requests).some(v => Object.keys(v).length)) { ok = next.plan; writeForced(); return next }
    let plan = await cliAs({ stdin: JSON.stringify(requests) }, 'page', 'plan', '--slug', SLUG, ...pairs, '--requests', '-')
    say('plan', `accepted ${plan.accepted}, rejected ${plan.rejected}, documents to write ${plan.ops.length}`)
    await sleep(fleet.delays.step)
    for (let attempt = 0; plan.ops.length; attempt++) {
      for (const [name, prefix] of [['opsConflict', 'status/'], ['statusConflict', 'runs/']] as const) {
        const op = fleet.faults[name] > 0 && plan.ops.find((o: Json) => o.path.startsWith(prefix) && db().get(o.path))
        if (op) { fleet.faults[name]--; db().bump(op.path); say('inject', `${name} ${op.path}`) }
      }
      try {
        dbWrite(plan.ops)
        written.push(Buffer.byteLength(JSON.stringify(plan.ops)))
        break
      } catch (e: any) {
        if (e.code !== 'version_mismatch' || attempt > 8) throw e
        const kind = e.path.split('/')[0]
        say('conflict', `${e.message}; reading ${kind} again`)
        const found = versionsOf(kind)
        plan = await cli('page', 'versions', '--slug', SLUG, ...(found.length ? found : ['--forget']))
      }
    }
    writeForced()
    if (hold === 'write') return next
    ok = plan.plan
    await sleep(fleet.delays.status)
    return next
  }
  let working = false
  let stopped = false
  async function updaterLoop () {
    while (!stopped) {
      if (!fleet.updater || stop) { await sleep(100); continue }
      working = true
      try { await cycle() } catch (e: any) { if (!stopped) say('error', String(e?.message || e)); await sleep(500) } finally { working = false }
    }
  }
  // Stop the updater so that a check can run one round at a time
  async function pauseUpdater () { fleet.updater = false; while (working) await sleep(50) }

  // ---- The main session ----
  let queued = 0
  function wakeSession (reason: string, delay = 0) {
    queued++
    setTimeout(async () => {
      say('wake', reason)
      try {
        called = true
        await cli('page', 'poke', '--slug', SLUG)
        const shown = await cli('page', 'show', '--slug', SLUG)
        if (!shown.updater?.running) { await cli('page', 'brief', '--slug', SLUG); stop = null; first = true }
      } catch (e: any) { say('error', String(e?.message || e)) } finally { queued-- }
    }, delay)
  }
  // A message from the page: the session follows the steps in it (page take), which take in the requests without the updater
  function takeRequests () {
    queued++
    setTimeout(async () => {
      say('wake', 'message from the page')
      try {
        const saved = Object.entries(readRequests()).map(([id, data]) => JSON.stringify({ id, data })).join('\n')
        called = true
        const out = await cliAs({ stdin: saved }, 'page', 'take', '--slug', SLUG, '--file', '-')
        if (!out.updater_running) {
          let plan = ''
          try { if (out.ops) { dbWrite(out.ops); plan = out.next.join(' ').match(/--ok ([0-9a-f]{8})/)[1] } } catch (e: any) { if (e.code !== 'version_mismatch') throw e }
          await cli('page', 'brief', '--slug', SLUG, ...(plan ? ['--ok', plan] : [])); stop = null; first = true
        }
        if (out.agent) { queued++; answerRequests().catch(e => say('error', String(e?.message || e))).finally(() => { queued-- }) }
      } catch (e: any) { say('error', String(e?.message || e)) } finally { queued-- }
    }, fleet.delays.pickup)
  }
  const answered = new Set<string>()
  async function answerRequests () {
    for (const run of (await cli('page', 'show', '--slug', SLUG)).runs) {
      for (const o of await cli('ops', run, '--open')) {
        if (o.handler !== 'agent' || answered.has(o.id)) continue
        answered.add(o.id)
        await sleep(fleet.delays.agent)
        if (fleet.question) {
          await cli('reply', run, o.id, '--ask', fleet.question)
          while (fleet.question && !stopped) await sleep(100)
        }
        const failed = fleet.faults.agentFail > 0
        if (failed) fleet.faults.agentFail--
        const text = o.kind === 'comment'
          ? `Read the comment (mock).\n\n- Target: \`${o.target || 'the run'}\`\n- Content: ${o.text.slice(0, 60)}\n\n**Handled**: only recorded.`
          : `Read the request (mock).\n\n| Item | Content |\n|---|---|\n| Request | ${o.text.slice(0, 40).replace(/\|/g, '/')} |\n| Handled | The mock adds no tasks |`
        await cli('reply', run, o.id, '--result', text, ...(failed ? ['--failed'] : []))
        say('reply', `${o.kind} ${o.id}${failed ? ' failed' : ''}`)
      }
    }
  }
  let noticeSize = 0
  async function noticeLoop () {
    while (!stopped) {
      await sleep(200)
      const size = statSync(notices).size
      if (size <= noticeSize) continue
      // A notice may hold text in any language, so the position read so far is counted in bytes
      const text = readFileSync(notices).subarray(noticeSize).toString('utf8')
      noticeSize = size
      const lines: string[] = text.trim().split('\n').filter(Boolean).map(l => JSON.parse(l).text)
      say('notice', lines.join(' / ').replace(/\n/g, ' '))
      // The notices are told apart by the commands they name, which are the same in every language
      if (lines.some(l => l.includes('page brief --slug'))) wakeSession('notice: the updater is not running')
      if (lines.some(l => /agent-fleet ops \S+ --open/.test(l))) { queued++; answerRequests().catch(e => say('error', String(e?.message || e))).finally(() => { queued-- }) }
    }
  }

  // ---- The periodic step ----
  let tendBusy = false
  async function tendOnce () {
    if (tendBusy) return
    tendBusy = true
    try {
      const out: Json[] = await cli('tend')
      const w = out.find(x => x.run_id === RUN)
      if (w) say('tend', Object.entries(w.workers || {}).map(([k, v]) => `${k}=${v}`).join(' ') + (w.confirmed?.length ? ` confirmed ${w.confirmed.length}` : ''))
    } catch (e: any) { if (!stopped) say('error', String(e?.message || e)) } finally { tendBusy = false }
  }
  async function tendLoop () {
    while (!stopped) {
      if (fleet.tend) await tendOnce()
      await sleep(fleet.tendEvery)
    }
  }
  // Stop the periodic step and wait for the round in progress
  async function pauseTend () { fleet.tend = false; while (tendBusy) await sleep(50) }
  function workerPids (): number[] {
    const pids: number[] = []
    const walk = (d: string) => { for (const n of readdirSync(d)) { const p = join(d, n); if (statSync(p).isDirectory()) walk(p); else if (n.endsWith('.pid')) { try { const r = JSON.parse(readFileSync(p, 'utf8')); if (r?.pid) pids.push(r.pid) } catch {} } } }
    for (const d of [join(sandbox, 'work'), join(sandbox, 'far', 'work')]) if (existsSync(d)) walk(d)
    return [...new Set(pids)]
  }

  // ---- The agent side handed to the runtime stand-in ----
  // The page's message (the text of sendToClaude) holds the steps; the session reads the requests in the DB, not the text
  const handler = {
    name: 'agent-fleet',
    async start (ctx: Json) {
      core = ctx.mock
      const started = await cli('start', join(shared, 'def'))
      RUN = started.run_id
      await cli('page', 'set', '--slug', SLUG, '--owner', OWNER, '--add', RUN)
      say('start', RUN)
      await cycle()        // write the first status
      updaterLoop()
      noticeLoop()
      tendLoop()
    },
    async handle (req: Json) {
      if (req.kind !== 'comment') return
      if (!req.text.startsWith(`agent-fleet page ${SLUG}: `) || !req.text.includes(`agent-fleet page take --slug ${SLUG} --file `)) say('error', 'unexpected message: ' + req.text)
      takeRequests()
    },
    busy: () => queued > 0 || called || !!ok,
    async stop () {
      stopped = true
      for (const p of calls) p.kill('SIGTERM')
      for (const pid of workerPids()) { try { process.kill(-pid, 'SIGTERM') } catch { try { process.kill(pid, 'SIGTERM') } catch {} } }
    }
  }
  core = await startCore({
    port: opts.port,
    static: join(sandbox, 'static'),
    verbose: opts.verbose,
    logFile: join(sandbox, 'mock.log'),
    handler,
    page: async () => {
      const out = join(sandbox, 'page')
      await cli('snapshot', '--slug', SLUG, '--out', out)
      const html = readFileSync(join(out, 'index.html'), 'utf8')
      return html.replace(/(<script [^>]*id="page-config">)(.*?)(<\/script>)/s, (_m, a, body, b) => a + JSON.stringify({ ...JSON.parse(body), ...fleet.waits }) + b)
    },
    config: {
      rules: RULES,
      // Only the owner's messages wake the session, so the page opens as the owner.
      // The owner could also write status and runs; the DB level is lowered to interact so that such a write by the page fails
      viewer: { id: OWNER, name: 'Viewer', level: 'interact', isOwner: true, canEdit: true },
      agent: { pickup: 0 },     // the time until the session reads is delays.pickup of this file
      blobDelay: 250            // an asset takes a moment to arrive, as on the real service
    }
  })

  // The settings the checks use: the mock's own, the runtime stand-in's, and the fault injection of both
  const config = Object.defineProperties(fleet, {
    wake: { get: () => core.config.wake, set: v => { core.config.wake = v } },
    viewer: { get: () => core.config.viewer, set: v => { core.config.viewer = { ...core.config.viewer, ...v } } },
    pauseAt: { get: () => core.config.pauseAt, set: v => { core.config.pauseAt = v } },
    db: { get: () => core.config.caps.db, set: v => { core.config.caps.db = v } }
  })
  const coreFault = (at: string, code: string, when?: string) => (n: number) => { for (let i = 0; i < n; i++) core.fault({ at, code, when }) }
  Object.defineProperties(fleet.faults, {
    replyLimit: { set: coreFault('comments.sendToClaude', 'reply_limit', 'thread') },
    sendError: { set: coreFault('comments.sendToClaude', 'upstream_error') },
    pageWriteFail: { set: coreFault('db.update', 'unavailable') }
  })
  const read = (id: string) => unpack(readFileSync(blob(id), 'utf8'))
  return {
    url: core.url as string,
    run: RUN,
    slug: SLUG,
    owner: OWNER,
    host: HOST,
    session: SESSION,
    openOps,
    config,
    db: core.db as Json,
    log: core.log as { at: string, kind: string, text: string }[],
    get doorbells (): { text: string, threadId: string, fresh: boolean }[] { return core.requests.filter((r: Json) => r.kind === 'comment').map((r: Json) => ({ text: r.text, threadId: r.threadId, fresh: r.fresh })) },
    sandbox,
    shared,
    bin,
    plugins,
    standIn,
    core,
    cli,
    cliAs,
    env,                      // the environment given to the tool; a check can change it (and puts it back at its end)
    far,                      // the environment that makes a call come from the second machine
    settings,                 // the settings of both machines; call writeSettings after changing them
    writeSettings,
    extra,                    // what a check puts over the uploaded parts (links, ui_items, engines, places, i18n, job); call republish after changing it
    republish,
    tendOnce,
    wakeSession,
    cycle,
    pauseUpdater,
    pauseTend,
    written,
    assets,
    blob,
    // Whether the updater has read the requests it was woken for and confirmed what it wrote
    quiet: () => !queued && !called && !ok,
    // The status the page reads (joined from the part assets the reference points to)
    status (run = RUN): Json {
      const ref = core.db.get('runs/' + run)?.data
      return ref?.parts && Object.values<string>(ref.parts).every(id => existsSync(blob(id))) ? joinStatus(ref.parts, read) : null
    },
    // Split the status d into parts, write them as assets and return the value for `parts` of a reference. The asset ids start with name
    writeStatus (name: string, d: Json): Record<string, string> {
      return Object.fromEntries(Object.entries(splitStatus(d)).map(([k, v]) => { writeFileSync(blob(`${name}-${k}`), pack(v)); return [k, `${name}-${k}`] }))
    },
    // Start a second run. Registering it for the page is up to the caller
    async startSecond (): Promise<string> {
      mkdirSync(join(shared, 'def2'), { recursive: true })
      writeFileSync(join(shared, 'def2', 'job.yaml'), JSON.stringify({ ...JOB, title: 'Second run', output: { dir: 'shared:out2' } }, null, 2) + '\n')
      return (await cli('start', join(shared, 'def2'))).run_id
    },
    async idle (ms = 60000): Promise<boolean> {
      const end = Date.now() + ms
      while (Date.now() < end) { if (!core.busy()) return true; await sleep(200) }
      return false
    },
    stop: (): Promise<void> => core.stop(),
    workerPids
  }
}
export type Mock = Awaited<ReturnType<typeof startMock>>

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const i = process.argv.indexOf('--port')
  const mock = await startMock({ port: i > 0 ? +process.argv[i + 1] : 8765, verbose: true })
  console.log(`Mock server: ${mock.url} (run ${mock.run}). Stop with Ctrl+C`)
  const quit = async () => { await mock.stop(); process.exit(0) }
  process.on('SIGINT', quit)
  process.on('SIGTERM', quit)
}
