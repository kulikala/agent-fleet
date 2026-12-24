// Remember in the browser, per page, the place last viewed (run, tab, filters, open panels, scroll position).
// An artifact page loses the URL # on reload, so the URL alone cannot bring the same view back
import { cfg } from './send'

export interface Panel { kind: string, key?: any }
export interface Place { run: string, tab: string, filters: Record<string, any>, panels: Panel[], y: number }

const key = () => `agent-fleet-place:${cfg.slug || location.pathname}`
export function loadPlace (): Place | null {
  try {
    const p = JSON.parse(localStorage.getItem(key())!)
    return p && typeof p.run === 'string' && typeof p.tab === 'string' ? { run: p.run, tab: p.tab, filters: p.filters || {}, panels: Array.isArray(p.panels) ? p.panels : [], y: +p.y || 0 } : null
  } catch { return null }
}
export function savePlace (p: Place) { try { localStorage.setItem(key(), JSON.stringify(p)) } catch {} }
