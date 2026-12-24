// Tabs that the machine building the status adds to the built-in ones (`status.ui_items.tabs`). A tab only arranges
// things the page already knows how to draw; blocks and ids the page does not know are left out
import { label } from './i18n'

export type TabBlock =
  | { kind: 'values', items: string[] }
  | { kind: 'table', rows: 'task' | 'worker', columns: string[] }
  | { kind: 'table', rows: 'command', id: string }
  | { kind: 'markdown', id: string }
  | { kind: 'action', label: unknown, text: string }
export interface ExtraTab { key: string, id: string, icon: string, label: string, short: string, blocks: TabBlock[], cut: boolean }

const ID = /^[A-Za-z0-9][A-Za-z0-9._-]*$/
const strings = (v: unknown): v is string[] => Array.isArray(v) && v.every(x => typeof x === 'string')
function known (b: any): b is TabBlock {
  if (b?.kind === 'values') return strings(b.items)
  if (b?.kind === 'table') return b.rows === 'command' ? typeof b.id === 'string' : (b.rows === 'task' || b.rows === 'worker') && strings(b.columns)
  if (b?.kind === 'markdown') return typeof b.id === 'string'
  return b?.kind === 'action' && typeof b.text === 'string' && !!b.text
}

export function extraTabs (d: any): ExtraTab[] {
  const list = d?.ui_items?.tabs
  return (Array.isArray(list) ? list : []).filter((x: any) => x && typeof x.id === 'string' && ID.test(x.id) && Array.isArray(x.blocks)).map((x: any) => {
    const name = () => label(x.label) || x.id
    return { key: x.id, id: 'x-' + x.id, icon: typeof x.icon === 'string' ? x.icon : '', get label () { return name() }, get short () { return name() }, blocks: x.blocks.filter(known), cut: !!x.cut }
  })
}
export const tabValue = (d: any, tab: string, block: string): any => d?.ui_items?.values?.tab?.[tab]?.[block]
