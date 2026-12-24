// Put the output of `vite build` (dist/app.js, dist/app.css) into page.template.html to make one page.html.
// The style and the script stay elements inside the document, so the page still works when the host does not
// recognise <html>/<head> and unfolds them into <body> (<style> and <script type="module"> work inside body).
// Output: the first argument, or the skill's agent_fleet/page.html
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const here = new URL('../', import.meta.url)
const out = process.argv[2] || fileURLToPath(new URL('../skills/dispatch-tasks/scripts/agent_fleet/page.html', here))
const css = readFileSync(new URL('dist/app.css', here), 'utf8').trim()
// Text inside the script must not look like the end of the element or the start of an HTML comment.
// The replacements keep the meaning of the JavaScript
const js = readFileSync(new URL('dist/app.js', here), 'utf8').trim().replace(/\uFFFD/g, '\\uFFFD').replace(/<!--/g, '<\\x21--').replace(/<\/(script|style)/gi, '<\\/$1')
for (const [name, text] of [['CSS', css], ['JS', js]]) {
  if (/<\/(script|style)|<!--/i.test(text)) throw new Error(`${name} contains text that ends an HTML element`)
}
// Third-party code is imported from the CDN, never bundled: every import in the output must be a pinned https URL
const imports = [...js.matchAll(/\bfrom\s*["']([^"']+)["']|\bimport\s*["']([^"']+)["']/g)].map(m => m[1] || m[2])
for (const url of imports) {
  if (!/^https:\/\/cdn\.jsdelivr\.net\/npm\/(@[\w.-]+\/)?[\w.-]+@\d+\.\d+\.\d+\//.test(url)) throw new Error(`unexpected import in the page: ${url}`)
}
const tpl = readFileSync(new URL('page.template.html', here), 'utf8')
for (const mark of ['<!-- app-css -->', '<!-- app-js -->', 'id="status-data"', 'id="page-config"']) {
  if (tpl.split(mark).length !== 2) throw new Error(`page.template.html must contain ${mark} exactly once`)
}
const page = tpl
  .replace('<!-- app-css -->', () => `<style>${css}</style>`)
  .replace('<!-- app-js -->', () => `<script type="module">${js}</script>`)
writeFileSync(out, page)
console.log(`${out}: ${Buffer.byteLength(page)} B (CSS ${Buffer.byteLength(css)} B, JS ${Buffer.byteLength(js)} B, imports: ${[...new Set(imports)].length})`)
