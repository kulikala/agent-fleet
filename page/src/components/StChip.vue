<script setup lang="ts">
// Chip for a task's state. `plain` omits the explanatory tooltip.
// `now` replaces the state while a request is in flight; `failed` shows it as a failure
import { computed } from 'vue'
import { t, tr, type MsgObject } from '../lib/i18n'
import { st } from '../lib/words'
import SIc from './SIc.vue'

const props = defineProps<{ s?: string, big?: boolean, plain?: boolean, now?: string | MsgObject, failed?: boolean }>()
const m = computed(() => st(props.s || ''))
// Whether `now` reports a failed request: said by the caller, or recognized from the message key
const bad = computed(() => props.failed || (typeof props.now === 'object' && props.now?.t === 'ui.worker_state.add_failed.label'))
</script>

<template>
  <span v-if="now" class="chip" :class="[bad ? 't-failed' : 't-blocked', { big, plain }]" :title="bad ? t('ui.st_chip.failed_title') : t('ui.st_chip.sent_title')"><SIc :n="bad ? 'OctagonX' : 'LoaderCircle'" />{{ tr(now) }}</span>
  <span v-else class="chip" :class="['t-' + (m.key || 'pending'), { big, plain }]" :title="plain ? undefined : m.desc"><SIc v-if="m.ic" :n="m.ic" />{{ m.label }}</span>
</template>
