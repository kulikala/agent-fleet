<script setup lang="ts">
import CapSelect from '../components/CapSelect.vue'
import CopyPath from '../components/CopyPath.vue'
import UiValue from '../components/UiValue.vue'
import CommentBox from '../components/CommentBox.vue'
import MoreMenu from '../components/MoreMenu.vue'
import RangeNum from '../components/RangeNum.vue'
import OpList from '../components/OpList.vue'
import PendMark from '../components/PendMark.vue'
import RunChip from '../components/RunChip.vue'
import StChip from '../components/StChip.vue'
import UsageNote from '../components/UsageNote.vue'
import UseBar from '../components/UseBar.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { capName, capRule, usageRows } from '../lib/caps'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { engineName } from '../lib/engines'
import { linkLabel, linkUrl, outputPath } from '../lib/output'
import { isBad, kindLabel, runKey } from '../lib/words'

const { d, usageOf, runnerDone, ago, lockReason, locked, concMax, runnerPanelMenu, setConcurrency, commentsOf, cost, opsOf, markOf, runnerView, engIcon, runnerFields, uiItems, uiVal, idName, pRunner, push, runnerEvents, runnerTarget, runnerTasks, showRunnerTasks, stateCounts } = useFleet()
const STOPPED_BY = ['worker', 'fleet', 'version']
</script>

<template>
<div class="phead"><div class="flex flex-wrap items-center gap-2"><w-tag big :name="pRunner.name"></w-tag><run-chip :r="pRunner"></run-chip><pend-mark :m="markOf(pRunner.name)"></pend-mark><span class="muted">{{ pRunner.host }}</span></div><more-menu v-if="!locked" class="flex-none" :items="runnerPanelMenu(pRunner)" :label="t('ui.worker_panel.menu', { name: pRunner.name })"></more-menu></div>
<dl class="kv mt-3">
  <template v-if="runKey(pRunner) === 'stopped' && STOPPED_BY.includes(pRunner.stopped_by)"><dt>{{ t('ui.worker_panel.stopped_by') }}</dt><dd data-field="stopped-by">{{ pRunner.stopped_by === 'version' ? t('ui.worker_panel.stopped_by_version', { host: pRunner.host }) : pRunner.stopped_by === 'worker' ? t('ui.worker_panel.stopped_by_worker') : t('ui.worker_panel.stopped_by_fleet') }}</dd></template>
  <dt>{{ t('ui.worker_panel.engine') }}</dt><dd><span class="eng"><component :is="engIcon(pRunner)" :size="14" class="shrink-0"></component><span class="cut">{{ engineName(d, pRunner.engine) }}</span></span></dd>
  <template v-for="f in runnerFields(pRunner)" :key="f.key"><dt>{{ f.label }}</dt><dd :data-field="f.key">{{ f.value }}</dd></template>
  <dt>{{ t('ui.worker_panel.concurrency') }}</dt><dd><range-num :value="runnerView(pRunner).concurrency" :min="1" :max="concMax(pRunner)" :disabled="runnerView(pRunner).released || locked" :label="t('ui.worker_panel.concurrency_of', { name: pRunner.name })" :title="locked ? tr(lockReason) : runnerView(pRunner).released ? t('ui.worker_panel.concurrency_released') : t('ui.worker_panel.concurrency_title', { max: concMax(pRunner) })" @commit="v => setConcurrency(pRunner, v)"></range-num></dd>
  <dt>{{ t('ui.worker_panel.cap_five_hour') }}</dt><dd><cap-select :r="pRunner" w="five_hour"></cap-select></dd>
  <dt>{{ t('ui.worker_panel.cap_seven_day') }}</dt><dd><cap-select :r="pRunner" w="seven_day"></cap-select></dd>
  <template v-if="pRunner.usage_cap_local && pRunner.usage_cap_local !== 'none'"><dt>{{ t('ui.worker_panel.cap_local') }}</dt><dd data-field="cap-local"><div>{{ capName(pRunner.usage_cap_local) }}</div><div class="muted text-[12px]">{{ t('ui.worker_panel.cap_local_note', { host: pRunner.host }) }}</div></dd></template>
  <template v-if="pRunner.tool_version && pRunner.tool_version.state !== 'unknown'"><dt>{{ t('ui.worker_panel.version') }}</dt><dd data-field="version"><div>{{ pRunner.tool_version.version || t('ui.worker_panel.version_unrecorded') }}</div><div v-if="pRunner.tool_version.state === 'old'" class="muted text-[12px]">{{ t(pRunner.tool_version.restart ? 'ui.worker_panel.version_restart' : 'ui.worker_panel.version_old', { host: pRunner.host }) }}</div><div v-else-if="pRunner.tool_version.state === 'unsupported'" class="text-[12px] text-accent">{{ t('ui.worker_panel.version_unsupported', { needed: pRunner.tool_version.needed, host: pRunner.host }) }}</div></dd></template>
  <dt>{{ t('ui.worker_panel.last_seen') }}</dt><dd>{{ pRunner.last_seen ? t('ui.worker_panel.time_ago', { time: fmt(pRunner.last_seen), ago: ago(pRunner.last_seen) }) : t('ui.worker_panel.not_entered') }}</dd>
  <dt>{{ t('ui.worker_panel.done') }}</dt><dd>{{ t('ui.worker_panel.count', { count: runnerDone(pRunner.name) }) }}</dd>
  <dt>{{ t('ui.worker_panel.cost') }}</dt><dd>{{ tr(cost(pRunner)) }}</dd>
  <template v-for="it in uiItems.worker" :key="it.id"><dt>{{ it.label }}</dt><dd :data-item="it.id"><ui-value :item="it" :value="uiVal(it, pRunner.name)"></ui-value></dd></template>
</dl>
<template v-if="!pRunner.released">
  <h3 class="sec aux">{{ t('ui.worker_panel.usage') }}</h3>
  <div class="grid gap-2" :class="{ 'opacity-60': usageOf(pRunner).old }"><use-bar v-for="w in usageRows(pRunner)" :key="w.key" :w="w"></use-bar></div>
  <div v-if="pRunner.usage?.using_extra_usage === true" class="mt-2 text-[12px] font-bold">{{ t('ui.worker_panel.extra_usage') }}</div>
  <div class="mt-1 text-[12px]"><usage-note :r="pRunner" wrap></usage-note></div>
  <div class="mt-1 muted"><template v-if="capRule(pRunner.usage_cap)">{{ t('ui.worker_panel.note', { note: capRule(pRunner.usage_cap) }) }}</template></div>
  <template v-if="pRunner.hold">
    <h3 class="sec aux">{{ t('ui.worker_panel.hold') }}</h3>
    <div>{{ tr(pRunner.hold) }}</div>
  </template>
</template>
<h3 class="sec aux">{{ t('ui.worker_panel.tasks') }}</h3>
<div class="hr">
  <template v-for="c in stateCounts(pRunner.name)" :key="c.key">
    <div class="flex items-center gap-2 pt-2 pb-1"><st-chip :s="c.key"></st-chip><b class="tabular-nums">{{ t('ui.worker_panel.count', { count: c.n }) }}</b></div>
    <v-list :items="runnerTasks(pRunner.name, c.key)" :item-key="x => x.id" :estimate="28" class="hr"><template #default="{ item: x }"><div class="flex flex-wrap items-center justify-between gap-2 py-1 pl-3"><button type="button" class="lnk min-w-0 flex-1" @click="push({ kind: 'task', key: x.id })">{{ tr(idName(x.id)) }}</button><copy-path v-if="x.state === 'done' && x.files?.length" small :path="outputPath(d, x.id)" :url="linkUrl(d, 'out', x.id)" :url-label="linkLabel(d, 'out')" :label="t('ui.worker_panel.copy_output', { id: x.id })"></copy-path></div></template></v-list>
  </template>
  <div v-if="!runnerTasks(pRunner.name).length" class="py-1.5 muted">{{ t('ui.worker_panel.no_tasks') }}</div>
</div>
<button v-if="runnerTasks(pRunner.name).length" type="button" class="ctl mt-2" @click="showRunnerTasks(pRunner.name)"><span><list-checks :size="16"></list-checks></span>{{ t('ui.worker_panel.show_tasks') }}</button>
<h3 class="sec aux">{{ t('ui.worker_panel.recent') }}</h3>
<ol class="m-0 list-none p-0 hr">
  <li v-for="(e, i) in runnerEvents(pRunner.name)" :key="i" class="grid grid-cols-[6.5em_minmax(0,1fr)] gap-2 py-1"><span class="tabular-nums muted">{{ fmt(e.at) }}</span><span><b :class="isBad(e.what) ? 'text-accent' : ''">{{ kindLabel(e.what) }}</b><span v-if="e.task" class="ml-2">{{ tr(idName(e.task)) }}</span><span v-if="e.text" class="muted">{{ t('ui.worker_panel.note', { note: tr(e.text) }) }}</span></span></li>
</ol>
<op-list :list="opsOf(pRunner.name)"></op-list>
<comment-box :list="commentsOf(pRunner.name)" :target="runnerTarget(pRunner)"></comment-box>
</template>
