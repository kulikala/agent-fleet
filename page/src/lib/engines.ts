// Worker engines. The list comes from the status (`status.engines`): each machine reports the engines it has,
// and the page builds the engine choice, the extra fields of a worker and the availability notes from that list only
import { label, t, tr } from './i18n'

export interface EngineField { key: string, label: string, type: 'text' | 'number' | 'select', options: { value: any, label: string }[], required: boolean }

export const engineSpec = (d: any, name: string): any => (d?.engines || []).find((e: any) => e && e.name === name) || null
// Whether workers of this engine read usage, and whether their runs report a cost. An engine the status does not list is taken to do both
export const readsUsage = (d: any, name: string): boolean => engineSpec(d, name)?.reads_usage !== false
export const measuresCost = (d: any, name: string): boolean => engineSpec(d, name)?.measures_cost !== false
// The display name of an engine; an engine that the status does not list is shown under its name
export const engineName = (d: any, name: string): string => label(engineSpec(d, name)?.label) || name || ''
// The extra fields a worker of this engine has (for example an account name)
export function engineFields (d: any, name: string): EngineField[] {
  return (engineSpec(d, name)?.fields || []).filter((f: any) => f && typeof f.key === 'string').map((f: any) => ({
    key: f.key,
    label: label(f.label) || f.key,
    type: f.type === 'number' || f.type === 'select' ? f.type : 'text',
    options: (Array.isArray(f.options) ? f.options : []).map((o: any) => (o && typeof o === 'object' ? { value: o.value, label: label(o.label) || String(o.value) } : { value: o, label: String(o) })),
    required: !!f.required
  }))
}
const filled = (v: any) => v != null && v !== ''
// The values a worker (or the arguments of an add request) carries for the fields of its engine
export const fieldRows = (d: any, r: any): { key: string, label: string, value: any }[] => engineFields(d, r?.engine).filter(f => filled(r[f.key])).map(f => ({ key: f.key, label: f.label, value: r[f.key] }))
// Engine name with the worker's field values: "Sidecar (team-a)"
export function engineLabel (d: any, r: any): string {
  const name = engineName(d, r?.engine)
  const values = fieldRows(d, r).map(x => x.value)
  return values.length ? t('ui.engine.with_values', { engine: name, values }) : name
}
// Whether an engine can be used on a machine: true, false (with the reason the machine reported), or null when
// that machine has not reported
export function availability (d: any, name: string, host: string): { available: boolean | null, reason: string } {
  const h = engineSpec(d, name)?.hosts?.[host]
  if (!h || typeof h.available !== 'boolean') return { available: null, reason: '' }
  return { available: h.available, reason: tr(h.reason) }
}
// What the engine says about how it isolates a worker (shown as a note under the engine choice)
export const isolationNote = (d: any, name: string): string => tr(engineSpec(d, name)?.isolation)
