<script setup lang="ts">
// Renders only the visible rows of a long list. The range is taken from the position of the vertically scrolling frame (.pbody or .side-body); empty spacer rows keep the height of what is not rendered.
// Row heights are measured and remembered when rendered; rows not yet rendered are assumed to have the average height. The focused row and the selected row (`sel`) are kept even outside the range.
// The slot renders one element per item. For a table, set `tag` to tbody and render a tr in the slot
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, ref, shallowRef, watch } from 'vue'

const props = withDefaults(defineProps<{ items: any[], tag?: string, itemKey?: (x: any) => any, estimate?: number, sel?: number }>(), { tag: 'div', itemKey: (x: any) => x, estimate: 45, sel: -1 })
const EXTRA = 10   // short off-screen lists also get all rows rendered, so the content below is positioned from the start
const root = ref<HTMLElement | null>(null)
const range = shallowRef({ from: 0, to: 30 })
const focus = shallowRef<{ i: number, key: any } | null>(null)
const heights = new Map<any, number>()   // only rows whose measured height differs from average are remembered
let average = props.estimate
let measured = false
const changed = ref(0)   // bumped when the recorded heights change
let scroller: HTMLElement | null = null
let width = 0
let watcher: ResizeObserver | undefined

const spacer = computed(() => props.tag === 'tbody' ? 'tr' : ['ol', 'ul'].includes(props.tag) ? 'li' : 'div')
// Top of each row (the last entry is the total height)
const tops = computed(() => {
  void changed.value
  const n = props.items.length
  const out = new Float64Array(n + 1)
  if (!heights.size) { for (let i = 1; i <= n; i++) out[i] = i * average; return out }
  for (let i = 0; i < n; i++) out[i + 1] = out[i] + (heights.get(props.itemKey(props.items[i])) ?? average)
  return out
})
const at = (y: number) => {   // the row at position y
  let lo = 0
  let hi = Math.max(0, props.items.length - 1)
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (tops.value[mid] <= y) lo = mid; else hi = mid - 1 }
  return lo
}
// Rows to render, and the gaps between them
const cells = computed(() => {
  const n = props.items.length
  const list: number[] = []
  for (let i = range.value.from; i < Math.min(n, range.value.to); i++) list.push(i)
  const add = (i: number) => { if (i >= 0 && i < n && !list.includes(i)) list.push(i) }
  add(props.sel)
  const f = focus.value
  if (f) add(f.i < n && props.itemKey(props.items[f.i]) === f.key ? f.i : props.items.findIndex(x => props.itemKey(x) === f.key))
  list.sort((a, b) => a - b)
  const out: { key: any, i: number, item?: any, gap: number }[] = []
  let next = 0
  for (const i of list) {
    if (i > next) out.push({ key: 'gap' + out.length, i: -1, gap: tops.value[i] - tops.value[next] })
    out.push({ key: props.itemKey(props.items[i]), i, item: props.items[i], gap: 0 })
    next = i + 1
  }
  if (next < n) out.push({ key: 'end', i: -1, gap: tops.value[n] - tops.value[next] })
  return out
})

function place () {
  if (!root.value || !scroller || !props.items.length) return
  const view = scroller.clientHeight
  const y = scroller.getBoundingClientRect().top - root.value.getBoundingClientRect().top
  // Render half a screen plus EXTRA rows beyond each end, and render again when within a quarter screen of the edge
  const need = { from: at(y - view / 4), to: at(y + view * 1.25) + 1 }
  const now = range.value
  const next = { from: Math.max(0, at(y - view / 2) - EXTRA), to: at(y + view * 1.5) + 1 + EXTRA }
  if (need.from >= now.from && need.to <= Math.min(now.to, props.items.length) && now.to - now.from <= (next.to - next.from) * 2) return
  range.value = next
}
// Remember the heights of rendered rows. When they differ from the estimate, adjust the scroll position so visible rows do not move
function measure () {
  if (!root.value || !scroller) return
  const rows = [...root.value.children] as HTMLElement[]
  const found: [any, HTMLElement, number][] = []
  cells.value.forEach((c, k) => { if (c.i >= 0 && rows[k]) found.push([c.key, rows[k], rows[k].getBoundingClientRect().height]) })
  if (!found.length || !found[0][2]) return
  let diff = false
  if (!measured) {
    measured = true
    const mean = found.reduce((a, f) => a + f[2], 0) / found.length
    if (Math.abs(mean - average) > 0.1) { average = mean; diff = true }
  }
  for (const [key, , h] of found) {
    if (Math.abs(h - (heights.get(key) ?? average)) < 0.1) continue
    heights.set(key, h)
    diff = true
  }
  if (!diff) return
  const edge = scroller.getBoundingClientRect().top
  const anchor = found.find(f => f[1].getBoundingClientRect().bottom > edge)?.[1]
  const before = anchor?.getBoundingClientRect().top
  const end = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1   // if scrolled to the end, stay at the end even when heights change
  changed.value++
  nextTick(() => {
    if (end && scroller) scroller.scrollTop = scroller.scrollHeight
    else if (anchor?.isConnected && scroller && root.value!.getBoundingClientRect().top < edge) {
      const move = anchor.getBoundingClientRect().top - before!
      if (Math.abs(move) > 0.5) scroller.scrollTop += move
    }
    place()
  })
}
const keyAt = (e: FocusEvent) => {
  const k = ([...root.value!.children] as HTMLElement[]).findIndex(x => x.contains(e.target as Node))
  const c = cells.value[k]
  focus.value = c && c.i >= 0 ? { i: c.i, key: c.key } : null
}
const leave = (e: FocusEvent) => { if (!root.value?.contains(e.relatedTarget as Node)) focus.value = null }

onMounted(() => {
  scroller = root.value!.closest<HTMLElement>('.pbody, .side-body')
  scroller?.addEventListener('scroll', place, { passive: true })
  watcher = new ResizeObserver(() => {
    const w = root.value?.clientWidth || scroller!.clientWidth
    // A width change alters wrapping, so measure again
    if (width && w !== width) { heights.clear(); measured = false; measure() }
    width = w
    place()
  })
  if (scroller) watcher.observe(scroller)
  place()
  measure()
})
onUpdated(() => { measure() })
onBeforeUnmount(() => { scroller?.removeEventListener('scroll', place); watcher?.disconnect() })
watch(() => props.items, () => nextTick(place))
</script>

<template>
  <component :is="tag" ref="root" @focusin="keyAt" @focusout="leave">
    <template v-for="c in cells" :key="c.key">
      <component :is="spacer" v-if="c.i < 0" class="vsp" aria-hidden="true" :style="tag === 'tbody' ? undefined : { height: c.gap + 'px' }"><td v-if="tag === 'tbody'" :style="{ height: c.gap + 'px' }"></td></component>
      <slot v-else :item="c.item" :index="c.i"></slot>
    </template>
  </component>
</template>
