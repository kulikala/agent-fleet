<script setup lang="ts">
// The “?” help. Shows the text on hover, keyboard focus or tap; closes on leaving, Esc or a press outside.
// The text is placed directly under body at a position computed from the screen coordinates of the “?” (so parent overflow or scrolling does not clip it)
import { nextTick, onMounted, onUnmounted, ref, useId } from 'vue'
import { t, tr } from '../lib/i18n'

defineProps<{ text: string, label?: string }>()
const open = ref(false)
const pinned = ref(false)
const placed = ref(false)
const x = ref(0)
const y = ref(0)
const id = 'hq-' + useId()
const el = ref<HTMLElement | null>(null)
const pop = ref<HTMLElement | null>(null)
function show () {
  const r = el.value!.getBoundingClientRect()
  open.value = true
  placed.value = false
  nextTick(() => {
    const p = pop.value
    if (!p) return
    const w = p.offsetWidth; const h = p.offsetHeight
    x.value = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - 8))
    y.value = r.bottom + 6 + h > innerHeight - 8 ? Math.max(8, r.top - 6 - h) : r.bottom + 6
    placed.value = true
  })
}
function hide (force?: boolean) { if (force || !pinned.value) { open.value = false; pinned.value = false } }
function tap () { if (pinned.value) hide(true); else { pinned.value = true; show() } }
function esc (e: KeyboardEvent) { if (open.value) { e.stopPropagation(); hide(true) } }
const onDoc = (e: Event) => { if (pinned.value && !el.value?.contains(e.target as Node)) hide(true) }
const onScroll = () => { if (open.value) hide(true) }
onMounted(() => { document.addEventListener('pointerdown', onDoc); addEventListener('scroll', onScroll, true) })
onUnmounted(() => { document.removeEventListener('pointerdown', onDoc); removeEventListener('scroll', onScroll, true) })
</script>

<template>
  <button ref="el" type="button" class="hq" :aria-label="label || t('ui.help_tip.label')" :aria-expanded="open" :aria-describedby="open ? id : undefined" @mouseenter="show" @mouseleave="hide()" @focus="show" @blur="hide(true)" @click.stop="tap" @keydown.esc="esc">?<teleport to="body"><span v-if="open" :id="id" ref="pop" role="tooltip" class="hq-pop" :style="{ left: x + 'px', top: y + 'px', visibility: placed ? 'visible' : 'hidden' }">{{ tr(text) }}</span></teleport></button>
</template>
