<script setup lang="ts">
// A chart over time (hand-drawn SVG). Values are stepped (the same until the next point): stacked areas if `stacked`, otherwise a single line.
// Pointing at it shows the time and values at that point. Lines are drawn only from points distinguishable at screen width, while tooltip values use all points
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { hm, md, niceStep, zoneMs } from '../lib/format'
import { t as tl } from '../lib/i18n'

export interface Series { key: string, label: string, color: string }
export interface Point { t: number, v: Record<string, number> }
const props = withDefaults(defineProps<{ series: Series[], points: Point[], stacked?: boolean, height?: number, fmtVal?: (v: number) => string, fmtTick?: (v: number) => string, label?: string, integer?: boolean, extra?: (t: number) => { label: string, v: number }[] }>(), {
  height: 150,
  fmtVal: (v: number) => String(v)
})
const w = ref(600)
const hx = ref<number | null>(null)
const root = ref<HTMLElement | null>(null)
const svg = ref<SVGSVGElement | null>(null)
let ro: ResizeObserver | undefined
onMounted(() => { ro = new ResizeObserver(e => { w.value = Math.max(220, Math.round(e[0].contentRect.width)) }); ro.observe(root.value!) })
onUnmounted(() => ro?.disconnect())

const R = 8
const T = 8
const B = 22
const tick = computed(() => props.fmtTick || props.fmtVal)
const t0 = computed(() => props.points.length ? props.points[0].t : 0)
const t1 = computed(() => { const n = props.points.length; return n ? Math.max(props.points[n - 1].t, t0.value + 60000) : 60000 })
const top = computed(() => {
  let m = 0
  for (const p of props.points) {
    let acc = 0
    for (const sr of props.series) { const v = p.v[sr.key] || 0; acc = props.stacked ? acc + v : v; if (acc > m) m = acc }
  }
  return m
})
const step = computed(() => Math.max(props.integer ? 1 : 0, niceStep(top.value / 4)))
const ymax = computed(() => top.value > 0 ? Math.ceil(top.value / step.value) * step.value : 1)
const L = computed(() => 10 + 7 * Math.max(2, String(tick.value(ymax.value)).length))
const yticks = computed(() => { const out: number[] = []; for (let v = 0; v <= ymax.value + 1e-9; v += step.value) out.push(v); return out })
const x = (t: number) => L.value + (t - t0.value) / (t1.value - t0.value) * (w.value - L.value - R)
const tx = (px: number) => t0.value + (px - L.value) / (w.value - L.value - R) * (t1.value - t0.value)
const y = (v: number) => T + (1 - v / ymax.value) * (props.height - T - B)
const xticks = computed(() => {
  const span = t1.value - t0.value
  const max = Math.max(2, Math.floor((w.value - L.value - R) / 84))
  const ivs = [5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880].map(m => m * 60000)
  const iv = ivs.find(v => span / v <= max) || ivs[ivs.length - 1]
  const out: { t: number, text: string }[] = []
  let prev = ''
  for (let t = Math.ceil((t0.value + zoneMs(t0.value)) / iv) * iv - zoneMs(t0.value); t <= t1.value; t += iv) {
    const day = md(t)
    out.push({ t, text: span >= 12 * 3600000 && day !== prev ? tl('ui.time_chart.stamp', { date: day, time: hm(t) }) : hm(t) })
    prev = day
  }
  return out
})
const idx = computed(() => {
  if (hx.value == null) return -1
  const t = tx(hx.value)
  let lo = 0
  let hi = props.points.length - 1
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (props.points[mid].t <= t) lo = mid; else hi = mid - 1 }
  return lo
})
const tip = computed(() => {
  if (idx.value < 0 || hx.value == null) return null
  const p = props.points[idx.value]
  const t = Math.min(t1.value, Math.max(t0.value, tx(hx.value)))
  const rows = props.series.map(sr => ({ ...sr, v: p.v[sr.key] || 0 }))
  return { time: tl('ui.time_chart.stamp', { date: md(t), time: hm(t) }), rows: props.stacked ? rows.slice().reverse() : rows, total: props.stacked ? rows.reduce((a, r) => a + r.v, 0) : null, extra: props.extra?.(p.t) || [] }
})
// Points to draw: of points that fall on the same position (1/4 px), only the last is kept
const drawn = computed(() => {
  const out: Point[] = []
  let at = -1
  for (const p of props.points) { const c = Math.floor(x(p.t) * 4); if (c === at) out[out.length - 1] = p; else out.push(p); at = c }
  return out
})
// [bottom, top] of each series at each point
const bands = computed(() => drawn.value.map(p => { let acc = 0; return props.series.map(sr => { const v = p.v[sr.key] || 0; const lo = props.stacked ? acc : 0; acc += v; return [lo, props.stacked ? acc : v] }) }))
// Stepped line along the top (side=1) or bottom (side=0) of series i
function edge (i: number, side: number) {
  let d = ''
  drawn.value.forEach((p, k) => {
    const yy = y(bands.value[k][i][side]).toFixed(1)
    const xx = x(p.t).toFixed(1)
    d += k === 0 ? `M${xx},${yy}` : `H${xx}V${yy}`
  })
  return d + `H${x(t1.value).toFixed(1)}`
}
function area (i: number) {
  const n = drawn.value.length
  let d = edge(i, 1) + `V${y(bands.value[n - 1][i][0]).toFixed(1)}`
  for (let k = n - 1; k >= 0; k--) {
    d += `H${x(drawn.value[k].t).toFixed(1)}`
    if (k > 0) d += `V${y(bands.value[k - 1][i][0]).toFixed(1)}`
  }
  return d + 'Z'
}
// The lines do not change while the pointer moves
const paths = computed(() => props.points.length ? props.series.map((sr, i) => ({ ...sr, edge: edge(i, 1), area: props.stacked ? area(i) : '' })) : [])
function move (e: PointerEvent) { const r = svg.value!.getBoundingClientRect(); hx.value = Math.min(w.value - R, Math.max(L.value, e.clientX - r.left)) }
function leave () { hx.value = null }
</script>

<template>
  <div ref="root" class="tc" :style="{ height: height + 'px' }">
    <svg ref="svg" :width="w" :height="height" :viewBox="'0 0 ' + w + ' ' + height" role="img" :aria-label="label" @pointermove="move" @pointerdown="move" @pointerleave="leave">
      <g class="tc-grid"><line v-for="v in yticks" :key="'g' + v" :x1="L" :x2="w - R" :y1="y(v)" :y2="y(v)"></line></g>
      <template v-if="points.length">
        <template v-if="stacked">
          <path v-for="p in paths" :key="'a' + p.key" :d="p.area" :style="{ fill: p.color }"></path>
          <path v-for="p in paths" :key="'e' + p.key" :d="p.edge" class="tc-gap"></path>
        </template>
        <template v-else><path v-for="p in paths" :key="'l' + p.key" :d="p.edge" class="tc-line" :style="{ stroke: p.color }"></path></template>
      </template>
      <g class="tc-ax"><text v-for="v in yticks" :key="'y' + v" :x="L - 6" :y="y(v) + 4" text-anchor="end">{{ tick(v) }}</text>
        <text v-for="k in xticks" :key="'x' + k.t" :x="x(k.t)" :y="height - 6" :text-anchor="x(k.t) < L + 30 ? 'start' : x(k.t) > w - R - 30 ? 'end' : 'middle'">{{ k.text }}</text></g>
      <line v-if="tip" class="tc-cross" :x1="hx!" :x2="hx!" :y1="T" :y2="height - B"></line>
    </svg>
    <div v-if="tip" class="tc-tip" :style="{ left: Math.max(0, Math.min(hx! + 12, w - 176)) + 'px' }">
      <div class="font-bold tabular-nums">{{ tip.time }}</div>
      <div v-for="r in tip.rows" :key="r.key" class="tc-row"><i :style="{ background: r.color }"></i><span>{{ r.label }}</span><b class="tabular-nums">{{ fmtVal(r.v) }}</b></div>
      <div v-if="tip.total != null" class="tc-row tc-sum"><i></i><span>{{ tl('ui.time_chart.total') }}</span><b class="tabular-nums">{{ fmtVal(tip.total) }}</b></div>
      <div v-for="e in tip.extra" :key="e.label" class="tc-row muted"><i></i><span>{{ e.label }}</span><b class="tabular-nums">{{ fmtVal(e.v) }}</b></div>
    </div>
  </div>
</template>
