// Data for the change-over-time charts: task counts per state over time, and the cumulative cost over time
import { t } from './i18n'
import { STATES } from './words'

// Change over time: walk the state changes of the tasks once in time order, adding and subtracting to get the counts at each point.
// Before the first event, tasks with prerequisites (prerequisite tasks or a previous stage) are blocked, the others not started.
// The last point (time of the last event, start or finish) matches the current states of the status. Skipped tasks are not counted
const EV_STATE = { 'task.started': 'running', 'task.resumed': 'running', 'task.paused': 'paused', 'task.stopped': 'paused', 'task.failed': 'failed', 'task.done': 'done' }
const CHART_STATES = ['done', 'running', 'paused', 'blocked', 'failed', 'pending']
export function buildTrend (d: any, stageNames: string[], hostNames: string[]) {
  const tasks = (d?.tasks || []).filter(x => x.state !== 'skipped')
  const ms = s => { if (!s) return null; const v = Date.parse(s); return isNaN(v) ? null : v }
  const tr = new Map<string, { t: number, st: string }[]>()
  let lo = Infinity
  let hi = -Infinity
  const seen = t => { if (t < lo) lo = t; if (t > hi) hi = t }
  const add = (id, t, st) => { if (t == null) return; const list = tr.get(id); if (list) list.push({ t, st }); else tr.set(id, [{ t, st }]); seen(t) }
  for (const e of d?.events || []) {
    if (!e.ms) continue
    seen(e.ms)
    const state = typeof e.what === 'string' ? EV_STATE[e.what] : undefined
    if (e.task && state) add(e.task, e.ms, state)
  }
  for (const x of tasks) {
    if (x.started && !tr.get(x.id)?.some(z => z.st === 'running')) add(x.id, ms(x.started), 'running')
    if (x.finished && x.state === 'done' && !tr.get(x.id)?.some(z => z.st === 'done')) add(x.id, ms(x.finished), 'done')
  }
  const t1 = hi > -Infinity ? hi : ms(d?.generated) ?? Date.now()
  let t0 = hi > -Infinity ? lo : t1 - 3600000
  if (t1 - t0 < 600000) t0 = t1 - 600000
  const stIdx = Object.fromEntries(stageNames.map((s, i) => [s, i]))
  const v: Record<string, number> = {}
  const last: Record<string, number> = {}
  const moves: { t: number, from: string, to: string }[] = []
  for (const x of tasks) {
    const list = tr.get(x.id)
    let st = ((x.after && x.after.length) || stIdx[x.stage] > 0) && !(x.state === 'pending' && !list) ? 'blocked' : 'pending'
    v[st] = (v[st] || 0) + 1
    last[x.state] = (last[x.state] || 0) + 1
    if (!list) continue
    list.sort((a, b) => a.t - b.t)
    for (const z of list) { if (z.st !== st) moves.push({ t: z.t, from: st, to: z.st }); st = z.st }
  }
  moves.sort((a, b) => a.t - b.t)
  const pts: { t: number, v: Record<string, number> }[] = []
  let k = 0
  for (let t = t0; ; t = moves[k].t) {
    for (; k < moves.length && moves[k].t <= t; k++) { v[moves[k].from]--; v[moves[k].to] = (v[moves[k].to] || 0) + 1 }
    pts.push({ t, v: { ...v } })
    if (k >= moves.length || moves[k].t >= t1) break
  }
  pts.push({ t: t1, v: last })
  // Cost: add each task's cost at its finish time (or at the last point if it has none)
  const cs = tasks.filter(x => x.cost_usd).map(x => ({ t: Math.max(t0, Math.min(t1, ms(x.finished) ?? t1)), c: x.cost_usd, h: x.host || '' })).sort((a, b) => a.t - b.t)
  const cpts = [{ t: t0, v: { total: 0 } }]
  let sum = 0
  for (const c of cs) {
    sum += c.c
    const p = { t: c.t, v: { total: sum } }
    if (cpts[cpts.length - 1].t === p.t) cpts[cpts.length - 1] = p
    else cpts.push(p)
  }
  if (cpts[cpts.length - 1].t < t1) cpts.push({ ...cpts[cpts.length - 1], t: t1 })
  // The per-machine breakdown of the pointer tooltip is summed up to that time when the tooltip is shown
  const costBy = (t: number) => {
    const by: Record<string, number> = {}
    for (const c of cs) { if (c.t > t) break; by[c.h] = (by[c.h] || 0) + c.c }
    return hostNames.map(h => ({ label: h, v: by[h] || 0 }))
  }
  return { states: pts, cost: cpts, costBy, t0, t1 }
}
export const trendSeries = CHART_STATES.map(k => { const s = STATES.find(x => x.key === k)!; return { key: k, get label () { return s.label }, color: `var(--color-${s.tone})` } })
export const costSeries = [{ key: 'total', get label () { return t('ui.trend.cost_total') }, color: 'var(--color-run)' }]
export const usdTick = v => (v >= 1000 ? `${(v / 1000).toFixed(v % 1000 ? 1 : 0)}K` : String(Math.round(v * 100) / 100))
