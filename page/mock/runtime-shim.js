// Browser side of the artifact runtime stand-in (served by runtime.ts): defines window.claude.use().
(() => {
  const call = async (fn, args = {}) => {
    const res = await fetch('/__mock/rpc', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ fn, args }) })
    const { value, error } = await res.json()
    if (error) throw error
    return value
  }
  const freeze = v => {
    if (v && typeof v === 'object') { Object.values(v).forEach(freeze); Object.freeze(v) }
    return v
  }
  const plain = v => JSON.parse(JSON.stringify(v))
  const idOf = path => path.slice(path.lastIndexOf('/') + 1)
  const parentOf = path => path.slice(0, path.lastIndexOf('/'))

  // ---- db ----
  const committed = new Map()   // path -> { data, key }: what the server holds
  const pending = new Map()     // path -> { data, key }: this page's writes not yet confirmed
  const listeners = new Set()
  const waiting = []            // { seq, resolve }: callers waiting for the event stream to reach seq
  let seq = -1
  let writes = 0
  let ready = null

  function advance (to) {
    seq = to
    for (let i = waiting.length - 1; i >= 0; i--) if (waiting[i].seq <= seq) waiting.splice(i, 1)[0].resolve()
  }
  const reached = to => to <= seq ? Promise.resolve() : new Promise(resolve => waiting.push({ seq: to, resolve }))

  // Opens the event stream once; resolves when the current documents have arrived.
  function open () {
    ready ||= new Promise(resolve => {
      const events = new EventSource('/__mock/events')
      events.addEventListener('dump', e => {
        const dump = JSON.parse(e.data)
        committed.clear()
        for (const d of dump.docs) committed.set(d.path, { data: freeze(d.data), key: `${dump.seq}:${d.version}` })
        advance(dump.seq)
        resolve()
        refresh()
      })
      events.addEventListener('change', e => {
        const change = JSON.parse(e.data)
        for (const c of change.changes) {
          if (c.data) committed.set(c.path, { data: freeze(c.data), key: `${change.seq}:${c.version}` })
          else committed.delete(c.path)
        }
        advance(change.seq)
        refresh()
      })
    })
    return ready
  }

  const current = path => pending.get(path) || committed.get(path)
  const keyOf = path => current(path)?.key || 'none'
  function docSnapshot (path) {
    const entry = current(path)
    return Object.freeze({
      id: idOf(path),
      exists: !!entry,
      data: () => entry?.data,
      metadata: Object.freeze({ fromCache: false, hasPendingWrites: pending.has(path) })
    })
  }
  const members = collection => [...new Set([...committed.keys(), ...pending.keys()])].filter(p => parentOf(p) === collection).sort()
  function collectionSnapshot (paths) {
    const docs = paths.map(p => { const entry = current(p); return Object.freeze({ id: idOf(p), data: () => entry.data }) })
    return Object.freeze({ empty: !docs.length, docs: Object.freeze(docs), metadata: Object.freeze({ fromCache: false }) })
  }

  // Calls the listener when what it watches differs from what it last saw.
  function emit (l) {
    const paths = l.isDoc ? [l.path] : members(l.path)
    const key = paths.map(p => `${p}=${keyOf(p)}`).join()
    if (key === l.key) return
    l.key = key
    const snapshot = l.isDoc ? docSnapshot(l.path) : collectionSnapshot(paths)
    try { l.next(snapshot) } catch (e) { console.error(e) }
  }
  function refresh () { for (const l of listeners) if (l.live) emit(l) }
  function listen (path, isDoc, next) {
    const l = { path, isDoc, next, live: false, key: null }
    listeners.add(l)
    open().then(() => setTimeout(() => {
      if (!listeners.has(l)) return
      l.live = true
      emit(l)
    }, 0))
    return () => { listeners.delete(l) }
  }

  // The write shows in this page's snapshots at once (hasPendingWrites) and is rolled back if the server refuses it.
  async function write (path, op, value) {
    const data = plain(value)
    await open()
    const have = current(path)
    if (op === 'update' && !have) throw { code: 'invalid_argument', message: 'no document to update: ' + path }
    const entry = { data: freeze(op === 'update' ? { ...have.data, ...data } : data), key: `p${++writes}` }
    pending.set(path, entry)
    refresh()
    try {
      const done = await call('db.' + op, { path, data })
      await reached(done.seq)
    } finally {
      if (pending.get(path) === entry) pending.delete(path)
      refresh()
    }
  }

  const db = Object.freeze({
    doc: path => Object.freeze({
      async get () {
        await open()
        const done = await call('db.get', { path })
        await reached(done.seq)
        return docSnapshot(path)
      },
      set: data => write(path, 'set', data),
      update: data => write(path, 'update', data),
      onSnapshot: next => listen(path, true, next)
    }),
    collection: path => Object.freeze({ onSnapshot: next => listen(path, false, next) })
  })

  // ---- comments ----
  const comments = Object.freeze({
    canSendToClaude: () => call('comments.canSendToClaude'),
    sendToClaude: async ({ anchor, threadId, text }) => call('comments.sendToClaude', { anchor, threadId, text }),
    async anchorFor (element) {
      const box = element.getBoundingClientRect()
      const path = element.id ? '#' + CSS.escape(element.id) : element.tagName.toLowerCase()
      return { path, x: Math.round(box.left + box.width / 2 + scrollX), y: Math.round(box.top + box.height / 2 + scrollY) }
    }
  })

  // ---- user ----
  // The viewer is fixed when the page asks for the capability.
  const userFor = viewer => Object.freeze({
    id: async () => viewer.id,
    isOwner: async () => !!viewer.isOwner,
    can: async name => viewer.can === null ? null : !!viewer.can?.[name]
  })

  const provided = new Map()
  function use (name) {
    if (!provided.has(name)) {
      provided.set(name, call('use', { name }).then(({ available, viewer }) => {
        if (!available) return null
        return name === 'db' ? db : name === 'comments' ? comments : name === 'user' ? userFor(viewer) : null
      }).catch(() => null))
    }
    return provided.get(name)
  }
  window.claude = Object.freeze({ use })
})()
