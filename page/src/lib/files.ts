// Listings of the input and output folders, and file contents.
// A listing is a set of status parts (fin, find, fout, foutd, made by files.py and parts.py), read only when a panel opens.
// Contents are requested from the session (file.open) only for the file opened, and read from the asset named in the reply (status). For an unchanged file the reply is reused
import { computed, onBeforeUnmount, ref, shallowReactive, watch, type ComputedRef } from 'vue'
import { locale, t, tr } from './i18n'
import { placePath } from './output'
import { unpack } from './pack'
import { cfg, conn, discard, local, newId, replies, requests, stamp, write } from './send'

export type Root = 'in' | 'out'
export const ROOT_NAMES: Record<Root, string> = { get in () { return t('ui.files.root.in') }, get out () { return t('ui.files.root.out') } }
// kind: '' = file, dir = folder, h = content not sent, l = link, x = unreadable, m = not in the listing. A negative size means unknown
// about, tip: the note beside the row and the hover text (used for files in job-definition fields)
export interface Entry { path: string, name: string, kind: string, size: number, mtime: number, count: number, children?: Entry[], about?: string, tip?: string }
export interface Tree { state: string, more: boolean, max: number, at: number, files: number, top: Entry[], byPath: Map<string, Entry> }

const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
async function asset (id: string): Promise<any> {
  for (let i = 0; ; i++) {
    try {
      const res = await fetch('/_blob/' + encodeURIComponent(id))
      if (!res.ok) throw new Error(String(res.status))
      return await unpack(await res.text())
    } catch (e) {
      if (i + 1 >= cfg.retry_ms.length) throw e
      await sleep(cfg.retry_ms[i])
    }
  }
}

// ---- Listings ----
export function buildTree (rows: any[][], head: any): Tree {
  const all = new Map<string, any[]>(rows.map(r => [r[0], r]))
  for (const path of head.del) all.delete(path)
  for (const r of head.set) all.set(r[0], r)
  const top: Entry[] = []
  const byPath = new Map<string, Entry>()
  let files = 0
  const folder = (path: string): Entry => {
    let e = byPath.get(path)
    if (e) return e
    const cut = path.lastIndexOf('/')
    e = { path, name: path.slice(cut + 1), kind: 'dir', size: 0, mtime: 0, count: 0, children: [] }
    byPath.set(path, e)
    ;(cut < 0 ? top : folder(path.slice(0, cut)).children!).push(e)
    return e
  }
  for (const [path, size, mtime, flag = ''] of all.values()) {
    if (path.endsWith('/')) { const e = folder(path.slice(0, -1)); if (flag !== 'e') e.kind = 'dir' + flag; continue }
    const cut = path.lastIndexOf('/')
    const e: Entry = { path, name: path.slice(cut + 1), kind: flag, size, mtime, count: 0 }
    byPath.set(path, e)
    files++
    ;(cut < 0 ? top : folder(path.slice(0, cut)).children!).push(e)
    for (let up = cut; up > 0; up = path.lastIndexOf('/', up - 1)) byPath.get(path.slice(0, up))!.count++
  }
  const byName = new Intl.Collator(locale.value, { numeric: true }).compare
  const sort = (list: Entry[]) => { list.sort((a, b) => +!a.children - +!b.children || byName(a.name, b.name)); for (const e of list) if (e.children) sort(e.children) }
  sort(top)
  return { state: head.state, more: head.more, max: head.max, at: head.at, files, top, byPath }
}

const full = new Map<string, Promise<any>>()                  // whole listings. Not read again when only the changes arrive
const trees = shallowReactive(new Map<string, Tree | 'error'>())   // run id and root -> last listing read
const wantedTree = new Map<string, string>()
// Read the listing of a run. The previous listing stays on screen until the new one is complete. state: none = not arrived yet
export function useTree (run: () => string, d: () => any, root: () => Root): ComputedRef<{ state: 'none' | 'loading' | 'error' | 'ok', tree?: Tree }> {
  const place = computed(() => `${run()} ${root()}`)
  const ids = computed<string[] | null>(() => d()?.trees?.[root()] || null)
  watch(() => ids.value && [place.value, ...ids.value].join(' '), async key => {
    if (!key || wantedTree.get(place.value) === key) return
    const at = place.value
    const [whole, loose] = ids.value!
    wantedTree.set(at, key)
    try {
      if (!full.has(whole)) { if (full.size >= 4) full.delete(full.keys().next().value!); full.set(whole, asset(whole)) }
      const [a, b] = await Promise.all([full.get(whole), asset(loose)])
      if (wantedTree.get(at) === key) trees.set(at, buildTree(a.rows, b))
    } catch {
      full.delete(whole)
      if (wantedTree.get(at) !== key) return
      wantedTree.delete(at)
      if (!trees.has(at)) trees.set(at, 'error')
    }
  }, { immediate: true })
  return computed(() => {
    const t = trees.get(place.value)
    if (t && t !== 'error') return { state: 'ok' as const, tree: t }
    return { state: !ids.value ? 'none' as const : t === 'error' ? 'error' as const : 'loading' as const }
  })
}

// ---- Opening files ----
// Types known from the name not to be text. Their content is not requested; only their existence and location are shown
const NOT_TEXT = /\.(xls[xmb]?|xl[ta][xm]?|doc[xm]?|dot[xm]?|ppt[xm]?|pot[xm]?|pps[xm]?|pdf|png|jpe?g|gif|webp|bmp|ico|heic|tiff?|psd|ai|zip|gz|tgz|bz2|xz|zst|7z|rar|tar|lzh|mp[34]|m4[av]|mov|avi|mkv|webm|wmv|wav|wma|flac|ogg|aac|msg|pst|one|vsdx?|accdb|mdb|db|sqlite3?|duckdb|parquet|feather|arrow|pkl|npy|npz|exe|dll|so|dylib|bin|class|jar|pyc|wasm|iso|dmg|msi|ttf|otf|ttc|woff2?|eot)$/i
export const isMarkdown = (path: string) => /\.(md|markdown)$/i.test(path)

// A file opener of the machine that builds the status (`job.openers`): it turns files the page cannot show into text
export interface FileOpener { id: string, label: unknown, match: string[] }
// A pattern on a file name, as the tool reads it: `*`, `?` and `[...]` (`[!...]` negates), without regard to case
function pattern (glob: string): RegExp {
  const re = glob.replace(/\[(!?)(\]?[^\]]*)\]|[*?]|[.+^${}()|\\[\]]/g, (m, not, set) => (set !== undefined ? `[${not ? '^' : ''}${set.replace(/\\/g, '\\\\')}]` : m === '*' ? '.*' : m === '?' ? '.' : '\\' + m))
  try { return new RegExp(`^${re}$`, 'is') } catch { return /(?!)/ }
}
export function openerFor (openers: unknown, path: string): FileOpener | undefined {
  const name = path.slice(path.lastIndexOf('/') + 1)
  return (Array.isArray(openers) ? openers as FileOpener[] : []).find(o => Array.isArray(o?.match) && o.match.some(p => typeof p === 'string' && pattern(p).test(name)))
}

const target = (root: Root, path: string) => `${root}:${path}`
const OPEN = 'file.open'
const time = (o: any) => Date.parse(o?.at) || 0
const asked = new Map<string, number>()    // run and target -> when this page last asked
const AGAIN = 2 * 60 * 1000                // interval for asking again for a file that keeps changing while open
const FIXED = ['binary', 'withheld', 'large', 'denied', 'off']   // reasons that give the same result when asked again unless the file changes
const texts = new Map<string, { text: string, encoding: string }>()
const KEEP_TEXTS = 20

// state (decides what the page shows):
//  binary, withheld, link, large, gone, denied, off, error   why the content is not shown
//  nodb, guest    in this view, or for this viewer, the content cannot be requested
//  wait, asking, sending, late, unsent    connecting, asked, being sent, not reaching the session, cannot be recorded in the DB
//  reading, broken  reading the content received, or unable to read it
//  text  can be shown
// via, format: the opener that made the text and how to show it ('' = the file as it is)
export interface Content { text: string, encoding: string, via: string, format: string }
export interface Opened { state: string, message: string, content: Content | null, size: number, mtime: number, refreshing: boolean }
export function useFile (run: string, root: Root, path: string, tree: () => Tree | undefined, now: () => number, openers: () => unknown) {
  const name = target(root, path)
  const mine = (o: any) => o.kind === OPEN && o.run === run && o.target === name
  const newest = (list: any[]) => list.reduce((a, b) => (!a || time(b) > time(a) ? b : a), null)
  const entry = computed(() => tree()?.byPath.get(path))
  const opener = computed(() => openerFor(openers(), path))
  const reply = computed(() => newest([...replies.values()].filter(mine)))
  const done = computed(() => newest([...replies.values()].filter(o => mine(o) && o.state === 'applied' && o.asset)))
  const waiting = computed(() => newest([...local.filter(mine), ...[...requests.values()].filter(o => mine(o) && !replies.has(o.id)), ...[...replies.values()].filter(o => mine(o) && o.state === 'accepted')]))
  const unsent = ref(false)
  const content = ref<Content & { size: number, mtime: number } | null>(null)
  const broken = ref(false)

  // Whether the listing is newer than the reply (both times come from the clock of the same machine)
  const newer = (o: any) => (tree()?.at || 0) * 1000 > (Date.parse(o.taken_at) || 0)
  const known = computed(() => {   // reasons decided by the listing alone
    const e = entry.value
    const t = tree()
    if (!opener.value && NOT_TEXT.test(path)) return 'binary'
    if (e?.kind === 'h') return 'withheld'
    if (e?.kind === 'l') return 'link'
    if (e?.children) return 'gone'
    if (!opener.value && e && e.size > t!.max) return 'large'
    if (t && t.state === 'ok' && !e && !t.more && (!reply.value || newer(reply.value))) return 'gone'
    return ''
  })
  const fresh = computed(() => {   // whether the current reply is enough
    const o = reply.value
    if (!o) return false
    if (o.state === 'applied') return !entry.value || !newer(o) || (o.size === entry.value.size && o.mtime === entry.value.mtime)
    return FIXED.includes(o.why) && !(entry.value && entry.value.mtime * 1000 > Date.parse(o.taken_at))
  })

  function ask () {
    unsent.value = false
    broken.value = false
    asked.set(run + ' ' + name, Date.now())
    const entry = write({ id: newId(), run, kind: OPEN, target: name, args: {}, text: '', at: stamp() }, () => { discard(entry.id); unsent.value = true })
  }
  // Ask when needed. Decide only after the earlier replies have been read, so as not to ask again right after a reload. A file asked once is asked again only when it changed, after an interval
  watch(() => [known.value, fresh.value, waiting.value?.id, conn.answered, conn.mode, conn.role, now()], () => {
    if (known.value || fresh.value || waiting.value || unsent.value || !conn.answered || conn.mode !== 'db' || conn.role !== 'owner' || document.hidden) return
    const last = asked.get(run + ' ' + name)
    if (last && (!reply.value || !newer(reply.value) || Date.now() - last < AGAIN)) return
    ask()
  }, { immediate: true })

  let gone = false
  onBeforeUnmount(() => { gone = true })
  watch(() => done.value?.asset, async id => {
    broken.value = false
    if (!id) return
    const { size, mtime, via = '', format = '' } = done.value
    try {
      if (!texts.has(id)) {
        texts.set(id, await asset(id))
        if (texts.size > KEEP_TEXTS) texts.delete(texts.keys().next().value!)
      }
      if (!gone && done.value?.asset === id) content.value = { ...texts.get(id)!, size, mtime, via, format }
    } catch { if (!gone && done.value?.asset === id) broken.value = true }
  }, { immediate: true })

  const opened = computed<Opened>(() => {
    const e = entry.value
    const o = reply.value
    const w = waiting.value
    const out = (state: string, message = ''): Opened => ({ state, message, content: null, size: e?.size ?? o?.size ?? 0, mtime: e?.mtime ?? o?.mtime ?? 0, refreshing: false })
    if (known.value) return out(known.value)
    if (conn.mode === 'none') return out('nodb')
    if (conn.mode === 'wait' || conn.role === 'wait' || (conn.mode === 'db' && conn.role === 'owner' && !conn.answered && !o)) return out('wait')
    if (conn.role !== 'owner') return out('guest')
    if (o && o.state !== 'accepted' && o.state !== 'applied' && !w) return out(FIXED.includes(o.why) || o.why === 'gone' ? o.why : o.why === 'dir' ? 'gone' : 'error', tr(o.result))
    if (content.value) return { ...out('text'), content: content.value, size: content.value.size, mtime: content.value.mtime, refreshing: !!w }   // keep showing the previous content until the new one arrives
    if (unsent.value) return out('unsent')
    if (broken.value && !w) return out('broken')
    if (done.value && !w) return out('reading')
    if (w && replies.has(w.id)) return out('sending')
    if (w && (w.noWake || !['wait', 'available'].includes(conn.wake) || now() - time(w) > cfg.receipt_ms)) return out('late')
    return out('asking')
  })
  return { opened, opener, ask }
}

// ---- Files pointed to by values of job-definition fields ----
// root, path: where it is in the input or output folder. A file elsewhere has no root. place: the written place, for copying
export interface FieldFile { root?: Root, path: string, place: string, value: string }
// A written place outside the two folders counts as a file only when its name has an extension
const PLACE = /^(~\/|\/|[\w.-]+:(?![/\s]))[^\n]*\.[a-z0-9]{1,8}$/i
export const isPlace = (value: any): boolean => typeof value === 'string' && PLACE.test(value)
// Values of the form "{in_dir}/..." or "{output_dir}/...", the path of runs that make one task per input file, and written places
export function fieldFile (d: any, key: string, value: any): FieldFile | null {
  if (typeof value !== 'string' || !value) return null
  const inside = (root: Root, path: string): FieldFile => ({ root, path, place: placePath(d, root, path, !path.endsWith('/')) || value, value })
  const m = /^\{(in_dir|output_dir)\}\/(.+)$/.exec(value)
  if (m) return inside(m[1] === 'in_dir' ? 'in' : 'out', m[2])
  if (d?.job?.in_vars?.includes(key) && !/^[/~{]/.test(value)) return inside('in', value)
  if (!isPlace(value)) return null
  for (const root of ['in', 'out'] as const) {
    const dir = placePath(d, root)
    if (dir && value.startsWith(dir)) return inside(root, value.slice(dir.length))
  }
  return { path: value, place: value, value }
}
// The entry that shows such a value as a row like those of the folder view. Without a tree, only the name and location are shown
export function varEntry (f: { root: Root, path: string }, value: string, tree?: Tree): Entry {
  const path = f.path.replace(/\/+$/, '')
  const e = tree?.byPath.get(path)
  const missing = !e && tree?.state === 'ok' && !tree.more
  return { path: target(f.root, path), name: f.path, kind: e?.kind ?? (missing ? 'm' : f.path.endsWith('/') ? 'dir' : ''), size: e ? e.size : -1, mtime: e?.mtime || 0, count: e?.count || 0, get about () { return ROOT_NAMES[f.root] }, tip: value }
}
