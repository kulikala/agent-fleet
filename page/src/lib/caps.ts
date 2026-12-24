// Usage windows, caps and usage: how `usage_cap` is read, the choices, and the texts that describe them
import { fmt } from './format'
import { has, t, tr } from './i18n'

// A cap: `usage_cap` is 'none', '90'/'95', 'weekly-spread' or { five_hour, seven_day } (read the same way as the tool does).
// '90'/'95' put that value on the 5-hour window and 95% on the 7-day window. 'weekly-spread' spreads the 7-day window
// over the remaining days and sets the 5-hour window by the time of day (60% by day, 80% at night).
// { seven_day: 'spread' } spreads the 7-day window and uses the written value for the 5-hour window (no cap when absent).
// The page sends either this pair form or 'none'
export function capOf (c) {
  if (c == null || c === 'none') return { five_hour: null, seven_day: null }
  const n = v => (v == null || v === 'none' ? null : v)
  if (typeof c === 'object') return { five_hour: n(c.five_hour), seven_day: n(c.seven_day) }
  if (/^\d+$/.test(String(c))) return { five_hour: +c, seven_day: 95 }
  if (c === 'weekly-spread') return { five_hour: 'auto', seven_day: 'spread' }
  return { five_hour: null, seven_day: null }
}
// The cap that the setting gives: a number, explicitly none (null), or not decided by the setting (undefined: spread over days)
export function capFromSetting (cap, which) {
  const v = capOf(cap)[which]
  if (typeof v === 'number') return v
  return v == null && cap != null ? null : undefined
}
// Usage level: `over` at the cap, `near` from 10 points below it
export const useLevel = w => (w.pct == null || w.cap == null ? 'ok' : w.pct >= w.cap ? 'over' : w.pct >= w.cap - 10 ? 'near' : 'ok')
export function windows (r) {
  const u = r.usage || {}
  return ['five_hour', 'seven_day'].map(k => {
    const w = u[k]
    const s = capFromSetting(r.usage_cap, k)
    const cap = s !== undefined ? s : (w?.cap ?? null)
    const p = w?.pct == null ? null : Math.round(w.pct)
    return { key: k, get label () { return winName(k) }, pct: p, cap, resets: w?.resets, over: p != null && cap != null && p >= cap }
  })
}
// A cap that is only a number is already on the usage bar, so no text is needed for it
export function capRule (c) {
  if (c === 'weekly-spread') return t('ui.cap.rule.weekly_spread')
  if (capOf(c).seven_day === 'spread') return t('ui.cap.rule.spread')
  return ''
}
// The name of a usage window. Windows come from the engine, so an unknown key is shown as is
export const winName = (k: string): string => (has(`ui.usage.window.${k}.name`) ? t(`ui.usage.window.${k}.name`) : k)
const winShort = (k: string): string => (has(`ui.usage.window.${k}.short`) ? t(`ui.usage.window.${k}.short`) : k)
export const capLabel = v => (v == null || v === 'none' ? t('ui.cap.none') : v === 'spread' || v === 'weekly-spread' ? t('ui.cap.spread') : v === 'auto' ? t('ui.cap.auto') : t('ui.common.percent', { value: v }))
export const capName = c => { const o = capOf(c); return t('ui.cap.name', { five_hour: capLabel(o.five_hour), seven_day: capLabel(o.seven_day) }) }
export const capVal = (r, w) => { const v = capOf(r.usage_cap)[w]; return v == null ? 'none' : String(v) }
export const capOpts = (r, w) => {
  const base: { value: string, label: string, disabled?: boolean }[] = ['50', '60', '70', '80', '90', '95'].map(v => ({ value: v, label: t('ui.common.percent', { value: v }) }))
  base.push({ value: 'none', label: t('ui.cap.option.none') })
  if (w === 'seven_day') base.push({ value: 'spread', label: t('ui.cap.spread') })
  const cur = capVal(r, w)
  if (!base.some(o => o.value === cur)) base.unshift({ value: cur, label: capLabel(cur === 'auto' ? 'auto' : +cur), disabled: cur === 'auto' })
  return base
}
export const capTitle = (r, w) => (r.released ? t('ui.cap.title.released') : capVal(r, w) === 'auto' ? t('ui.cap.title.auto') : t('ui.cap.title.window', { window: winName(w) }))
// Change one window and return a `usage_cap`, in the form the tool accepts: 'none' or { five_hour, seven_day }
// (the 7-day value may be 'spread'). A 5-hour cap set by the time of day ('weekly-spread') becomes no cap when the other window changes
export function capCompose (cur, w, v) {
  if (v === 'auto') return cur
  const o = capOf(cur)
  if (o.five_hour === 'auto') o.five_hour = null
  o[w] = v === 'none' ? null : v === 'spread' ? 'spread' : +v
  const out: { five_hour?: any, seven_day?: any } = {}
  if (o.five_hour != null) out.five_hour = o.five_hour
  if (o.seven_day != null) out.seven_day = o.seven_day
  return Object.keys(out).length ? out : 'none'
}
export const useTip = w => w.pct == null || w.cap == null ? '' : w.pct >= w.cap ? t('ui.usage.tip.reached', { cap: w.cap }) : t('ui.usage.tip.left', { cap: w.cap, count: w.cap - w.pct })
// The usage rows of the worker panel: every window in usage.windows (5-hour, 7-day and the model-specific 7-day window first,
// the rest in data order). Without usage.windows only five_hour and seven_day are shown. The cap line is drawn on those two only.
// A window whose value (observed_at) is 10 minutes or more older than the newest one says when it was read
const WORDER = ['five_hour', 'seven_day', 'seven_day_overage_included']
const STALE_MS = 10 * 60 * 1000
export interface UsageRow { key: string, label: string, pct: number | null, cap: number | null, resets?: string | null, over: boolean, capable: boolean, note: string }
export function usageRows (r): UsageRow[] {
  const base = Object.fromEntries(windows(r).map((w, i) => [['five_hour', 'seven_day'][i], w]))
  const ws = r.usage?.windows && typeof r.usage.windows === 'object' ? r.usage.windows : {}
  const keys = Object.keys(ws)
  if (!keys.length) return ['five_hour', 'seven_day'].map(k => ({ ...base[k], key: k, label: winShort(k), capable: true, note: '' }))
  keys.sort((a, b) => (WORDER.indexOf(a) + 1 || 99) - (WORDER.indexOf(b) + 1 || 99))
  const ms = (v?: string) => (v ? new Date(v).getTime() : NaN)
  const latest = Math.max(...keys.map(k => ms(ws[k]?.observed_at)).filter(v => !isNaN(v)))
  return keys.map(k => {
    const w = ws[k] || {}
    const b = base[k]
    const pct = w.used_percent == null ? (b?.pct ?? null) : Math.round(w.used_percent)
    const cap = b ? b.cap : null
    const seen = ms(w.observed_at)
    const old = !isNaN(seen) && latest - seen > STALE_MS
    const note = !old ? '' : has(`ui.usage.window.${k}.stale`) ? t(`ui.usage.window.${k}.stale`, { time: fmt(w.observed_at) }) : t('ui.usage.as_of_value', { time: fmt(w.observed_at) })
    return { key: k, label: winShort(k), pct, cap, resets: w.resets_at || b?.resets || null, over: pct != null && cap != null && pct >= cap, capable: !!b, note }
  })
}

// How the usage reading stands: reading (after a register or start request, no new value yet), failed (with the reason),
// old, ok, or none. A value is old when it was read more than 30 minutes ago or when the reset time of the 5-hour or
// 7-day window has passed (the same condition as the tool). Other windows are not judged this way, since a re-read
// does not update them. `trigger` is the time of the register or start request (0 when there is none)
const OLD_MS = 30 * 60 * 1000
const READING_MS = 5 * 60 * 1000
export interface UsageInfo { key: 'reading' | 'failed' | 'old' | 'ok' | 'none', text: string, title: string, old: boolean, oldWin: Record<string, boolean> }
export function usageInfo (r, nowMs: number, trigger = 0): UsageInfo {
  const u = r?.usage || {}
  const at = Date.parse(u.at) || 0
  const read = Date.parse(u.read_at) || at
  const oldWin: Record<string, boolean> = {}
  for (const [k, w] of Object.entries<any>({ ...(u.windows || {}), five_hour: u.five_hour, seven_day: u.seven_day })) {
    const rs = Date.parse(w?.resets_at ?? w?.resets)
    if (rs && read && rs <= nowMs) oldWin[k] = true
  }
  const stale = !!read && (nowMs - read > OLD_MS || !!oldWin.five_hour || !!oldWin.seven_day)
  const when = read ? t('ui.usage.as_of', { time: fmt(new Date(read).toISOString()) }) : ''
  if (trigger && read < trigger && nowMs - trigger < READING_MS) return { key: 'reading', text: t('ui.usage.reading'), title: t('ui.usage.reading_title'), old: !!read, oldWin }
  if (u.error) {
    const reason = tr(u.error)
    const shown = at ? t('ui.usage.failed_shown', { time: fmt(new Date(at).toISOString()) }) : ''
    return { key: 'failed', text: t('ui.usage.failed', { reason }), title: t('ui.usage.failed_title', { when: when || t('ui.usage.no_time'), reason }) + shown, old: !!at, oldWin }
  }
  if (!read) return { key: 'none', text: t('ui.usage.none'), title: t('ui.usage.none_title'), old: false, oldWin }
  if (stale) return { key: 'old', text: t('ui.usage.old', { when }), title: nowMs - read > OLD_MS ? t('ui.usage.old_title.age') : t('ui.usage.old_title.reset'), old: true, oldWin }
  return { key: 'ok', text: when, title: '', old: false, oldWin }
}
