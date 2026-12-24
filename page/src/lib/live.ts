// Receiving the status. The DB holds only a reference at runs/<run id>, { title, rev, parts: { part name: asset id } }; the parts themselves are assets (/_blob/<asset id>).
// The content of an asset id never changes, so when the reference changes only the assets not yet held are read. The display switches once, after all have arrived,
// so a status never mixes old and new parts. The references of all runs arrive through one subscription; assets are read only for the run shown
import { unpack } from './pack'
import { joinParts, readPart } from './parts'

interface Ref { title?: string, rev: number, parts?: Record<string, string> }
export interface RunFeed {
  // The runs registered for the page. complete: the latest list of the DB (not from cache)
  list: (runs: { runId: string, title: string }[], complete: boolean) => void
  apply: (runId: string, d: any) => void
  onShow: (show: (runId: string) => void) => void   // takes the function to call when the run shown changes
}

const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

// retry: wait times before reading again. When used up, keep using the last one and report with stale(true)
export function followRuns (db: any, feed: RunFeed, retry: number[], failed: () => void, stale: (on: boolean) => void): void {
  const refs = new Map<string, Ref>()
  const read = new Map<string, { ref: Ref, d: any }>()   // reference and status shown
  const store = new Map<string, Map<string, any>>()      // run id -> asset id -> part read
  const loading = new Map<string, Promise<any>>()        // assets being read. Parts that finish are used even if the reference changed
  let shown = ''
  let turn = 0

  function part (have: Map<string, any>, name: string, id: string): Promise<any> {
    if (have.has(id)) return have.get(id)
    let p = loading.get(id)
    if (!p) {
      p = fetch('/_blob/' + encodeURIComponent(id)).then(async res => {
        if (!res.ok) throw new Error(String(res.status))
        const value = readPart(name, await unpack(await res.text()))
        have.set(id, value)
        return value
      }).finally(() => loading.delete(id))
      loading.set(id, p)
    }
    return p
  }

  async function load () {
    const runId = shown
    const ref = refs.get(runId)
    const last = read.get(runId)
    if (!ref?.parts || (last && ref.rev <= last.ref.rev)) return
    const mine = ++turn   // invalidated by a later reference or a switch of run (an old status arriving late is not shown)
    const have = store.get(runId) || new Map<string, any>()
    store.set(runId, have)
    // Folder listings (parts starting with f) are read by lib/files.ts when a panel opens
    const names = Object.entries(ref.parts).filter(([name]) => name[0] !== 'f')
    const trees = Object.fromEntries((['in', 'out'] as const).filter(root => ref.parts!['f' + root] && ref.parts![`f${root}d`]).map(root => [root, [ref.parts!['f' + root], ref.parts![`f${root}d`]]]))
    for (let i = 0; mine === turn; i++) {
      const got = await Promise.allSettled(names.map(async ([name, id]) => [name, await part(have, name, id)] as [string, any]))
      if (mine !== turn) return
      try {
        const d = joinParts(new Map(got.map(g => { if (g.status === 'rejected') throw g.reason; return g.value })), last?.d)
        d.trees = trees
        read.set(runId, { ref, d })
        const ids = new Set(names.map(([, id]) => id))
        for (const id of [...have.keys()]) if (!ids.has(id)) have.delete(id)
        stale(false)
        feed.apply(runId, d)
        return
      } catch {
        if (i + 1 >= retry.length) stale(true)
        await sleep(retry[Math.min(i, retry.length - 1)])
      }
    }
  }
  db.collection('runs').onSnapshot((snap: any) => {
    if (snap.metadata.fromCache && snap.empty) return
    refs.clear()
    for (const doc of snap.docs) refs.set(doc.id, doc.data())
    for (const id of [...read.keys(), ...store.keys()]) if (!refs.has(id)) { read.delete(id); store.delete(id) }
    feed.list([...refs].map(([runId, r]) => ({ runId, title: r.title || runId })), !snap.metadata.fromCache)
    load()
  }, failed)
  feed.onShow(runId => {
    if (runId === shown) return
    shown = runId
    turn++
    stale(false)
    load()
  })
}
