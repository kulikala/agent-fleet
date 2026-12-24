<script setup lang="ts">
import { computed, ref } from 'vue'
import CopyPath from '../components/CopyPath.vue'
import { useFleet } from '../fleet'
import { ROOT_NAMES } from '../lib/files'
import { t, tr } from '../lib/i18n'

const { canOpen, d, jobRows, openFolder, stack } = useFleet()
// The source text is drawn only after it is opened. To keep a long source from stalling the page, it is split every 200 lines
// and the browser skips rendering the parts that are out of view (.srcpart)
const shown = ref(false)
const source = computed(() => { const l = (d.value?.job?.source || '').split('\n'); return Array.from({ length: Math.ceil(l.length / 200) }, (_, i) => l.slice(i * 200, i * 200 + 200)) })
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf"><span class="cmeta" :title="t('ui.job_tab.definition_title')">{{ t('ui.job_tab.definition') }}</span><span class="cmeta">{{ t('ui.job_tab.items', { count: jobRows.length }) }}</span></div>
  <div class="pbody"><div class="mx-auto max-w-[1040px] p-4 md:p-6">
  <dl class="m-0 hr">
    <div v-for="row in jobRows" :key="row.label" class="grid gap-x-6 py-2.5 main560:grid-cols-[9em_minmax(0,1fr)]">
      <dt class="font-medium">{{ tr(row.label) }}</dt>
      <dd class="m-0"><div v-for="(l, i) in row.lines" :key="i">{{ tr(l) }}</div><div v-for="p in row.places" :key="p.root" class="mt-3 first:mt-0"><div class="csub">{{ t('ui.job_tab.place', { name: ROOT_NAMES[p.root] }) }}</div><copy-path :path="p.path" :url="p.url" :url-label="p.urlLabel" :label="t('ui.job_tab.copy_path', { name: ROOT_NAMES[p.root] })"><button v-if="canOpen" type="button" class="ctl" :title="t('ui.job_tab.open_folder_title', { name: ROOT_NAMES[p.root] })" @click="stack = []; openFolder(p.root)"><folder-open :size="16"></folder-open>{{ t('ui.job_tab.open_folder') }}</button></copy-path></div></dd>
    </div>
  </dl>
  <details v-if="d.job.source" class="mt-4" @toggle="shown = ($event.target as HTMLDetailsElement).open">
    <summary class="cursor-pointer font-medium">{{ t('ui.job_tab.source') }}</summary>
    <pre v-if="shown" class="mt-2 overflow-x-auto rounded-sm bg-panel p-3 text-[13px] leading-[1.5]"><div v-for="(l, i) in source" :key="i" class="srcpart" :style="{ containIntrinsicHeight: 'auto ' + l.length * 19.5 + 'px' }">{{ l.join('\n') }}</div></pre>
  </details>
</div></div></div>
</template>
