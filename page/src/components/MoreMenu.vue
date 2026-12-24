<script setup lang="ts">
// The “⋯” menu at the right end of a row: rarely used and irreversible actions. Irreversible ones are red (pressing one opens a confirmation panel).
// `disabled` is the sentence saying why it cannot be pressed
import { ref } from 'vue'
import { useFloat } from '../lib/float'
import { tr } from '../lib/i18n'

export interface MenuItem { label: string, run: () => void, title?: string, disabled?: string, danger?: boolean }
defineProps<{ items: MenuItem[], label: string }>()
const root = ref<HTMLElement | null>(null)
const btn = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
const { open, esc } = useFloat(root, btn, list)
function choose (it: MenuItem) { if (it.disabled) return; open.value = false; it.run() }
</script>

<template>
  <div ref="root" class="dd inline-block" @keydown.esc="esc">
    <button ref="btn" type="button" class="ctl more" :title="label" :aria-label="label" aria-haspopup="menu" :aria-expanded="open" @click="open = !open"><more-horizontal :size="18" /></button>
    <Teleport to="body">
      <div v-if="open" ref="list" class="dd-list right" role="menu" @keydown.esc="esc">
        <button v-for="it in items" :key="it.label" type="button" role="menuitem" :class="{ dng: it.danger }" :aria-disabled="!!it.disabled" :title="tr(it.disabled || it.title)" @click="choose(it)">{{ it.label }}</button>
      </div>
    </Teleport>
  </div>
</template>
