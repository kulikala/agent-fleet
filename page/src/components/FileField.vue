<script setup lang="ts">
// Files named by job-definition values, as the same rows as the folder view. A file below the input or output folder
// opens in the panel; for any other, the row shows where it is, with the button that copies the path.
// `last`: the path of the row opened last
import { computed } from 'vue'
import { useFleet } from '../fleet'
import { useTree, varEntry, type Entry, type FieldFile, type Root } from '../lib/files'
import { t } from '../lib/i18n'
import { linkLabel, linksFiles, linkUrl } from '../lib/output'
import CopyPath from './CopyPath.vue'
import FileTree from './FileTree.vue'

const props = defineProps<{ files: FieldFile[], last?: string }>()
const emit = defineEmits<{ open: [path: string] }>()
const { canOpen, d, openFile, openFolder, runName } = useFleet()

const opens = (f: FieldFile) => canOpen.value && !!f.root
const listing = (root: Root) => useTree(() => runName.value, () => props.files.some(f => opens(f) && f.root === root) ? d.value : null, () => root)
const trees = { in: listing('in'), out: listing('out') }
const once = <T extends { path: string }>(list: T[]) => [...new Map(list.map(x => [x.path, x])).values()]
const inside = computed(() => once(props.files.filter(opens).map(f => varEntry({ root: f.root!, path: f.path }, f.value, trees[f.root!].value.tree))))
const outside = computed(() => once(props.files.filter(f => !opens(f)).map(f => {
  const place = f.place.replace(/\/+$/, '')
  const cut = place.lastIndexOf('/')
  const file = !f.place.endsWith('/')
  const e: Entry = { path: f.place, name: place.slice(cut + 1), kind: file ? '' : 'dir', size: -1, mtime: 0, count: 0, about: place.slice(0, cut) || '/' }
  return { path: f.place, e, url: f.root && (!file || linksFiles(d.value, f.root)) ? linkUrl(d.value, f.root, f.path, file) : '', label: f.root ? linkLabel(d.value, f.root) : '' }
})))
function pick (e: Entry) {
  emit('open', e.path)
  const cut = e.path.indexOf(':')
  const root = e.path.slice(0, cut) as Root
  if (e.kind.startsWith('dir')) openFolder(root, e.path.slice(cut + 1)); else openFile(root, e.path.slice(cut + 1))
}
</script>

<template>
<div class="vfiles">
  <file-tree v-if="inside.length" :top="inside" :last="last" @pick="pick"></file-tree>
  <div v-for="x in outside" :key="x.path" class="fplace"><file-tree :top="[x.e]" :href="() => ''"></file-tree><copy-path small :path="x.path" :url="x.url" :url-label="x.label" :label="t('ui.file_panel.copy_path')"></copy-path></div>
</div>
</template>
