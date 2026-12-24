<script setup lang="ts">
// Folder and file rows. Used on the folder view and in a task's output list.
// `open`: paths of the open folders (held by the caller, changed by this component). `last`: the file opened last.
// A folder that cannot be expanded (a dir without `children`) is reported through `pick`, like a file.
// `href`: where files cannot be opened on this page, the URL that turns a row into a link (without one, the row cannot be pressed)
import { computed } from 'vue'
import { type Entry } from '../lib/files'
import { fmt } from '../lib/format'
import { num, t, tr } from '../lib/i18n'
import { fileSize } from '../lib/output'
import VList from './VList.vue'

const props = defineProps<{ top: Entry[], open?: Set<string>, last?: string, href?: (e: Entry) => string }>()
const emit = defineEmits<{ pick: [e: Entry] }>()
const rows = computed(() => {
  const out: { e: Entry, depth: number }[] = []
  const walk = (list: Entry[], depth: number) => { for (const e of list) { out.push({ e, depth }); if (e.children && props.open?.has(e.path)) walk(e.children, depth + 1) } }
  walk(props.top, 0)
  return out
})
const sel = computed(() => rows.value.findIndex(r => r.e.path === props.last))
defineExpose({ sel })
const NOTE: Record<string, string> = { h: 'ui.file_tree.note.hidden', l: 'ui.file_tree.note.link', x: 'ui.file_tree.note.unreadable', m: 'ui.file_tree.note.missing', dirh: 'ui.file_tree.note.dir_hidden', dirx: 'ui.file_tree.note.unreadable' }
const kindNote = (k: string) => (NOTE[k] ? t(NOTE[k]) : '')
const isDir = (e: Entry) => !!e.children || e.kind.startsWith('dir')
const note = (e: Entry) => [tr(e.about), ...isDir(e)
  ? [kindNote(e.kind) || (e.count ? t('ui.file_tree.count', { count: e.count, n: num(e.count) }) : e.children ? t('ui.file_tree.empty_folder') : t('ui.file_tree.folder'))]
  : [kindNote(e.kind), e.kind === 'l' || e.size < 0 ? '' : fileSize(e.size), e.mtime ? fmt(new Date(e.mtime * 1000).toISOString()) : '']].filter(Boolean).join(t('ui.file_tree.note_sep'))
const icon = (e: Entry) => isDir(e) ? (props.open?.has(e.path) ? 'FolderOpen' : 'Folder') : e.kind === 'l' ? 'FileSymlink' : e.kind === 'h' ? 'EyeOff' : e.kind === 'm' ? 'FileQuestion' : /\.(md|markdown|txt|log|csv|tsv|json|ya?ml)$/i.test(e.name) ? 'FileText' : 'File'
// eslint-disable-next-line vue/no-mutating-props -- the set of open folders is shared with the caller
const toggle = (e: Entry) => { if (!props.open?.delete(e.path)) props.open?.add(e.path) }
const url = (e: Entry) => e.children || !props.href ? '' : props.href(e)
const tag = (e: Entry) => e.children || !props.href ? 'button' : url(e) ? 'a' : 'div'
const attrs = (e: Entry) => e.children
  ? { type: 'button', 'aria-expanded': props.open?.has(e.path), onClick: () => toggle(e) }
  : !props.href ? { type: 'button', title: e.tip ? tr(e.tip) : undefined, onClick: () => emit('pick', e) } : url(e) ? { href: url(e), target: '_blank', rel: 'noopener noreferrer', title: t('ui.file_tree.open_title') } : {}
</script>

<template>
<v-list :items="rows" :item-key="r => r.e.path" :estimate="44" :sel="sel"><template #default="{ item: r }">
  <component :is="tag(r.e)" v-bind="attrs(r.e)" class="frow" :class="{ sel: r.e.path === last }" :style="{ paddingLeft: 4 + Math.min(r.depth, 8) * 14 + 'px' }">
    <component :is="r.e.children ? open?.has(r.e.path) ? 'ChevronDown' : 'ChevronRight' : 'span'" :size="14" class="fchev"></component>
    <component :is="icon(r.e)" :size="16" class="fic"></component>
    <span class="fname">{{ r.e.name }}</span><span class="fnote tabular-nums">{{ note(r.e) }}</span>
  </component>
</template></v-list>
</template>
