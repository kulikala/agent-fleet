<script setup lang="ts">
// The content of a file. Text is shown as is; Markdown can be switched between the rendered view and the source. For other kinds only the existence and location are shown
import { computed, ref, watch } from 'vue'
import CopyPath from '../components/CopyPath.vue'
import EmptyBox from '../components/EmptyBox.vue'
import { useFleet } from '../fleet'
import { type FileOpener, isMarkdown, useFile, useTree, type Root } from '../lib/files'
import { fmt } from '../lib/format'
import { label, t, tr } from '../lib/i18n'
import { renderFile } from '../lib/markdown'
import { fileSize, linkLabel, linkUrl, placePath } from '../lib/output'

const { d, now, runName, top } = useFleet()
const { root, path } = top.value.key as { root: Root, path: string }
const found = useTree(() => runName.value, () => d.value, () => root)
const { opened, opener, ask } = useFile(runName.value, root, path, () => found.value.tree, () => now.value, () => d.value?.job?.openers)

const LARGE = 150_000   // Markdown longer than this takes a while to render, so it opens in the source view
// An opener says how its text reads; a file sent as it is says so by its name
const markdown = computed(() => { const c = opened.value.content; return c?.via ? c.format === 'markdown' : isMarkdown(path) })
const raw = ref(!isMarkdown(path))
let chosen = false
watch(() => opened.value.content, c => { if (c && !chosen) raw.value = !markdown.value || c.text.length > LARGE }, { immediate: true })
// The name of the opener that made the text shown
const via = computed(() => {
  const id = opened.value.content?.via
  if (!id) return ''
  const found = (d.value?.job?.openers as FileOpener[] | undefined)?.find(o => o.id === id)
  return t('ui.file_panel.via', { name: (found && label(found.label)) || id })
})
const choose = (v: boolean) => { chosen = true; raw.value = v }
const html = computed(() => opened.value.content && !raw.value ? renderFile(opened.value.content.text) : '')
// Split so that rendering a long text does not stall, and let the browser skip rendering the parts out of view (.txtpart)
const parts = computed(() => {
  if (!opened.value.content || !raw.value) return []
  const out: { text: string, lines: number }[] = []
  let list: string[] = []
  let size = 0
  const flush = () => { if (list.length) out.push({ text: list.join('\n'), lines: list.length }); list = []; size = 0 }
  for (const line of opened.value.content.text.split(/\r\n|\r|\n/)) { list.push(line); size += line.length; if (list.length >= 100 || size > 8000) flush() }
  flush()
  return out
})
// Holds message keys; the text is read when the box is computed
const BOX: Record<string, { icon: string, title: string, text?: string, btn?: string }> = {
  binary: { icon: 'File', title: 'ui.file_panel.binary.title', text: 'ui.file_panel.binary.text' },
  withheld: { icon: 'EyeOff', title: 'ui.file_panel.withheld.title', text: 'ui.file_panel.withheld.text' },
  link: { icon: 'FileSymlink', title: 'ui.file_panel.link.title', text: 'ui.file_panel.link.text' },
  large: { icon: 'File', title: 'ui.file_panel.large.title', text: 'ui.file_panel.large.text' },
  gone: { icon: 'FileQuestion', title: 'ui.file_panel.gone.title', text: 'ui.file_panel.gone.text' },
  denied: { icon: 'EyeOff', title: 'ui.file_panel.denied.title', text: 'ui.file_panel.denied.text' },
  off: { icon: 'EyeOff', title: 'ui.file_panel.off.title', text: 'ui.file_panel.off.text' },
  error: { icon: 'TriangleAlert', title: 'ui.file_panel.error.title', btn: 'ui.file_panel.reload' },
  nodb: { icon: 'EyeOff', title: 'ui.file_panel.nodb.title', text: 'ui.file_panel.nodb.text' },
  guest: { icon: 'EyeOff', title: 'ui.file_panel.guest.title', text: 'ui.file_panel.guest.text' },
  wait: { icon: 'LoaderCircle', title: 'ui.file_panel.wait.title' },
  asking: { icon: 'LoaderCircle', title: 'ui.file_panel.asking.title', text: 'ui.file_panel.asking.text' },
  sending: { icon: 'LoaderCircle', title: 'ui.file_panel.sending.title', text: 'ui.file_panel.sending.text' },
  late: { icon: 'Hourglass', title: 'ui.file_panel.late.title', text: 'ui.file_panel.late.text' },
  unsent: { icon: 'TriangleAlert', title: 'ui.file_panel.unsent.title', text: 'ui.file_panel.unsent.text', btn: 'ui.file_panel.reload' },
  reading: { icon: 'LoaderCircle', title: 'ui.file_panel.reading.title' },
  broken: { icon: 'TriangleAlert', title: 'ui.file_panel.broken.title', btn: 'ui.file_panel.reload' }
}
const box = computed(() => {
  const o = opened.value
  const b = BOX[o.state]
  if (!b) return null
  const text = o.state === 'error' || (o.state === 'large' && o.message && opener.value) ? tr(o.message)
    : o.state === 'large' ? t('ui.file_panel.large.text', { size: fileSize(found.value.tree?.max || 1048576) })
      : b.text ? t(b.text) : ''
  return { icon: b.icon, title: t(b.title), text, btn: b.btn ? t(b.btn) : undefined }
})
const busy = computed(() => ['wait', 'asking', 'sending', 'reading'].includes(opened.value.state))
const about = computed(() => { const o = opened.value; return [o.mtime ? fileSize(o.size) : '', o.mtime ? t('ui.file_panel.updated', { time: fmt(new Date(o.mtime * 1000).toISOString()) }) : '', o.content?.encoding || ''].filter(Boolean).join(t('ui.file_panel.about_sep')) })
</script>

<template>
<copy-path :path="placePath(d, root, path, true)" :url="linkUrl(d, root, path, true)" :url-label="linkLabel(d, root)" :label="t('ui.file_panel.copy_path')"></copy-path>
<div v-if="about || opened.content" class="fbar">
  <span class="muted tabular-nums">{{ about }}</span>
  <span v-if="markdown && opened.content" class="seg" role="tablist" :aria-label="t('ui.file_panel.view')"><button type="button" role="tab" :aria-selected="!raw" @click="choose(false)">{{ t('ui.file_panel.preview') }}</button><button type="button" role="tab" :aria-selected="raw" @click="choose(true)">{{ t('ui.file_panel.source') }}</button></span>
</div>
<p v-if="via" class="fvia muted text-[13px]">{{ via }}</p>
<p v-if="opened.refreshing" class="fnew" role="status"><loader-circle :size="14" class="pend-spin"></loader-circle>{{ t('ui.file_panel.refreshing') }}</p>
<empty-box v-if="box" class="mt-4" :class="{ busy }" role="status" sm :icon="box.icon" :title="box.title" :text="box.text" :btn="box.btn" @act="ask()"></empty-box>
<p v-else-if="!opened.content!.text" class="mt-4 muted">{{ t('ui.file_panel.empty') }}</p>
<div v-else-if="raw" class="ftext"><div v-for="(p, i) in parts" :key="i" class="txtpart" :style="{ containIntrinsicHeight: 'auto ' + p.lines * 20 + 'px' }">{{ p.text }}</div></div>
<!-- eslint-disable-next-line vue/no-v-html -- HTML sanitized by renderFile -->
<div v-else class="md doc" v-html="html"></div>
</template>
