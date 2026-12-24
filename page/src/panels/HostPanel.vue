<script setup lang="ts">
import RunChip from '../components/RunChip.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'

const { runnerRunning, ago, engIcon, engineLabel, idName, pHost, push } = useFleet()
</script>

<template>
<div class="flex flex-wrap items-center gap-2"><span class="muted">{{ t('ui.host_panel.alive', { alive: pHost.alive, active: pHost.active }) }}</span></div>
<h3 class="sec aux">{{ t('ui.host_panel.workers') }}</h3>
<div class="hr">
  <div v-for="r in pHost.runners" :key="r.name" class="py-2" :class="{ 'opacity-60': r.released }">
    <div class="flex flex-wrap items-center gap-2"><w-tag as="button" :name="r.name" @click="push({ kind: 'runner', key: r.name })"></w-tag><run-chip :r="r"></run-chip></div>
    <div class="muted flex flex-wrap items-center gap-x-1"><span class="eng"><component :is="engIcon(r)" :size="14" class="shrink-0"></component><span class="cut" :title="tr(engineLabel(r))">{{ tr(engineLabel(r)) }}</span></span><template v-if="r.last_seen">{{ t('ui.host_panel.last_seen', { time: fmt(r.last_seen), ago: ago(r.last_seen) }) }}</template></div>
    <div v-if="runnerRunning(r.name).length">{{ t('ui.host_panel.running', { tasks: runnerRunning(r.name).map(idName) }) }}</div>
    <div v-if="r.hold && !r.released">{{ t('ui.host_panel.hold', { reason: tr(r.hold) }) }}</div>
  </div>
</div>
</template>
