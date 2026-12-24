// Read the status data. Each status is packed (lib/pack.ts) inside a script element.
// - one run: the element with id="status-data"
// - several runs, or simulated copies: elements with class="status-data"; data-run, data-label, data-short and
//   data-simulated carry the run id, the name in the run menu and the simulated mark
import { markRaw } from 'vue'
import { useI18n } from './i18n'
import { unpack } from './pack'

// One run (a simulated copy also counts as one run). `d` is null for a run that is listed in the DB
// but whose status has not arrived yet
export interface DataSet { label: string; short?: string; runId: string; d: any }

// Normalise a status (both the embedded one and one joined from parts).
// A status is replaced as a whole and never edited, so markRaw keeps Vue from observing every row
// (observing 10,000 rows makes each render slow)
export function finish (d: any, simulated = false): any {
  // Missing lists become empty, so a run without tasks still shows its empty state
  for (const k of ['tasks', 'runners', 'events', 'conflicts', 'hosts', 'engines']) if (!Array.isArray(d[k])) d[k] = []
  d.job = d.job && typeof d.job === 'object' ? d.job : {}
  d.simulated = simulated
  useI18n(d.i18n)
  return markRaw(d)
}

export async function loadSets (): Promise<DataSet[]> {
  const out: DataSet[] = []
  for (const el of document.querySelectorAll<HTMLScriptElement>('script#status-data, script.status-data')) {
    const text = (el.textContent || '').trim()
    if (!text) continue
    try {
      const d = await unpack(text)
      if (!d || typeof d !== 'object') continue
      finish(d, el.dataset.simulated === 'true')
      d.events.forEach((e: any, n: number) => { e.n = n; e.ms = Date.parse(e.at) || 0 })
      out.push({ label: el.dataset.label || d.job.title || d.job.name || d.job.run_id || '', short: el.dataset.short, runId: el.dataset.run || d.job.run_id || '', d })
    } catch (e) {
      console.error('cannot read the status data', e)
    }
  }
  return out
}
