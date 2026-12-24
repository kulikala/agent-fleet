<script setup lang="ts">
// Chip for the state of a request (unsent, requested, accepted, applied, rejected, failed)
import { computed } from 'vue'
import { opState } from '../lib/words'
import SIc from './SIc.vue'

const props = defineProps<{ s: string }>()
const m = computed(() => opState(props.s))
</script>

<template>
  <span class="chip" :class="m.tone" :title="m.desc"><SIc v-if="m.ic" :n="m.ic" />{{ m.label }}</span>
</template>
