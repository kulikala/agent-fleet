// Language packs and message rendering.
// - UI text lives in language packs under the keys `ui.*`; text written by the tool into shared records uses `msg.*`.
// - The `ui.*` packs of the fixed languages (en, ja) are embedded at build time and win over the same language's
//   `ui.*` texts in a status, so a rebuilt page shows its own labels even beside a status written by an older tool.
//   Packs that arrive with the status (`status.i18n.packs`) add the other languages and the `msg.*` texts.
// - `status.i18n.overrides` holds the en/ja `ui.*` texts that a plugin or user pack of that machine replaces.
// - Resolution order for a key: override for the viewer's language -> embedded pack of that language (ui.* only) ->
//   the viewer's language from the status -> `en` from the status -> embedded `en` -> the key itself.
// - `<key>.one` is used when the argument `count` equals 1.
// - `{app}` in any text is the text of `ui.app.name`, without an argument.
// `t()` reads reactive state, so call it while rendering or inside a computed value; never keep its result in
// module-level constants or long-lived state. Long-lived state keeps message objects (`msg()`) and renders them with `tr()`.
import { computed, ref, shallowRef, watchEffect } from 'vue'
import EN from 'virtual:ui-en'
import JA from 'virtual:ui-ja'

const BUILTIN: Record<string, { name: string, messages: Record<string, string> }> = { en: { name: 'English', messages: EN }, ja: { name: '\u65e5\u672c\u8a9e', messages: JA } }

export interface MsgObject { t: string, a?: Record<string, any> }
export type Msg = string | MsgObject | null | undefined
interface Pack { name: string, messages: Record<string, string> }

const SAVED = 'agent-fleet:lang'
const packs = shallowRef<Record<string, Pack>>({})
const overrides = shallowRef<Record<string, Record<string, string>>>({})
const preferred = ref('')            // `i18n.default` of the status
const chosen = ref(readSaved())      // the viewer's saved choice ('' = none)

function readSaved (): string { try { return localStorage.getItem(SAVED) || '' } catch { return '' } }

// Languages the viewer can pick: every pack in the status, plus the embedded English
export const languages = computed(() => {
  const out = Object.entries(packs.value).map(([code, p]) => ({ value: code, label: p.name || code }))
  for (const code of ['ja', 'en']) if (!packs.value[code]) out.unshift({ value: code, label: BUILTIN[code].name })
  return out
})
const known = (code: string) => !!BUILTIN[code] || !!packs.value[code]
function fromBrowser (): string {
  const list = typeof navigator === 'undefined' ? [] : navigator.languages?.length ? navigator.languages : [navigator.language]
  const codes = [...new Set([...Object.keys(BUILTIN), ...Object.keys(packs.value)])]
  for (const want of list) {
    const w = String(want || '').toLowerCase()
    const hit = codes.find(c => c.toLowerCase() === w) || codes.find(c => c.toLowerCase() === w.split('-')[0])
    if (hit) return hit
  }
  return ''
}
// The language the run asks for: status default -> browser language -> en
export const runLang = computed(() => (known(preferred.value) && preferred.value ? preferred.value : fromBrowser() || 'en'))
// The viewer's own choice, when the status has that language ('' = none: the page follows the run)
export const savedLang = computed(() => (known(chosen.value) ? chosen.value : ''))
// The language in use: saved choice -> status default -> browser language -> en
export const lang = computed(() => savedLang.value || runLang.value)
// Keep the viewer's choice in the browser; '' forgets it
export function setLang (code: string) {
  chosen.value = code
  try { if (code) localStorage.setItem(SAVED, code); else localStorage.removeItem(SAVED) } catch {}
}
// Take the packs of a status. Packs of several runs on one page are merged; a later status wins per language.
// The default language is not taken here: it belongs to the run on screen (setRunDefault)
export function useI18n (i18n: any) {
  if (!i18n || typeof i18n !== 'object') return
  const next = { ...packs.value }
  let changed = false
  for (const [code, p] of Object.entries<any>(i18n.packs || {})) {
    if (!p || typeof p.messages !== 'object') continue
    if (next[code] !== p) { next[code] = { name: String(p.name || code), messages: p.messages }; changed = true }
  }
  if (changed) packs.value = next
  // A status that carries a language also says which of its labels are replaced; none means the replacement is gone
  const over = { ...overrides.value }
  for (const code of Object.keys(i18n.packs || {})) {
    const o = i18n.overrides?.[code]
    if (o && typeof o === 'object') over[code] = o
    else delete over[code]
  }
  if (JSON.stringify(over) !== JSON.stringify(overrides.value)) overrides.value = over
}
// The language of the run on screen (`i18n.default` of its status). Each run of a page has its own
export function setRunDefault (code: unknown) { preferred.value = typeof code === 'string' ? code : '' }

// The locale for Intl. A language code that Intl does not accept falls back to English formats
export const locale = computed(() => {
  try { return Intl.NumberFormat.supportedLocalesOf([lang.value])[0] || 'en' } catch { return 'en' }
})
if (typeof document !== 'undefined') watchEffect(() => { document.documentElement.lang = locale.value; document.documentElement.dataset.lang = lang.value })

function find (key: string, one: boolean): string | undefined {
  const own = key.startsWith('ui.') ? BUILTIN[lang.value]?.messages : undefined
  const mine = packs.value[lang.value]?.messages
  const en = packs.value.en?.messages
  for (const m of [overrides.value[lang.value], own, mine, en, EN as Record<string, string>]) {
    if (!m) continue
    if (one && typeof m[key + '.one'] === 'string') return m[key + '.one']
    if (typeof m[key] === 'string') return m[key]
  }
  return undefined
}
export const has = (key: string): boolean => find(key, false) !== undefined
const isMsg = (v: any): v is MsgObject => !!v && typeof v === 'object' && typeof v.t === 'string'
function show (v: any): string {
  if (v == null) return ''
  if (isMsg(v)) return t(v.t, v.a)
  if (Array.isArray(v)) return v.map(show).join(t('ui.common.list_sep'))
  return String(v)
}
// The parts of a message: text and placeholders, in order. `I18nT` uses this to put elements into a sentence
export function pieces (key: string, args?: Record<string, any>): { text?: string, name?: string }[] {
  const s = find(key, args?.count === 1) ?? key
  const out: { text?: string, name?: string }[] = []
  let at = 0
  for (const m of s.matchAll(/\{([A-Za-z0-9_]+)\}/g)) {
    if (m.index! > at) out.push({ text: s.slice(at, m.index) })
    // {app}: what texts call the tool. A pack that replaces `ui.app.name` renames it everywhere
    if (m[1] === 'app' && !(args && 'app' in args)) out.push({ text: find('ui.app.name', false) ?? 'agent-fleet' })
    else out.push({ name: m[1] })
    at = m.index! + m[0].length
  }
  if (at < s.length) out.push({ text: s.slice(at) })
  return out
}
export function t (key: string, args?: Record<string, any>): string {
  return pieces(key, args).map(p => p.text ?? (args && p.name! in args ? show(args[p.name!]) : `{${p.name}}`)).join('')
}
// A message object for state that outlives a render (toasts, stored errors). Render it with `tr()`
export const msg = (key: string, args?: Record<string, any>): MsgObject => (args ? { t: key, a: args } : { t: key })
// Text from shared records: a message object is translated, a plain string (written by a person or an engine) is shown as is
export const tr = (m: any): string => (isMsg(m) ? t(m.t, m.a) : m == null ? '' : typeof m === 'string' ? m : String(m))
// A label that may be a message object, a plain string, or a map from language code to text
export function label (l: any): string {
  if (l && typeof l === 'object' && !isMsg(l)) {
    const v = l[lang.value] ?? l[preferred.value] ?? l.en ?? Object.values(l)[0]
    return v == null ? '' : String(v)
  }
  return tr(l)
}

// Number and date formats in the viewer's language. Formatters are cached, since building one per value is slow
const cache = new Map<string, any>()
function cached<T> (kind: string, opts: object, make: () => T): T {
  const k = `${kind}|${locale.value}|${JSON.stringify(opts)}`
  let f = cache.get(k)
  if (!f) cache.set(k, f = make())
  return f
}
export const numberFormat = (opts: Intl.NumberFormatOptions = {}) => cached('n', opts, () => new Intl.NumberFormat(locale.value, opts))
export const dateFormat = (opts: Intl.DateTimeFormatOptions = {}) => cached('d', opts, () => new Intl.DateTimeFormat(locale.value, opts))
export const num = (v: any, opts?: Intl.NumberFormatOptions): string => (v == null || v === '' || isNaN(Number(v)) ? '' : numberFormat(opts).format(Number(v)))
