// Check the UI language packs against the page sources.
// - every `ui.*` key written in the code exists in lang/en/ui.json and lang/ja/ui.json
//   (a computed key such as `ui.state.${k}.label` must match at least one key in each pack)
// - both packs have the same keys, and each key has the same placeholders in both
// - a `.one` key has its base key
// - keys that no code refers to are listed as a warning (`--strict` makes them an error)
// It also checks the form of the sources:
// - src/, mock/ and scripts/ hold no JavaScript files, except mock/runtime-shim.js, which the mock serves to the browser as it is
// - every Vue component has one script block, and it is `<script setup lang="ts">`
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const root = fileURLToPath(new URL('../', import.meta.url))
const langDir = join(root, '../skills/dispatch-tasks/scripts/agent_fleet/lang')
const read = (code: string): Record<string, string> => JSON.parse(readFileSync(join(langDir, code, 'ui.json'), 'utf8'))
const packs: Record<string, Record<string, string>> = { en: read('en'), ja: read('ja') }
const files: string[] = []
const walk = (dir: string): void => { for (const n of readdirSync(dir)) { const p = join(dir, n); if (statSync(p).isDirectory()) walk(p); else if (/\.(ts|vue)$/.test(n)) files.push(p) } }
walk(join(root, 'src'))

const problems: string[] = []
const SHIM = 'mock/runtime-shim.js'
const form = (dir: string): void => { for (const n of readdirSync(dir)) { const p = join(dir, n); const where = p.slice(root.length).replaceAll('\\', '/'); if (statSync(p).isDirectory()) form(p); else if (/\.(js|mjs|cjs|jsx)$/.test(n) && where !== SHIM) problems.push(`${where}: write it in TypeScript (.ts) or as a Vue component`) } }
for (const d of ['src', 'mock', 'scripts']) form(join(root, d))
for (const f of files.filter(f => f.endsWith('.vue'))) {
  const tags = readFileSync(f, 'utf8').match(/^<script\b[^>]*>/gm) || []
  if (tags.length !== 1 || tags[0] !== '<script setup lang="ts">') problems.push(`${f.slice(root.length)}: a component has one script block, <script setup lang="ts"> (found: ${tags.join(' ') || 'none'})`)
}
const literal = new Set<string>()
const patterns = new Map<string, RegExp>()   // source text of a computed key -> RegExp
for (const f of files) {
  const text = readFileSync(f, 'utf8')
  const where = f.slice(root.length)
  // keys inside quotes or template literals; `${...}` marks a computed part
  for (const m of text.matchAll(/(['"`])(ui\.(?:[A-Za-z0-9_.]|\$\{[^}`]*\})+)\1/g)) {
    const key = m[2]
    if (m[1] === '`' && key.includes('${')) {
      const re = new RegExp('^' + key.split(/\$\{[^}]*\}/).map(s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('[A-Za-z0-9_.]+') + '$')
      patterns.set(`${key}  (${where})`, re)
    } else if (key.endsWith('.')) {
      // a prefix that the code completes by concatenation
      patterns.set(`${key}…  (${where})`, new RegExp('^' + key.replace(/\./g, '\\.') + '[A-Za-z0-9_.]+$'))
    } else literal.add(key) || 0
    if (!key.includes('${') && !key.endsWith('.')) for (const code of ['en', 'ja']) if (!(key in packs[code])) problems.push(`${where}: ${key} is not in lang/${code}/ui.json`)
  }
}
for (const [src, re] of patterns) for (const code of ['en', 'ja']) if (!Object.keys(packs[code]).some(k => re.test(k))) problems.push(`computed key ${src} matches nothing in lang/${code}/ui.json`)

// {app} (the tool's name) needs no argument, so a language uses it where its wording does
const holes = (s: string) => [...s.matchAll(/\{([A-Za-z0-9_]+)\}/g)].map(m => m[1]).filter(n => n !== 'app').sort().join(',')
for (const [a, b] of [['en', 'ja'], ['ja', 'en']]) for (const k of Object.keys(packs[a])) if (!(k in packs[b])) problems.push(`${k} is in lang/${a}/ui.json but not in lang/${b}/ui.json`)
for (const k of Object.keys(packs.en)) {
  if (!k.startsWith('ui.')) problems.push(`${k}: UI keys start with "ui."`)
  if (k in packs.ja && holes(packs.en[k]) !== holes(packs.ja[k]) && !k.endsWith('.one')) problems.push(`${k}: placeholders differ (en: ${holes(packs.en[k])} / ja: ${holes(packs.ja[k])})`)
  if (k.endsWith('.one') && !(k.slice(0, -4) in packs.en)) problems.push(`${k}: no base key`)
}
// `.one` texts may leave out {count}; other placeholders must match the base key
for (const k of Object.keys(packs.en).filter(k => k.endsWith('.one'))) {
  for (const code of ['en', 'ja']) {
    const base = new Set(holes(packs[code][k.slice(0, -4)] || '').split(','))
    for (const h of holes(packs[code][k] || '').split(',').filter(Boolean)) if (!base.has(h)) problems.push(`${k} (${code}): placeholder {${h}} is not in the base key`)
  }
}
const used = (k: string) => literal.has(k) || literal.has(k.replace(/\.one$/, '')) || [...patterns.values()].some(re => re.test(k) || re.test(k.replace(/\.one$/, '')))
const unused = Object.keys(packs.en).filter(k => !used(k))
const strict = process.argv.includes('--strict')
if (unused.length) console.log(`${strict ? 'error' : 'warning'}: ${unused.length} keys are not referred to by the code:\n  ` + unused.join('\n  '))
if (strict) problems.push(...unused.map(k => `${k} is unused`))
console.log(`${files.length} source files, ${literal.size} literal keys, ${patterns.size} computed keys, ${Object.keys(packs.en).length} keys in en, ${Object.keys(packs.ja).length} in ja`)
if (problems.length) { console.error(problems.map(p => '- ' + p).join('\n')); console.error(`${problems.length} problems`); process.exit(1) }
console.log('language packs and code agree')
