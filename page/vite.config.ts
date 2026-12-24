// Build of the progress page (page.html).
// Third-party code (vue, @lucide/vue, marked, dompurify) is not bundled: the page imports it at run time from
// pinned jsDelivr URLs. The versions are the exact ones in package.json's dependencies.
// The +esm build of @lucide/vue imports jsDelivr's vue (/npm/vue@<version>/+esm), so the page uses the same URL
// (a second copy of vue would leave the icons unrendered).
// The UI texts of the fixed languages (lang/en/ui.json and lang/ja/ui.json of the skill) are embedded as the modules
// `virtual:ui-en` and `virtual:ui-ja`, so a rebuilt page shows its own labels whatever older status it reads.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'))
const v = (name: string) => pkg.dependencies[name]
export const CDN: Record<string, string> = {
  vue: `https://cdn.jsdelivr.net/npm/vue@${v('vue')}/+esm`,
  '@lucide/vue': `https://cdn.jsdelivr.net/npm/@lucide/vue@${v('@lucide/vue')}/+esm`,
  marked: `https://cdn.jsdelivr.net/npm/marked@${v('marked')}/+esm`,
  dompurify: `https://cdn.jsdelivr.net/npm/dompurify@${v('dompurify')}/+esm`
}
export const LANG_DIR = fileURLToPath(new URL('../skills/dispatch-tasks/scripts/agent_fleet/lang/', import.meta.url))

const cdn = (): Plugin => ({
  name: 'agent-fleet-cdn',
  enforce: 'pre',
  resolveId (id) { return CDN[id] ? { id: CDN[id], external: true } : null }
})
const UI = /^virtual:ui-(en|ja)$/
const uiPacks = (): Plugin => ({
  name: 'agent-fleet-ui-packs',
  resolveId (id) { return UI.test(id) ? '\0' + id : null },
  load (id) { const m = id.startsWith('\0') && UI.exec(id.slice(1)); return m ? `export default ${readFileSync(LANG_DIR + m[1] + '/ui.json', 'utf8')}` : null }
})

export default defineConfig({
  plugins: [cdn(), uiPacks(), vue(), tailwindcss()],
  build: {
    target: 'es2022',
    outDir: 'dist',
    emptyOutDir: true,
    cssCodeSplit: false,
    modulePreload: false,
    rollupOptions: {
      input: 'src/main.ts',
      output: { entryFileNames: 'app.js', assetFileNames: 'app[extname]', format: 'es' }
    }
  }
})
