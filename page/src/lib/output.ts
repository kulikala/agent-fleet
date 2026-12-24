// Places of the input and the output, and the links that open them.
// - A place is written the same way on every machine: `~/...` or `<root>:...` (status.places). The page shows and
//   copies this written form; a `<root>:` form is resolved on a machine with `agent-fleet where "<place>"`.
// - Links come only from the link provider's LinkSpec in the status (status.links): the folder URL and the
//   templates for child folders and files. Without a LinkSpec the page offers only "copy path".
import { label, t } from './i18n'

export type Side = 'in' | 'out'
const NAME = { in: 'input', out: 'output' } as const
const written = (d: any, side: Side): string => String(d?.places?.[NAME[side]] || '').replace(/\/+$/, '')

// The written place of the input or output folder, or of a folder or file below it. Folders end with "/"
export function placePath (d: any, side: Side, path = '', file = false): string {
  const dir = written(d, side)
  if (!dir) return ''
  const rest = path.split('/').filter(Boolean).join('/')
  return dir + '/' + rest + (rest && !file ? '/' : '')
}
export const outputPath = (d: any, taskId = ''): string => placePath(d, 'out', taskId)
// A hint for places that are not below the home folder: how to get the path on this machine
export const placeHint = (path: string): string => (path && !path.startsWith('~/') ? t('ui.copy_path.where_hint', { command: `agent-fleet where "${path.replace(/\/+$/, '')}"` }) : '')

const spec = (d: any, side: Side) => { const s = d?.links?.[NAME[side]]; return s && typeof s === 'object' ? s : null }
const https = (url: any): string => (typeof url === 'string' && /^https:\/\/[^\s]+$/.test(url) ? url : '')
const encode = (segments: string[]) => segments.map(encodeURIComponent).join('/')
// The URL that opens the folder itself (no path), a folder below it, or a file below it.
// Empty when the provider gives no template for that kind, or when the result is not https
export function linkUrl (d: any, side: Side, path = '', file = false): string {
  const s = spec(d, side)
  const base = https(s?.folder)
  if (!base) return ''
  const segments = path.split('/').filter(Boolean)
  if (!segments.length) return base
  const template = file ? s.file : s.child
  if (typeof template !== 'string' || !template) return ''
  const values: Record<string, string> = { base, path: encode(segments), name: encodeURIComponent(segments[segments.length - 1]), parent: encode(segments.slice(0, -1)), '/parent': segments.length > 1 ? '/' + encode(segments.slice(0, -1)) : '' }
  return https(template.replace(/\{(base|path|name|parent|\/parent)\}/g, (m, k) => values[k]))
}
// Whether the provider can link to files (the file tree then shows files as links)
export const linksFiles = (d: any, side: Side): boolean => !!https(spec(d, side)?.folder) && typeof spec(d, side)?.file === 'string'
// The provider's label for its links ("Open in <service>")
export const linkLabel = (d: any, side: Side): string => label(spec(d, side)?.label) || t('ui.copy_path.open')

export function fileSize (n: number): string {
  if (!(n >= 1024)) return `${n || 0} B`
  const mb = n / 1048576
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.round(n / 1024)} KB`
}
