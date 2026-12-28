<script setup lang="ts">
// Chip for a worker's state (working, starting, stopped, not started, retired)
import { computed } from 'vue'
import { t, tr } from '../lib/i18n'
import { RUN_STATES } from '../lib/words'
import { useFleet } from '../fleet'
import SIc from './SIc.vue'

const props = defineProps<{ r: any }>()
const { runPhase } = useFleet()
const m = computed(() => {
  const s = RUN_STATES.find(s => s.key === runPhase(props.r)) || { key: '', label: runPhase(props.r) || t('ui.common.undecided'), ic: '', tone: 't-pending', desc: '' }
  // A worker stopped by its own stop request stays stopped when the Fleet starts, so the chip tells it apart
  if (s.key === 'stopped' && props.r.stopped_by === 'version') return { ...s, label: t('ui.worker_state.stopped_version.label'), desc: t('ui.worker_state.stopped_version.desc') }
  return s.key === 'stopped' && props.r.stopped_by === 'worker' ? { ...s, label: t('ui.worker_state.stopped_own.label'), desc: t('ui.worker_state.stopped_own.desc') } : s
})
</script>

<template>
  <span class="chip" :class="m.tone" :title="r.hold && m.key === 'waiting' ? tr(r.hold) : m.desc"><SIc v-if="m.ic" :n="m.ic" />{{ m.label }}</span>
</template>
