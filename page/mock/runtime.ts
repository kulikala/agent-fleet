// Minimal stand-in for the artifact runtime, for the test harness.
// startMock() serves the page with runtime-shim.js injected, keeps the document store in memory,
// and passes what the page sends to Claude to the harness's handler.
//
// HTTP (127.0.0.1 only):
//   GET  /                   the page, built by options.page on every load
//   GET  /__mock/shim.js     the browser shim that defines window.claude
//   GET  /__mock/events      SSE: `dump` {seq, docs} first, then `change` {seq, changes} per write batch
//   POST /__mock/rpc         {fn, args} -> {value} or {error: {code, message}}
//   POST /__mock/resume      release calls held by config.pauseAt
//   GET  /_blob/<id>         a file from <options.static>/_blob/
import { appendFileSync, mkdirSync, readFileSync } from 'node:fs'
import { createServer, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { dirname, join } from 'node:path'

type Json = any

export type Level = 'view' | 'interact' | 'admin' | 'owner'
export interface Viewer { id: string, name: string, level: Level, isOwner: boolean, canEdit: boolean, can: Record<string, boolean> }
export interface Rule { path?: string, read?: Level, write?: Level }
export interface Config {
  artifact: boolean
  caps: { db: boolean, comments: boolean, user: boolean, [name: string]: boolean }
  viewer: Viewer
  rules: Rule[]
  wake: string
  agent: { pickup: number }
  pauseAt: string[]
  blobDelay: number
}
export type DeepPartial<T> = { [K in keyof T]?: T[K] extends unknown[] ? T[K] : T[K] extends object ? DeepPartial<T[K]> : T[K] }

export interface Doc { path: string, data: Json, version: number }
export interface Op { op: 'set' | 'merge' | 'delete', path: string, data?: Json, ifVersion?: number }
export interface Fault { at: string, code: string, when?: string }
export interface Request { id: string, kind: 'comment', text: string, threadId: string, anchor: string | null, fresh: boolean }
export interface LogEntry { at: string, kind: string, text: string }
export interface Call { fn: string, args: Json }
export interface Handler {
  handle: (request: Request) => unknown
  busy?: () => unknown
  start?: (context: { mock: Core }) => unknown
  stop?: () => unknown
}
export interface MockOptions {
  config?: DeepPartial<Config>
  handler?: Handler
  page?: (context: { mock: Core }) => string | Promise<string>
  logFile?: string
  verbose?: boolean
  static?: string
  port?: number
}
export type Db = ReturnType<typeof createDb>
export interface Core {
  url: string
  config: Config
  db: Db
  log: LogEntry[]
  requests: Request[]
  say: (kind: string, text?: string) => void
  busy: () => boolean
  fault: (fault: Fault) => void
  on: (name: string, fn: (value: Json) => void) => () => void
  state: () => { paused: { phase: string, info: Call } | null }
  stop: () => Promise<void>
}

const SHIM = new URL('./runtime-shim.js', import.meta.url)
const LEVELS = ['view', 'interact', 'admin', 'owner']
const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
const isObject = (v: unknown) => !!v && typeof v === 'object' && !Array.isArray(v)
const fail = (code: string, message: string, extra?: object) => Object.assign(new Error(message), { code }, extra)
const parentOf = (path: string) => path.slice(0, path.lastIndexOf('/'))

function defaultConfig (): Config {
  return {
    artifact: true,                 // false: serve the page without the shim (no window.claude)
    caps: { db: true, comments: true, user: true },   // false: use(name) resolves to null
    viewer: { id: 'u_viewer', name: 'Viewer', level: 'owner', isOwner: true, canEdit: true, can: { 'data.write': true } },
    rules: [],                      // [{ path, read, write }] with levels view, interact, admin, owner
    wake: 'available',              // what canSendToClaude() resolves to
    agent: { pickup: 0 },           // ms between a send and the handler call
    pauseAt: [],                    // 'page.call' or 'page.call@text': hold matching calls until resume
    blobDelay: 0                    // ms before an asset is served (the time a download takes)
  }
}
function merge<T extends object> (base: T, over: object): T {
  const out: Record<string, Json> = { ...base }
  for (const [k, v] of Object.entries(over)) out[k] = isObject(v) && isObject((base as Json)[k]) ? merge((base as Json)[k], v as object) : v
  return out as T
}

// Agent-side merge: nested objects merge, and a value of { __delete__: true } removes the field.
function mergeFields (target: Json, patch: Json): Json {
  for (const [k, v] of Object.entries<Json>(patch)) {
    if (isObject(v) && v.__delete__ === true) delete target[k]
    else if (isObject(v)) target[k] = mergeFields(isObject(target[k]) ? target[k] : {}, v)
    else target[k] = v
  }
  return target
}

// The deepest rule whose path is a prefix of the document path wins, separately for read and write.
// `{self}` in a rule path stands for the viewer id. Without a rule: read is view, write is interact.
function allowed (rules: Rule[], viewer: Viewer, path: string, kind: 'read' | 'write') {
  const segments = path.split('/')
  let need: Level = kind === 'read' ? 'view' : 'interact'
  let depth = 0
  for (const rule of rules) {
    const parts = rule.path ? rule.path.split('/') : []
    const hit = parts.length >= depth && parts.length <= segments.length &&
      parts.every((p: string, i: number) => segments[i] === (p === '{self}' ? viewer.id : p))
    if (hit && rule[kind]) { need = rule[kind]!; depth = parts.length }
  }
  return LEVELS.indexOf(viewer.level || 'interact') >= LEVELS.indexOf(need)
}

function createDb (changed: (changes: Doc[]) => void) {
  const docs = new Map<string, { data: Json, version: number }>()   // path -> { data, version }
  const copy = (path: string, d: { data: Json, version: number }): Doc => ({ path, data: structuredClone(d.data), version: d.version })
  function apply (ops: Op[]) {
    const changes: Doc[] = []
    for (const { op, path, data } of ops) {
      const have = docs.get(path)
      if (op === 'delete') {
        if (have) { docs.delete(path); changes.push({ path, data: null, version: 0 }) }
        continue
      }
      const next = mergeFields(op === 'merge' && have ? structuredClone(have.data) : {}, structuredClone(data))
      const doc = { data: next, version: (have?.version || 0) + 1 }
      docs.set(path, doc)
      changes.push(copy(path, doc))
    }
    if (changes.length) changed(changes)
    return changes.map(({ path, version }) => ({ path, version }))
  }
  // Page writes: `update` replaces whole top-level fields, and null stays as a value.
  function pageWrite (op: 'set' | 'update', path: string, data: Json) {
    const have = docs.get(path)
    if (op === 'update' && !have) throw fail('invalid_argument', 'no document to update: ' + path)
    const next = op === 'update' ? { ...have!.data, ...data } : data
    const doc = { data: structuredClone(next), version: (have?.version || 0) + 1 }
    docs.set(path, doc)
    changed([copy(path, doc)])
  }
  return {
    get: (path: string) => docs.has(path) ? copy(path, docs.get(path)!) : undefined,
    list: (collection: string) => [...docs].filter(([p]) => parentOf(p) === collection)
      .map(([p, d]) => ({ id: p.slice(p.lastIndexOf('/') + 1), ...copy(p, d) })),
    dump: () => [...docs].map(([p, d]) => copy(p, d)),
    apply,                          // unconditional: ignores ifVersion
    // Checked: all ops or none. An existing document needs its current version; a missing one is version 0.
    write (ops: Op[]) {
      for (const { op, path, data, ifVersion } of ops) {
        if (!['set', 'merge', 'delete'].includes(op) || path.split('/').length % 2 || (op !== 'delete' && !isObject(data))) {
          throw fail('invalid_argument', `bad op: ${op} ${path}`, { path })
        }
        const version = docs.get(path)?.version || 0
        if (op === 'delete' && !version) continue
        if ((ifVersion ?? 0) !== version) {
          throw fail('version_mismatch', `version mismatch: ${path} (requested ${ifVersion ?? 'none'}, current ${version})`, { path, version })
        }
      }
      return apply(ops)
    },
    bump (path: string) { const d = docs.get(path); if (d) apply([{ op: 'set', path, data: d.data }]) },
    pageWrite
  }
}

export async function startMock (options: MockOptions = {}): Promise<Core> {
  const config = merge(defaultConfig(), options.config || {})
  const log: LogEntry[] = []
  const requests: Request[] = []
  const threads = new Map<string, number>()   // thread id -> number of comments
  const faults: Fault[] = []
  const paused: { phase: string, info: Call, resume: () => void }[] = []
  const clients = new Set<ServerResponse>()   // open SSE responses
  const listeners = new Map<string, Set<(value: Json) => void>>()
  const handler = options.handler
  let seq = 0                       // one per change event, so that a page can wait for its own write
  let queued = 0
  let agentChain = Promise.resolve()
  let stopped = false
  if (options.logFile) mkdirSync(dirname(options.logFile), { recursive: true })

  function say (kind: string, text = '') {
    const entry = { at: new Date().toISOString(), kind, text }
    log.push(entry)
    if (options.verbose) console.log(`[${entry.at.slice(11, 19)}] ${kind} ${text}`)
    if (options.logFile) appendFileSync(options.logFile, JSON.stringify(entry) + '\n')
  }
  const emit = (name: string, value: unknown) => {
    for (const fn of listeners.get(name) || []) { try { fn(value) } catch (e: any) { say('error', `${name} listener: ${e.message}`) } }
  }
  const push = (res: ServerResponse, event: string, data: unknown) => res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
  const readable = (d: Doc) => allowed(config.rules, config.viewer, d.path, 'read')
  const db = createDb(changes => {
    seq++
    const seen = changes.filter(readable)
    for (const res of clients) push(res, 'change', { seq, changes: seen })
    emit('db', changes)
  })

  function takeFault (at: string, args: Json) {
    const i = faults.findIndex(f => f.at === at && (f.when !== 'thread' || args.threadId))
    if (i < 0) return
    const [f] = faults.splice(i, 1)
    say('fault', `${at} ${f.code}`)
    throw fail(f.code, `injected fault (${f.code})`)
  }

  async function holdIfListed (info: Call) {
    const text = JSON.stringify(info)
    const hit = (config.pauseAt || []).some(entry => {
      const [name, part] = entry.split('@')
      return name === 'page.call' && (!part || text.includes(part))
    })
    if (!hit) return
    say('paused', info.fn)
    await new Promise<void>(resume => paused.push({ phase: 'page.call', info, resume }))
    say('resumed', info.fn)
  }
  function resume () {
    const held = paused.splice(0)
    for (const p of held) p.resume()
    return held[0]?.phase || null
  }

  function deliver (request: Request) {
    requests.push(request)
    queued++
    agentChain = agentChain.then(async () => {
      try {
        await sleep(config.agent.pickup)
        if (!stopped) await handler?.handle(request)
      } catch (e: any) {
        say('error', `agent ${request.id}: ${e?.message || e}`)
      } finally { queued-- }
    })
  }

  function pageWrite (op: 'set' | 'update', { path, data }: { path: string, data: Json }) {
    takeFault('db.' + op, { path, data })
    if (!isObject(data)) throw fail('invalid_argument', 'document data must be an object')
    if (!allowed(config.rules, config.viewer, path, 'write')) throw fail('invalid_argument', 'this viewer cannot write here: ' + path)
    db.pageWrite(op, path, data)
    say('page ' + op, path)
    return { seq }
  }

  const calls: Record<string, (args: Json) => unknown> = {
    use: ({ name }) => ({ available: config.caps[name] === true, viewer: name === 'user' ? config.viewer : undefined }),
    'db.get': args => { takeFault('db.get', args); return { seq } },
    'db.set': args => pageWrite('set', args),
    'db.update': args => pageWrite('update', args),
    'comments.canSendToClaude': () => config.wake,
    'comments.sendToClaude': args => {
      if (config.wake !== 'available') throw fail('claude_unavailable', `cannot send to Claude (${config.wake})`)
      takeFault('comments.sendToClaude', args)
      const threadId = args.threadId || 'th-' + (threads.size + 1)
      if (args.threadId && !threads.has(threadId)) throw fail('not_found', 'no such thread: ' + threadId)
      const count = (threads.get(threadId) || 0) + 1
      threads.set(threadId, count)
      say('to_claude', `${threadId} ${args.text}`)
      // Only the owner's comments wake the session.
      if (config.viewer.isOwner) {
        deliver({ id: 'rq-' + (requests.length + 1), kind: 'comment', text: args.text, threadId, anchor: args.anchor?.path ?? null, fresh: count === 1 })
      }
      return { threadId }
    }
  }

  async function rpc ({ fn, args = {} }: { fn: string, args?: Json }) {
    try {
      if (!Object.hasOwn(calls, fn)) throw fail('capability_removed', 'call not provided by the mock: ' + fn)
      if (fn !== 'use') {
        if (config.caps[fn.split('.')[0]] === false) throw fail('not_granted', 'not available in this view')
        await holdIfListed({ fn, args })
      }
      return { value: calls[fn](args) }
    } catch (e: any) {
      return { error: { code: e?.code || 'upstream_error', message: e?.message || String(e) } }
    }
  }

  async function pageHtml () {
    const html = await options.page!({ mock: core })
    if (config.artifact === false) return html
    // After the leading doctype, <html>, <head> and <meta>, so that it runs before any script of the page.
    const lead = html.match(/^(?:\s|<!--[\s\S]*?-->|<!doctype[^>]*>|<html(?:\s[^>]*)?>|<head(?:\s[^>]*)?>|<meta\s[^>]*>)*/i)![0]
    return `${lead}<script src="/__mock/shim.js"></script>\n${html.slice(lead.length)}`
  }

  function blob (pathname: string) {
    const id = decodeURIComponent(pathname.slice('/_blob/'.length))
    if (!options.static || !id || id.startsWith('.') || /[/\\]/.test(id)) return null
    try { return readFileSync(join(options.static, '_blob', id)) } catch { return null }
  }

  const server = createServer(async (req, res) => {
    const reply = (status: number, type: string, body: string | Buffer) => {
      res.writeHead(status, { 'content-type': type, 'cache-control': 'no-store' })
      res.end(body)
    }
    try {
      const { pathname } = new URL(req.url!, 'http://localhost')
      const route = `${req.method} ${pathname}`
      if (route === 'GET /' || route === 'GET /index.html') return reply(200, 'text/html; charset=utf-8', await pageHtml())
      if (route === 'GET /__mock/shim.js') return reply(200, 'text/javascript; charset=utf-8', readFileSync(SHIM))
      if (route === 'GET /__mock/events') {
        res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' })
        clients.add(res)
        res.on('close', () => clients.delete(res))
        return push(res, 'dump', { seq, docs: db.dump().filter(readable) })
      }
      if (route === 'POST /__mock/rpc') {
        const chunks: Buffer[] = []
        for await (const c of req) chunks.push(c)
        return reply(200, 'application/json', JSON.stringify(await rpc(JSON.parse(Buffer.concat(chunks) as unknown as string))))
      }
      if (route === 'POST /__mock/resume') return reply(200, 'application/json', JSON.stringify({ resumed: resume() }))
      const file = req.method === 'GET' && pathname.startsWith('/_blob/') ? blob(pathname) : null
      if (file && config.blobDelay) await sleep(config.blobDelay)
      return file ? reply(200, 'application/octet-stream', file) : reply(404, 'text/plain', 'not found')
    } catch (e: any) {
      say('error', `${req.url}: ${e?.message || e}`)
      if (!res.headersSent) reply(500, 'text/plain', String(e?.stack || e))
    }
  })

  // url is set once the server listens
  const core = {
    config,
    db,
    log,
    requests,
    say,
    busy: () => queued > 0 || !!handler?.busy?.(),
    // Fail the next matching call once. at: 'db.get' | 'db.set' | 'db.update' | 'comments.sendToClaude'
    fault: ({ at, code, when }) => { faults.push({ at, code, when }) },
    // Events: 'db' with [{ path, data, version }] (data is null for a deletion). Returns the unsubscribe function.
    on (name, fn) {
      if (!listeners.has(name)) listeners.set(name, new Set())
      listeners.get(name)!.add(fn)
      return () => listeners.get(name)!.delete(fn)
    },
    state: () => ({ paused: paused[0] ? { phase: paused[0].phase, info: paused[0].info } : null }),
    async stop () {
      stopped = true
      resume()
      for (const res of clients) res.end()
      server.close()
      server.closeAllConnections()
      await handler?.stop?.()
    }
  } satisfies Omit<Core, 'url'> as Omit<Core, 'url'> as Core

  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(options.port ?? 0, '127.0.0.1', resolve)
  })
  core.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`
  say('listen', core.url)
  await handler?.start?.({ mock: core })
  return core
}
