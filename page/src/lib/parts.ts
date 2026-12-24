// Read the parts of a status (split by the tool) and join them into one status.
// base   counts, workers, times, the newest events that are not in a part yet, and task rows that differ from the task parts
// job    the job definition
// i18n   the language packs
// t<n>   task rows in job order, e<n> events from the oldest
// A part never changes, so the row objects of an unchanged part are reused in the next status
import { finish } from './data'

const EVENT_KEYS = ['at', 'runner', 'host', 'what', 'task', 'text']
const events = (part: any) => part.rows.map((row: any[], i: number) => {
  const e: any = { n: part.from + i, ms: Date.parse(row[0]) || 0 }
  EVENT_KEYS.forEach((k, j) => { e[k] = row[j] })
  return e
})

export function readPart (name: string, raw: any): any {
  if (name === 'job' || name === 'i18n') return raw
  if (name === 'base') return { ...raw, events: { from: raw.events.from, rows: events(raw.events) } }
  return { from: raw.from, rows: name[0] === 'e' ? events(raw) : raw.rows }
}

const same = (a: any, b: any) => a === b || (!!a && !!b && typeof a === 'object' && JSON.stringify(a) === JSON.stringify(b))
// parts: part name -> value of readPart. before: the status shown so far; an unchanged event keeps its object,
// so that the selected row stays selected
export function joinParts (parts: Map<string, any>, before: any): any {
  const base = parts.get('base')
  const inOrder = (kind: string) => [...parts].filter(([name]) => new RegExp(`^${kind}\\d+$`).test(name)).sort(([a], [b]) => +a.slice(1) - +b.slice(1)).map(([, p]) => p)
  const tasks = new Array(base.count)
  for (const p of inOrder('t')) for (let i = 0; i < p.rows.length && p.from + i < base.count; i++) tasks[p.from + i] = p.rows[i]
  for (const i in base.tasks) tasks[+i] = base.tasks[i]
  const list: any[] = []
  for (const p of [...inOrder('e'), base.events]) {
    if (p.from !== list.length) throw new Error('event parts are incomplete')
    if (!p.linked) {
      p.linked = true
      p.rows.forEach((e: any, i: number) => { const o = before?.events[e.n]; if (o && EVENT_KEYS.every(k => same(o[k], e[k]))) p.rows[i] = o })
    }
    for (const e of p.rows) list.push(e)
  }
  if (tasks.includes(undefined)) throw new Error('task parts are incomplete')
  const { count, ...rest } = base
  return finish({ ...rest, ...(parts.has('i18n') ? { i18n: parts.get('i18n') } : {}), job: parts.get('job'), tasks, events: list })
}
