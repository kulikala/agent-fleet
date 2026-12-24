// Dates, times and durations, in the viewer's language and the browser's time zone
import { dateFormat, t } from './i18n'

const STAMP: Intl.DateTimeFormatOptions = { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
// Month, day, hour and minute of a time stamp. Text that is not a time is returned as is
export function fmt (s?: string | null): string {
  if (!s) return ''
  const d = new Date(s)
  return isNaN(d.getTime()) ? String(s) : dateFormat(STAMP).format(d)
}
export const niceStep = (x: number) => { if (!(x > 0)) return 1; const p = 10 ** Math.floor(Math.log10(x)); const f = x / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p }
// Minutes that local time is ahead of UTC at a given time (for chart axes that start at local midnight)
export const zoneMs = (ms: number): number => -new Date(ms).getTimezoneOffset() * 60000
export const hm = (ms: number): string => dateFormat({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(ms))
export const md = (ms: number): string => dateFormat({ month: 'numeric', day: 'numeric' }).format(new Date(ms))
// The time from start to finish
export function span (from?: string | null, to?: string | null): string {
  const sec = Math.round((Date.parse(to || '') - Date.parse(from || '')) / 1000)
  if (!(sec >= 0)) return ''
  if (sec < 60) return t('ui.span.seconds', { count: sec })
  const min = Math.round(sec / 60)
  return min < 60 ? t('ui.span.minutes', { count: min }) : t('ui.span.hours_minutes', { hours: Math.floor(min / 60), minutes: min % 60 })
}
// A job-definition value as one line. Lists are joined with the list separator of the language
export const varText = (v: any): string => (Array.isArray(v) ? v.join(t('ui.common.list_sep')) : String(v ?? ''))
