<script setup lang="ts">
// The tree of the input or output folder. Opened folders are remembered per run and location while the page stays open
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import CopyPath from '../components/CopyPath.vue'
import EmptyBox from '../components/EmptyBox.vue'
import FileTree from '../components/FileTree.vue'
import { useFleet } from '../fleet'
import { useTree, type Entry, type Root } from '../lib/files'
import { num, t } from '../lib/i18n'
import { linkLabel, linkUrl, placePath } from '../lib/output'
import { opened } from '../lib/seen'
import { conn } from '../lib/send'

const { d, openFile, runName, stack, top } = useFleet()
const root = top.value.key.root as Root
const found = useTree(() => runName.value, () => d.value, () => root)
const tree = computed(() => found.value.tree)
const open = ref(opened(runName.value + ' ' + root))
const show = (dir: string) => { for (let p = dir; p; p = p.slice(0, Math.max(0, p.lastIndexOf('/')))) open.value.add(p) }
const last = top.value.key.at || top.value.key.dir || ''   // the file opened last, or the folder asked for
show(top.value.key.dir || '')

const list = ref<InstanceType<typeof FileTree> | null>(null)
function pick (e: Entry) {
  // Keep the same folders open after going back or reloading
  stack.value = [...stack.value.slice(0, -1), { kind: 'files', key: { root, dir: e.path.slice(0, Math.max(0, e.path.lastIndexOf('/'))), at: e.path } }]
  openFile(root, e.path)
}
const empty = computed(() => {
  const s = found.value.state
  if (s === 'none') {
    return conn.mode === 'none' || conn.mode === 'wait' && !d.value?.trees
      ? { icon: 'FolderX', title: t('ui.files_panel.no_view.title'), text: t('ui.files_panel.no_view.text') }
      : { icon: 'Hourglass', title: root === 'out' ? t('ui.files_panel.searching.title.out') : t('ui.files_panel.searching.title.in'), text: t('ui.files_panel.searching.text') }
  }
  if (s === 'loading') return { icon: 'LoaderCircle', title: t('ui.files_panel.loading'), text: '' }
  if (s === 'error') return { icon: 'TriangleAlert', title: t('ui.files_panel.load_error.title'), text: t('ui.files_panel.load_error.text') }
  if (tree.value!.state === 'missing') return { icon: 'FolderX', title: t('ui.files_panel.missing.title'), text: root === 'out' ? t('ui.files_panel.missing.text.out') : t('ui.files_panel.missing.text.in') }
  if (tree.value!.state === 'error') return { icon: 'TriangleAlert', title: t('ui.files_panel.read_error.title'), text: t('ui.files_panel.read_error.text') }
  return tree.value!.top.length ? null : { icon: 'FolderOpen', title: t('ui.files_panel.no_files.title'), text: root === 'out' ? t('ui.files_panel.no_files.text.out') : t('ui.files_panel.no_files.text.in') }
})
onMounted(() => {
  if (!last) return
  const stop = watch(() => list.value?.sel ?? -1, async i => { if (i < 0) return; await nextTick(); document.querySelector('.frow.sel')?.scrollIntoView({ block: 'center' }); stop?.() }, { immediate: true, flush: 'post' })
})
</script>

<template>
<copy-path :path="placePath(d, root)" :url="linkUrl(d, root)" :url-label="linkLabel(d, root)" :label="root === 'out' ? t('ui.files_panel.copy_path.out') : t('ui.files_panel.copy_path.in')"></copy-path>
<empty-box v-if="empty" class="mt-4" sm :icon="empty.icon" :title="empty.title" :text="empty.text"></empty-box>
<template v-else>
  <p class="m-0 mt-3 mb-1 muted">{{ t('ui.files_panel.count', { count: tree!.files, n: num(tree!.files) }) }}</p>
  <p v-if="tree!.more" class="banner">{{ t('ui.files_panel.partial') }}</p>
  <file-tree ref="list" :top="tree!.top" :open="open" :last="last" @pick="pick"></file-tree>
</template>
</template>
