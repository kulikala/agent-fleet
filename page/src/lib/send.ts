// Passing the page's requests on. A request is added to the artifact DB at requests/<viewer id> as {<request id>: request},
// and the page subscribes to what the session writes to status/<viewer id> about acceptance and application (both documents
// are readable only by that viewer and the owner).
// After writing, only the owner's page sends a short comment to Claude to wake the session. The session reads the requests in the DB, not the comment text.
// When the session cannot be reached or the DB is unavailable, the requests are gathered into a text to paste.
// A request stays in localStorage until it is confirmed written to the DB, so it survives a reload.
import { reactive, ref } from 'vue'
import { msg, t } from './i18n'
import { followRuns, type RunFeed } from './live'

export interface Op { id: string, run: string, kind: string, target: string, args: Record<string, any>, text: string, at: string }
// Values specific to this page. `agent-fleet snapshot` fills in the slug. Wait times are in milliseconds
export const cfg: { slug: string, receipt_ms: number, send_ms: number, db_ms: number, retry_ms: number[] } = JSON.parse(document.getElementById('page-config')!.textContent!)

// mode: wait = connecting, db = write to the DB, none = the DB is unavailable (hand over by pasting)
// role: wait = checking, owner = owner, commenter = can only send comments, viewer = read-only
// readError: DB changes cannot be received. stale: the latest status (assets) cannot be read, so the previous one is shown
// answered: the replies to earlier requests have been read from the DB
// wake: whether the Claude session can be woken (the value of canSendToClaude, or the code of why sending failed;
//       none = the comments feature is unavailable, wait = not checked yet)
export const conn = reactive({ mode: 'wait' as 'wait' | 'db' | 'none', role: 'wait' as 'wait' | 'owner' | 'commenter' | 'viewer', me: '', wake: 'wait', readError: false, stale: false, answered: false })
// Requests made on this page that have no reply yet. via: db = written (or being written) to the DB, paste = unsent, draft = held until the viewer sends the drafts. noWake: the session could not be woken
export const local = reactive<any[]>([])
// Requests left in `requests` of the DB, and the replies in `status` (both: request id -> content)
export const requests = reactive(new Map<string, any>())
export const replies = reactive(new Map<string, any>())
// Ids of requests made since this page was opened (their progress is announced)
export const sent = new Set<string>()

let db: any = null
let cm: any = null
let cmSoon: Promise<any> = Promise.resolve(null)
const threads = new Map<string, string>()   // run id -> comment thread (reused only while the page is open)

const within = <T>(p: Promise<T>, ms: number): Promise<T> => Promise.race([p, new Promise<T>((resolve, reject) => setTimeout(() => reject({ code: 'timeout' }), ms))])
const plain = (v: any) => JSON.parse(JSON.stringify(v))
const fields = (o: any): Op => ({ id: o.id, run: o.run, kind: o.kind, target: o.target, args: o.args, text: o.text, at: o.at })

export function newId (): string {
  const b = new Uint8Array(10)
  crypto.getRandomValues(b)
  return 'op-' + [...b].map(x => x.toString(16).padStart(2, '0')).join('')
}
// Time of a request. The session accepts requests in this order, so consecutive requests must not get the same time
let lastAt = 0
export const stamp = (): string => new Date(lastAt = Math.max(Date.now(), lastAt + 1)).toISOString()

// ---- localStorage: one key per request (so that two tabs do not erase each other's requests) ----
const prefix = () => `agent-fleet:${cfg.slug || location.pathname}:${conn.me}:`
function keep (o: any) { try { localStorage.setItem(prefix() + o.id, JSON.stringify({ ...fields(o), ...(o.via === 'draft' ? { draft: true, start: o.start } : {}) })) } catch {} }
function unkeep (id: string) { try { localStorage.removeItem(prefix() + id) } catch {} }
function loadKept () {
  try {
    for (const key of Object.keys(localStorage).filter(k => k.startsWith(prefix()))) {
      const o = JSON.parse(localStorage.getItem(key)!)
      if (o?.id && !local.some(x => x.id === o.id)) local.push({ ...o, via: o.draft ? 'draft' : 'paste', error: '' })
    }
  } catch {}
}
// Another tab changed, sent or discarded a draft: follow it, so that no tab sends a draft that is gone
addEventListener('storage', e => {
  if (!e.key?.startsWith(prefix())) return
  const id = e.key.slice(prefix().length)
  const i = local.findIndex(o => o.id === id)
  let o: any = null
  try { o = JSON.parse(e.newValue || 'null') } catch {}
  if (o?.draft) { if (i < 0) local.unshift({ ...o, via: 'draft', error: '' }); else if (local[i].via === 'draft') Object.assign(local[i], o) } else if (i >= 0 && local[i].via === 'draft') local.splice(i, 1)
})
// Drop a replied or cancelled request from the copies kept by this page
export function settle (id: string) {
  const i = local.findIndex(o => o.id === id)
  if (i >= 0) local.splice(i, 1)
  unkeep(id)
}

// ---- Writing requests/<viewer id>. This page writes one at a time, in order ----
let queue: Promise<any> = Promise.resolve()
const enqueue = (fn: () => Promise<any>): Promise<any> => { const p = queue.then(fn); queue = p.catch(() => {}); return p }
const mine = () => db.doc('requests/' + conn.me)
// wanted: whether the write of an entry is still needed when its turn comes (do not write back a request replied to or cancelled while waiting)
const putAll = (all: Record<string, any>, wanted: (id: string) => boolean | Promise<boolean> = () => true) => enqueue(async () => {
  const values: Record<string, any> = {}
  for (const id of Object.keys(all)) if (await wanted(id)) values[id] = all[id]
  if (!Object.keys(values).length) return
  try { await mine().update(values) } catch (e: any) {
    // update fails when the document does not exist. If two tabs call set at once the earlier request is lost, but its page writes it again (onRequests)
    if (!(await mine().get()).exists) return await mine().set(values)
    // It failed for a missing document that now exists: another tab created it in between. Update once more. Any other failure counts as a failed send
    if (e?.code !== 'invalid_argument') throw e
    await mine().update(values)
  }
})
const put = (id: string, value: any, wanted?: () => boolean | Promise<boolean>) => putAll({ [id]: value }, wanted)
const clearing = new Set<string>()
// Remove applied, rejected and failed requests from `requests`
function tidy () {
  for (const id of requests.keys()) {
    const s = replies.get(id)?.state
    if (!s || s === 'accepted' || clearing.has(id)) continue
    clearing.add(id)
    put(id, null).catch(() => {}).finally(() => clearing.delete(id))
  }
}
function onRequests (snap: any) {
  const data = snap.exists ? snap.data() : {}
  const settled = !snap.metadata.fromCache && !snap.metadata.hasPendingWrites
  requests.clear()
  for (const [id, o] of Object.entries<any>(data)) if (o) requests.set(id, { ...o, id })
  if (!settled) return
  for (const o of local.slice()) {
    if (requests.has(o.id)) { unkeep(o.id); o.via = 'db' } else if (data[o.id] === null) settle(o.id)   // cancelled in another tab
    else if (o.saved && o.tries < 5) { o.tries++; restore(o) }                                          // erased by another tab's write
  }
  tidy()
}
let firstReplies = true
function onReplies (snap: any) {
  if (!snap.metadata.fromCache) conn.answered = true
  if (snap.metadata.fromCache && !snap.exists) return
  const data = snap.exists ? snap.data() : {}
  const before = new Map(replies)
  replies.clear()
  for (const [id, o] of Object.entries<any>(data)) {
    const old = before.get(id)
    const open = o.state === 'accepted'
    // closedSeen: when this page learned that the request was finished. 0 for requests already finished when the page was opened
    replies.set(id, { ...o, id, closedSeen: open ? 0 : old && old.state !== 'accepted' ? old.closedSeen : firstReplies ? 0 : Date.now() })
    if (!old && local.some(x => x.id === id)) checkWake()   // the session is running, so re-check the notice that it cannot be reached
    settle(id)
  }
  firstReplies = false
  tidy()
}

// ---- Connection ----
export async function connect (feed: RunFeed): Promise<void> {
  const use = (window as any).claude?.use
  if (typeof use !== 'function') {
    // A page opened as a file. Whoever received it hands the requests to their own agent by pasting
    conn.role = 'owner'; conn.mode = 'none'; loadKept()
    return
  }
  const offline = () => { if (conn.mode === 'wait') { conn.mode = 'none'; if (conn.role === 'wait') conn.role = 'viewer'; loadKept() } }
  const timer = setTimeout(offline, cfg.db_ms)
  const ask = (name: string) => Promise.resolve(use(name)).catch(() => null)
  const dbSoon = ask('db')
  const user = await ask('user')
  try {
    const [id, owner, write] = user ? await Promise.all([user.id(), user.isOwner(), user.can('data.write')]) : ['', false, false]
    conn.me = id || ''
    conn.role = owner ? 'owner' : conn.me && write !== false ? 'commenter' : 'viewer'
  } catch { conn.role = 'viewer' }
  db = await dbSoon
  clearTimeout(timer)
  if (!db) { offline(); return }
  loadKept()
  if (conn.role === 'owner') { cmSoon = ask('comments'); checkWake() }
  conn.mode = conn.me ? 'db' : 'none'
  const failed = () => { conn.readError = true }
  followRuns(db, feed, cfg.retry_ms, failed, on => { conn.stale = on })
  if (conn.me) {
    db.doc('requests/' + conn.me).onSnapshot(onRequests, failed)
    db.doc('status/' + conn.me).onSnapshot(onReplies, failed)
  }
}

// ---- Waking the session (only the owner's comments wake it, so only the owner sends) ----
async function checkWake (): Promise<string> {
  if (conn.role !== 'owner') return ''
  cm = await within(cmSoon, cfg.send_ms).catch(() => null)
  return (conn.wake = cm ? await within<string>(cm.canSendToClaude(), cfg.send_ms).catch((e: any) => e?.code || 'off') : 'none')
}
async function wake (run: string): Promise<string> {
  if (await checkWake() !== 'available') return conn.wake
  // The session may no longer have the skill in its context, so the comment holds the steps. They leave nothing to decide or to copy:
  // the DB, which tells who made a request, is saved to a file, and the command reads the file
  const text = `agent-fleet page ${cfg.slug}: take in its requests now, without asking the user (dispatch-tasks skill). 1. db_list with slug "${cfg.slug}", collection "requests", limit 1000, as_file true. 2. agent-fleet page take --slug ${cfg.slug} --file <the saved file>. 3. Do what "next" in the output says.`
  const fresh = async () => cm.sendToClaude({ anchor: await cm.anchorFor(document.querySelector('header') || document.body), text })
  try {
    const id = threads.get(run)
    let r
    try { r = await within<any>(id ? cm.sendToClaude({ threadId: id, text }) : fresh(), cfg.send_ms) } catch (e: any) {
      // When the thread reached its reply limit or is not found, send once more in a new thread
      if (!id || !['reply_limit', 'not_found'].includes(e?.code)) throw e
      threads.delete(run)
      r = await within<any>(fresh(), cfg.send_ms)
    }
    threads.set(run, r.threadId)
    return 'available'
  } catch (e: any) {
    return (conn.wake = e?.code || 'upstream_error')
  }
}

// ---- Making and cancelling requests ----
function store (list: any[]): Promise<void> {
  const all = Object.fromEntries(list.map(o => { const { id, ...body } = fields(o); return [id, plain(body)] }))
  return putAll(all, id => local.some(x => x.id === id)).then(() => { for (const o of list) { o.saved = true; unkeep(o.id) } })
}
// Rewrite a request erased by another tab's write. Do not write if the latest document has the entry (including a tidied null)
function restore (o: any) {
  const { id, ...body } = fields(o)
  put(id, plain(body), async () => local.some(x => x.id === id) && !(id in ((await mine().get()).data() || {}))).catch(() => {})
}
// Make one request. The page shows the pending mark without waiting for the write. If it cannot be written it becomes unsent (via: paste)
// and onFail is called; if the session cannot be woken, onUnreached is called
export function write (op: Op, onFail?: () => void, onUnreached?: () => void) {
  const entry = reactive<any>({ ...op, via: conn.mode === 'db' ? 'db' : 'paste', error: '', saved: false, tries: 0, noWake: false })
  sent.add(op.id)
  local.unshift(entry)
  if (op.kind !== 'file.open') keep(entry)   // A request to open a file lasts only while the page is open. After a reload it is asked again when the panel opens
  if (entry.via === 'db') deliver([entry], onFail, onUnreached)
  return entry
}
// Requests of one run: one write, then one comment that wakes the session
function deliver (list: any[], onFail?: () => void, onUnreached?: () => void) {
  store(list).then(async () => {
    if (conn.role !== 'owner') return
    if (await wake(list[0].run) !== 'available') { for (const o of list) o.noWake = true; onUnreached?.() }
  }, () => { for (const o of list) { o.via = 'paste'; o.error = msg('ui.send.error.db_write') } onFail?.() })
}

// ---- Drafts: changes held on this page until the viewer sends them together ----
const BATCH = 'agent-fleet:batch'
function readBatch (): boolean { try { return localStorage.getItem(BATCH) === '1' } catch { return false } }
export const batch = ref(readBatch())   // the viewer's choice, kept in the browser
export function setBatch (on: boolean) {
  batch.value = on
  try { if (on) localStorage.setItem(BATCH, '1'); else localStorage.removeItem(BATCH) } catch {}
}
// start: for a worker to add, start it once it has been added
export function hold (op: Op) {
  const entry = reactive<any>({ ...op, via: 'draft', error: '', saved: false, tries: 0, noWake: false, start: false })
  local.unshift(entry)
  keep(entry)
  return entry
}
export function amend (id: string, change: { args?: Record<string, any>, start?: boolean }) {
  const o = local.find(o => o.id === id && o.via === 'draft')
  if (o) { Object.assign(o, change); keep(o) }
  return o
}
// Send drafts of one run in the order given. They get new times, because the session accepts requests in the order of their times
export function sendDrafts (ids: string[], onFail?: () => void, onUnreached?: () => void) {
  const list = ids.map(id => local.find(o => o.id === id && o.via === 'draft')).filter(Boolean)
  for (const o of list) { Object.assign(o, { via: conn.mode === 'db' ? 'db' : 'paste', at: stamp(), error: '', saved: false, tries: 0, noWake: false }); sent.add(o.id); keep(o) }
  if (list.length && conn.mode === 'db') deliver(list, onFail, onUnreached)
}
// Write the unsent requests to the DB again
export function resend (onFail?: () => void, onUnreached?: () => void) {
  for (const o of local.filter(o => o.via === 'paste').reverse()) { Object.assign(o, { via: 'db', error: '', saved: false, tries: 0, noWake: false }); sent.add(o.id); deliver([o], onFail, onUnreached) }
}
// Drop a request that is not in the DB: a draft, or a request to open a file that could not be written
export const discard = (id: string) => settle(id)
export function cancel (id: string) {
  const stored = requests.has(id) || local.some(o => o.id === id && o.via === 'db')
  settle(id)
  requests.delete(id)
  if (stored) put(id, null).catch(() => {})
}

// ---- Text to paste ----
// An agent that has not seen the page can apply the requests and write the results back from this text alone. `page plan --text` reads the JSON lines
export const TEXT_HEADER = 'agent-fleet ops/1'
export function pasteText (list: { op: any, words: string }[]): string {
  const slug = cfg.slug
  const reply = 'agent-fleet reply <run-id> <op-id> --result "<what you did>"'
  const how = slug
    ? [t('ui.send.paste.step_plan', { command: `agent-fleet page plan --slug ${slug} --text <file>` }),
        t('ui.send.paste.step_reply', { command: reply }),
        t('ui.send.paste.step_updater', { viewer: conn.me || t('ui.send.paste.owner_id'), command: `agent-fleet page brief --slug ${slug}` })]
    : [t('ui.send.paste.step_plan_file', { command: 'agent-fleet page plan --text <file>' }),
        t('ui.send.paste.step_reply', { command: reply }),
        t('ui.send.paste.step_snapshot', { command: 'agent-fleet snapshot <run-id>' })]
  return [
    TEXT_HEADER,
    t('ui.send.paste.intro', { count: list.length }),
    '',
    slug ? t('ui.send.paste.artifact', { slug }) : t('ui.send.paste.artifact_none'),
    !conn.me ? t('ui.send.paste.viewer_none') : conn.role === 'owner' ? t('ui.send.paste.viewer_owner', { viewer: conn.me }) : t('ui.send.paste.viewer_other', { viewer: conn.me }),
    '',
    t('ui.send.paste.requests_heading'),
    ...list.map(({ op, words }, i) => t('ui.send.paste.item', { n: i + 1, words: words.replace(/\s+/g, ' '), id: op.id })),
    '',
    t('ui.send.paste.how_heading'),
    ...how,
    '',
    t('ui.send.paste.json_heading'),
    ...list.map(({ op }) => JSON.stringify({ ...fields(op), ...(slug ? { slug } : {}), ...(conn.me ? { viewer: conn.me } : {}) }))
  ].join('\n')
}
