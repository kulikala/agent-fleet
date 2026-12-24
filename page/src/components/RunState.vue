<script setup lang="ts">
// Chip for the state of the whole Fleet
import { t } from '../lib/i18n'
import SIc from './SIc.vue'

defineProps<{ m: { label: string, ic: string, tone: string } }>()
</script>

<template>
  <span class="chip text-[12px]" :class="m.tone"><SIc v-if="m.ic" :n="m.ic" /><span class="fpre">{{ t('ui.run_state.prefix') }}</span>{{ m.label }}</span>
</template>
