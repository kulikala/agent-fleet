<script setup lang="ts">
// Editing concurrency: normally a number (with a pencil mark); pressing it floats a slider with its range in place.
// Releasing the thumb or pressing Enter applies the value and returns to the number. Arrow keys move it; Esc or a press outside returns without changing
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { t } from '../lib/i18n'

const props = defineProps<{ value: number, min: number, max: number, disabled?: boolean, label: string, title?: string }>()
const emit = defineEmits<{ commit: [v: number] }>()
const v = ref(props.value)
const open = ref(false)
const kbd = ref(false)
const root = ref<HTMLElement | null>(null)
const b = ref<HTMLElement | null>(null)
const r = ref<HTMLElement | null>(null)
watch(() => props.value, n => { if (!open.value) v.value = n })
function start () { if (props.disabled) return; v.value = props.value; open.value = true; nextTick(() => r.value?.focus()) }
function cancel () { v.value = props.value; open.value = false }
function done () { const n = Number(v.value); open.value = false; if (n !== props.value) emit('commit', n); nextTick(() => b.value?.focus()) }
function onKey (e: KeyboardEvent) {
  if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(e.key)) kbd.value = true
  else if (e.key === 'Enter') { e.preventDefault(); done() } else if (e.key === 'Escape') { e.stopPropagation(); cancel(); nextTick(() => b.value?.focus()) }
}
// A change event while moving with the keyboard does not apply the value (Enter does)
function onChange () { if (kbd.value) { kbd.value = false; return } done() }
const onDoc = (e: Event) => { if (open.value && !root.value?.contains(e.target as Node)) cancel() }
onMounted(() => document.addEventListener('pointerdown', onDoc))
onUnmounted(() => document.removeEventListener('pointerdown', onDoc))
</script>

<template>
  <div ref="root" class="rng" :class="{ dis: disabled }">
    <button ref="b" type="button" class="rng-btn ined" :class="{ dis: disabled }" :aria-disabled="disabled" :aria-label="t('ui.range.value_button', { label, value })" :title="title" @click="start"><b class="tabular-nums">{{ value }}</b><span class="ined-pen" aria-hidden="true"><pencil :size="13" /></span></button>
    <div v-if="open" class="rng-pop" role="group" :aria-label="label">
      <div class="rng-track"><input ref="r" v-model.number="v" type="range" :min="min" :max="max" step="1" :aria-label="label" @keydown="onKey" @change="onChange"><div class="rng-ends" aria-hidden="true"><span>{{ min }}</span><span>{{ max }}</span></div></div>
      <b class="rng-val tabular-nums">{{ v }}</b>
    </div>
  </div>
</template>
