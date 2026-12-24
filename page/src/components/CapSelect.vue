<script setup lang="ts">
// Selector for one of a worker's caps (the 5-hour or the 7-day window). Choosing a value turns it back into usage_cap and sends the request to change settings.
// The value shown includes changes still waiting to be applied. Not editable for retired workers or closed runs
import { computed } from 'vue'
import { useFleet } from '../fleet'
import { capOpts, capTitle, capVal } from '../lib/caps'
import { tr } from '../lib/i18n'
import DdSelect from './DdSelect.vue'

const props = defineProps<{ r: any, w: 'five_hour' | 'seven_day' }>()
const { lockReason, locked, runnerView, setCapW } = useFleet()
const v = computed(() => runnerView(props.r))
</script>

<template>
  <DdSelect :model-value="capVal(v, props.w)" :options="capOpts(v, props.w)" :disabled="!!v.released || locked" :title="locked ? tr(lockReason) : capTitle(v, props.w)" @update:model-value="v => setCapW(props.r, props.w, v)" />
</template>
