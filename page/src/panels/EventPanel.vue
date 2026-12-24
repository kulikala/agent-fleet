<script setup lang="ts">
import { computed } from 'vue'
import FileField from '../components/FileField.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { isBad, kindDesc, kindLabel } from '../lib/words'

const { ago, idName, pEvent, push, taskFiles } = useFleet()
const files = computed(() => (pEvent.value?.task ? taskFiles(pEvent.value.task) : []))
</script>

<template>
<div class="ev-fix">
  <span class="ev-c1"><w-tag v-if="pEvent.runner" as="button" :name="pEvent.runner" @click="push({ kind: 'runner', key: pEvent.runner })"></w-tag><span v-else class="muted">—</span></span>
  <span class="ev-c2 tabular-nums muted">{{ t('ui.event_panel.time', { time: fmt(pEvent.at), ago: ago(pEvent.at) }) }}</span>
  <span class="ev-c1"><span class="ktag" :class="{ bad: isBad(pEvent.what) }">{{ kindLabel(pEvent.what) }}</span></span>
  <span class="ev-c2 ev-desc">{{ kindDesc(pEvent.what) || '—' }}</span>
  <span class="ev-c1 ev-lbl">{{ t('ui.event_panel.task') }}</span>
  <span class="ev-c2 ev-task"><button v-if="pEvent.task" type="button" class="lnk text-left" @click="push({ kind: 'task', key: pEvent.task })">{{ tr(idName(pEvent.task)) }}</button><span v-else class="muted">—</span><file-field v-if="files.length" :files="files"></file-field></span>
</div>
<div class="ev-body ev-main">{{ tr(pEvent.text) || t('ui.event_panel.not_entered') }}</div>
</template>
