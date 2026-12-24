<script setup lang="ts">
// A tab the status adds (lib/tabs.ts): its blocks, one under another. A block with nothing the page knows is left out
import { computed } from 'vue'
import EmptyBox from '../components/EmptyBox.vue'
import PendMark from '../components/PendMark.vue'
import UiValue from '../components/UiValue.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { namedIcon } from '../lib/icons'
import { label, num, t, tr } from '../lib/i18n'
import { renderMarkdown } from '../lib/markdown'
import { type ExtraTab, type TabBlock, tabValue } from '../lib/tabs'
import { type UiItem, uiDefs } from '../lib/uiitems'
import { st } from '../lib/words'

const props = defineProps<{ tab: ExtraTab }>()
const { d, engineLabel, locked, markOf, send, stageLabel, uiItems, uiVal, usd } = useFleet()

// The fields of a task or worker row that a table can show, by the name a column uses: heading and text
interface Field { title: () => string, text: (row: any) => string, right?: boolean }
const yesNo = (v: unknown) => (v == null ? '' : v ? t('ui.extra_tab.yes') : t('ui.extra_tab.no'))
const plain = (key: string, title: () => string, right = false): [string, Field] => [key, { title, right, text: row => tr(row[key]) }]
const count = (key: string, title: () => string): [string, Field] => [key, { title, right: true, text: row => num(row[key]) }]
const money: Field = { title: () => t('ui.tasks_tab.cost'), right: true, text: row => (row.cost_usd ? usd(row.cost_usd) : '') }
const FIELDS: Record<'task' | 'worker', Record<string, Field>> = {
  task: Object.fromEntries([
    plain('id', () => t('ui.tasks_tab.id')),
    ['state', { title: () => t('ui.tasks_tab.state'), text: row => st(row.state).label }],
    ['stage', { title: () => t('ui.tasks_tab.stage'), text: row => tr(stageLabel(row.stage)) }],
    plain('runner', () => t('ui.tasks_tab.worker')),
    plain('host', () => t('ui.tasks_tab.machine')),
    count('attempt', () => t('ui.extra_tab.attempt')),
    count('priority', () => t('ui.tasks_tab.priority')),
    count('weight', () => t('ui.extra_tab.weight')),
    plain('step', () => t('ui.tasks_tab.step')),
    ['started', { title: () => t('ui.tasks_tab.started'), text: row => fmt(row.started) }],
    ['finished', { title: () => t('ui.tasks_tab.finished'), text: row => fmt(row.finished) }],
    plain('result', () => t('ui.extra_tab.result')),
    ['cost_usd', money]
  ]),
  worker: Object.fromEntries([
    plain('name', () => t('ui.control_tab.col_worker')),
    plain('host', () => t('ui.control_tab.col_machine')),
    ['engine', { title: () => t('ui.control_tab.col_engine'), text: row => engineLabel(row) }],
    plain('label', () => t('ui.extra_tab.label')),
    plain('model', () => t('ui.extra_tab.model')),
    plain('effort', () => t('ui.extra_tab.effort')),
    plain('account', () => t('ui.extra_tab.account')),
    count('concurrency', () => t('ui.control_tab.col_concurrency')),
    ['alive', { title: () => t('ui.extra_tab.alive'), text: row => yesNo(row.alive) }],
    ['stopped', { title: () => t('ui.extra_tab.stopped'), text: row => yesNo(row.stopped) }],
    ['released', { title: () => t('ui.extra_tab.released'), text: row => yesNo(row.released) }],
    ['done', { title: () => t('ui.worker_panel.done'), right: true, text: row => num(Array.isArray(row.done) ? row.done.length : row.done) }],
    ['cost_usd', money]
  ])
}
const right = (format: string) => format === 'number' || format === 'percent'

// The table of a task or worker block: the columns the page knows, as fields of the row or optional items
function rowsTable (rows: 'task' | 'worker', columns: string[]) {
  const items = uiItems.value[rows]
  const cols = columns.map(id => {
    const item = items.find((x: UiItem) => x.id === id)
    if (item) return { id, title: item.label, right: right(item.format), item, field: null }
    const field = FIELDS[rows][id]
    return field ? { id, title: field.title(), right: !!field.right, item: null, field } : null
  }).filter(c => c !== null)
  const list: any[] = (rows === 'task' ? d.value?.tasks : d.value?.runners?.filter((r: any) => !r._pending)) || []
  return { cols, list, key: rows === 'task' ? 'id' : 'name' }
}
// The table a command of the tab printed: cells have the form of item values
function commandTable (id: string) {
  const v = tabValue(d.value, props.tab.key, id)
  if (!v || !Array.isArray(v.columns) || !Array.isArray(v.rows)) return null
  const defs = uiDefs({ ui_items: { defs: v.columns.map((c: any, i: number) => ({ id: 'c' + i, where: 'task', format: c?.format, label: c?.label })) } }, 'task')
  return { cols: defs, rows: v.rows as any[][], cut: !!v.cut }
}

// What each block shows now; null when there is nothing to draw
function view (b: TabBlock) {
  if (b.kind === 'values') {
    const items = b.items.map(id => uiItems.value.overview.find((x: UiItem) => x.id === id)).filter(x => !!x)
    return items.length ? { kind: 'values' as const, items } : null
  }
  if (b.kind === 'markdown') {
    const v = tabValue(d.value, props.tab.key, b.id)
    return { kind: 'markdown' as const, html: typeof v?.text === 'string' ? renderMarkdown(v.text) : null, cut: !!v?.cut }
  }
  // Only the owner can send the request of an action
  if (b.kind === 'action') return locked.value ? null : { kind: 'action' as const, label: label(b.label), text: b.text, mark: markOf('', o => o.kind === 'request' && o.text === b.text) }
  if (b.rows === 'command') return { kind: 'command' as const, table: commandTable(b.id) }
  const table = rowsTable(b.rows, b.columns)
  return table.cols.length ? { kind: 'rows' as const, ...table } : null
}
const blocks = computed(() => props.tab.blocks.map(view).filter(x => x !== null))
const sending = (mark: { key: string } | null) => !!mark && ['wait', 'late', 'taken', 'unsent'].includes(mark.key)
function act (text: string, mark: { key: string } | null) { if (!sending(mark)) send('request', '', {}, text) }
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf"><span class="cmeta inline-flex items-center gap-1"><component :is="namedIcon(tab.icon)" v-if="namedIcon(tab.icon)" :size="14" aria-hidden="true" />{{ tab.label }}</span></div>
  <div class="pbody"><div class="xtab mx-auto grid max-w-[1240px] grid-cols-[minmax(0,1fr)] gap-6 p-4 md:p-6">
    <section v-for="(b, n) in blocks" :key="n" :data-block="b.kind">
      <div v-if="b.kind === 'values'" class="uicards"><div v-for="it in b.items" :key="it.id" class="uicard" :data-item="it.id"><span class="uic-l">{{ it.label }}</span><span class="uic-v"><ui-value :item="it" :value="uiVal(it)"></ui-value></span></div></div>
      <div v-else-if="b.kind === 'rows'" v-xfade class="tframe xf">
        <table class="tbl even">
          <thead><tr><th v-for="c in b.cols" :key="c.id" :class="{ 'text-right': c.right }">{{ c.title }}</th></tr></thead>
          <tbody>
            <tr v-for="row in b.list" :key="row[b.key]"><td v-for="c in b.cols" :key="c.id" :class="{ 'text-right tabular-nums': c.right }"><ui-value v-if="c.item" :item="c.item" :value="uiVal(c.item, row[b.key])"></ui-value><template v-else>{{ c.field!.text(row) }}</template></td></tr>
          </tbody>
        </table>
      </div>
      <template v-else-if="b.kind === 'command'">
        <empty-box v-if="!b.table" sm icon="Hourglass" :title="t('ui.extra_tab.empty_title')" :text="t('ui.extra_tab.empty_text')"></empty-box>
        <template v-else>
          <div v-xfade class="tframe xf">
            <table class="tbl even">
              <thead><tr><th v-for="c in b.table.cols" :key="c.id" :class="{ 'text-right': right(c.format) }">{{ c.label }}</th></tr></thead>
              <tbody><tr v-for="(row, i) in b.table.rows" :key="i"><td v-for="(c, j) in b.table.cols" :key="c.id" :class="{ 'text-right': right(c.format) }"><ui-value :item="c" :value="row[j]"></ui-value></td></tr></tbody>
            </table>
          </div>
          <p v-if="b.table.cut" class="xcut muted">{{ t('ui.extra_tab.cut') }}</p>
        </template>
      </template>
      <template v-else-if="b.kind === 'markdown'">
        <empty-box v-if="b.html === null" sm icon="Hourglass" :title="t('ui.extra_tab.empty_title')" :text="t('ui.extra_tab.empty_text')"></empty-box>
        <!-- eslint-disable-next-line vue/no-v-html -- HTML sanitized by renderMarkdown -->
        <div v-else class="md" v-html="b.html"></div>
        <p v-if="b.cut" class="xcut muted">{{ t('ui.extra_tab.cut') }}</p>
      </template>
      <div v-else class="flex flex-wrap items-center gap-3">
        <button type="button" class="ctl primary" :class="{ off: sending(b.mark) }" :aria-disabled="sending(b.mark)" :title="b.text" @click="act(b.text, b.mark)"><span><component :is="'Send'" :size="16" /></span>{{ b.label }}</button>
        <pend-mark :m="b.mark"></pend-mark>
      </div>
    </section>
    <p v-if="tab.cut" class="xcut muted">{{ t('ui.extra_tab.cut') }}</p>
  </div></div>
</div>
</template>
