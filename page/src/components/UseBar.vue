<script setup lang="ts">
// Usage bar of a usage window: the length is the usage, the red vertical line the cap
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'

// A window with `capable` false (other than 5-hour and 7-day) has no cap, so no cap line or row. `note` says when the value is from
defineProps<{ w: { label: string, pct: number | null, cap: number | null, resets?: string | null, over?: boolean, capable?: boolean, note?: string } }>()
</script>

<template>
  <div class="text-[12px]">
    <div class="flex justify-between gap-2"><span class="shrink-0 whitespace-nowrap">{{ w.label }}</span><span class="text-right tabular-nums" :class="w.over ? 'font-bold text-accent' : 'muted'"><template v-if="w.pct == null">{{ t('ui.use_bar.no_value') }}</template><template v-else>{{ t('ui.common.percent', { value: w.pct }) }}</template></span></div>
    <div class="ub mt-1" :class="{ none: w.pct == null }"><i v-if="w.pct != null" :class="{ over: w.over }" :style="{ width: Math.min(100, w.pct) + '%' }"></i><b v-if="w.cap != null" :style="{ left: 'calc(' + Math.min(100, w.cap) + '% - 1px)' }"></b></div>
    <div v-if="w.capable !== false" class="ukv mt-1.5"><span>{{ t('ui.use_bar.cap') }}</span><b class="tabular-nums">{{ w.cap != null ? t('ui.common.percent', { value: w.cap }) : t('ui.cap.none') }}</b></div>
    <div class="ukv" :class="{ 'mt-1.5': w.capable === false }"><span>{{ t('ui.use_bar.resets') }}</span><b class="tabular-nums">{{ w.resets ? fmt(w.resets) : '—' }}</b></div>
    <div v-if="w.note" class="mt-0.5 text-[11px] muted">{{ tr(w.note) }}</div>
  </div>
</template>
