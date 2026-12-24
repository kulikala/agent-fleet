// Optional items registered on the machine that builds the status (`status.ui_items`): extra values shown on
// overview cards, in task rows and the task panel, and in the worker panel. The page renders them generically
import { label, num, t } from './i18n'

export type Where = 'overview' | 'task' | 'worker'
export interface UiItem { id: string, where: Where, format: 'text' | 'number' | 'percent' | 'link' | 'badge', label: string }
const FORMATS = ['text', 'number', 'percent', 'link', 'badge']

export function uiDefs (d: any, where: Where): UiItem[] {
  return (d?.ui_items?.defs || []).filter((x: any) => x && x.where === where && typeof x.id === 'string').map((x: any) => ({
    id: x.id, where, format: FORMATS.includes(x.format) ? x.format : 'text', get label () { return label(x.label) || x.id }
  }))
}
// The value of an item: for the overview by item id; for a task or worker by its id or name, then the item id
export function uiValue (d: any, item: UiItem, key = ''): any {
  const values = d?.ui_items?.values?.[item.where]
  return item.where === 'overview' ? values?.[item.id] : values?.[key]?.[item.id]
}
export const uiEmpty = (v: any): boolean => v == null || v === ''
// Only https links are shown as links
export const uiLink = (v: any): string => (v && typeof v === 'object' && typeof v.url === 'string' && /^https:\/\/\S+$/.test(v.url) ? v.url : '')
// The value as text (what is shown, and what column widths are measured with)
export function uiText (item: UiItem, v: any): string {
  if (uiEmpty(v)) return ''
  if (item.format === 'link') return v && typeof v === 'object' ? String(v.text || v.url || '') : String(v)
  if (item.format === 'number') return num(v) || String(v)
  if (item.format === 'percent') return num(v) ? t('ui.common.percent', { value: num(v) }) : String(v)
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}
