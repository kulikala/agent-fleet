<script setup lang="ts">
// Progress mark of a request: whether the request for that target is sent, accepted or applied (display not yet updated), or was rejected or failed
import { tr } from '../lib/i18n'

defineProps<{ m: { key: string, label: string, title: string } | null }>()
</script>

<template>
  <span v-if="m" class="pend" :class="'pend-' + m.key" :title="tr(m.title)" role="status"><loader-circle v-if="m.key === 'wait' || m.key === 'taken'" class="pend-spin" :size="11" aria-hidden="true" /><circle-check v-else-if="m.key === 'applied'" :size="11" aria-hidden="true" /><triangle-alert v-else-if="m.key === 'fail'" :size="11" aria-hidden="true" /><hourglass v-else :size="11" aria-hidden="true" />{{ tr(m.label) }}</span>
</template>
