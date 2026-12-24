<script setup lang="ts">
// When usage was read, or why it could not be, and the button that reloads old values. Shown on worker cards and in worker details
import { computed } from 'vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'

const props = defineProps<{ r: any, wrap?: boolean }>()
const { usageOf, reloadOf, reloadUsage } = useFleet()
const info = computed(() => usageOf(props.r))
const reload = computed(() => reloadOf(props.r))
const late = computed(() => reload.value?.key === 'late')
const text = computed(() => late.value ? t('ui.usage_note.no_response') : info.value.text)
</script>

<template>
  <span class="unote" :class="'u-' + info.key">
    <loader-circle v-if="info.key === 'reading'" class="pend-spin shrink-0" :size="12" aria-hidden="true"></loader-circle>
    <triangle-alert v-else-if="info.key === 'failed' || info.key === 'old'" class="shrink-0" :size="12" aria-hidden="true"></triangle-alert>
    <span :class="wrap ? 'min-w-0' : 'cut'" :title="late ? tr(reload.title) : info.title || info.text">{{ text }}</span>
    <button v-if="reload" type="button" class="ureload" :aria-disabled="reload.key === 'wait'" :aria-label="reload.key === 'wait' ? t('ui.usage_note.loading') : t('ui.usage_note.reload')" :title="tr(reload.title)" @click.stop="reload.key === 'wait' ? null : reloadUsage()" @keydown.enter.stop><refresh-cw :size="14" :class="{ 'pend-spin': reload.key === 'wait' }" aria-hidden="true"></refresh-cw></button>
  </span>
</template>
