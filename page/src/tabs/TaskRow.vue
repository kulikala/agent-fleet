<script setup lang="ts">
// One row of the task table. A sizer row is an invisible row placed only to set the column widths
import DdSelect from '../components/DdSelect.vue'
import MoreMenu from '../components/MoreMenu.vue'
import PendMark from '../components/PendMark.vue'
import StChip from '../components/StChip.vue'
import UiValue from '../components/UiValue.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt, varText } from '../lib/format'
import { t, tr } from '../lib/i18n'

defineProps<{ x: any, sizer?: boolean }>()
const { PRIO, canPin, cellFiles, cellText, cols, uiItems, uiVal, lockReason, locked, markOf, openFresh, pinHost, pinKey, pinOptions, pinReason, prioKey, prioOf, setPin, setPriority, stageLabel, stageNames, taskMenu, taskNow, top, usd } = useFleet()
</script>

<template>
  <tr :class="{ rowbtn: !sizer, sel: top && top.kind === 'task' && top.key === x.id, 'opacity-70': x._pending }" :inert="!!x._pending" :tabindex="sizer ? undefined : 0" @click="openFresh({ kind: 'task', key: x.id })" @keydown.enter.self="openFresh({ kind: 'task', key: x.id })">
    <td class="pin0 whitespace-nowrap"><span class="stc"><st-chip :s="x.state" :now="taskNow(x)" :failed="x._failed"></st-chip><span v-if="x.stale" class="chip t-failed ml-1" :title="t('ui.task_row.stale_title')">{{ t('ui.task_row.stale') }}</span></span></td>
    <td class="pin1 whitespace-nowrap font-medium">{{ x.id }} <span v-if="x.origin" class="rerun muted font-normal" :title="t('ui.task_row.rerun_of', { id: x.origin })">{{ t('ui.task_row.rerun') }}</span> <pend-mark :m="markOf(x.id)"></pend-mark></td>
    <td v-if="stageNames.length > 1" class="whitespace-nowrap">{{ tr(stageLabel(x.stage)) }}</td>
    <td v-for="(c, i) in cols" :key="c.key" :class="[typeof x.vars?.[c.key] === 'number' ? 'text-right tabular-nums' : 'max-w-[16em]', { gsep: i === 0 }]"><span class="cut" :title="varText(x.vars?.[c.key])"><file-text v-if="cellFiles(x, c).length" :size="14" class="cfic"></file-text>{{ cellText(x, c) }}</span></td>
    <td class="gsep" @click.stop @keydown.enter.stop><dd-select cell :model-value="prioKey(prioOf(x))" :options="PRIO" :disabled="locked" :title="locked ? tr(lockReason) : t('ui.task_row.priority_title', { id: x.id })" @update:model-value="v => setPriority(x, v)"></dd-select></td>
    <td @click.stop @keydown.enter.stop><dd-select v-if="canPin(x)" cell :model-value="pinKey(x)" :options="pinOptions" :title="t('ui.task_row.pin_title', { id: x.id })" @update:model-value="v => setPin(x, v)"></dd-select><span v-else class="cellro" :title="tr(pinReason(x))"><w-tag v-if="x.runner" :name="x.runner"></w-tag><span v-else class="muted">—</span></span></td>
    <td class="whitespace-nowrap"><template v-if="x.host && !canPin(x)">{{ x.host }}</template><span v-else-if="pinHost(x)" class="pinpc"><pin :size="12"></pin>{{ pinHost(x) }}</span><template v-else-if="x.host">{{ x.host }}</template><span v-else class="muted">—</span></td>
    <td class="max-w-[14em]"><span class="cut" :title="tr(x.skip || x.step)">{{ tr(x.skip || x.step) }}</span></td>
    <td class="whitespace-nowrap tabular-nums">{{ fmt(x.started) }}</td>
    <td class="whitespace-nowrap tabular-nums">{{ fmt(x.finished) }}</td>
    <td class="whitespace-nowrap text-right tabular-nums">{{ x.cost_usd ? usd(x.cost_usd) : '' }}</td>
    <td class="text-right tabular-nums">{{ x.questions ?? '' }}</td>
    <td v-for="it in uiItems.task" :key="it.id" :data-item="it.id" class="whitespace-nowrap" :class="{ 'text-right': it.format === 'number' || it.format === 'percent' }" @click="it.format === 'link' && $event.stopPropagation()"><ui-value :item="it" :value="uiVal(it, x.id)"></ui-value></td>
    <td class="text-right" @click.stop @keydown.enter.stop><more-menu v-if="!locked" :items="taskMenu(x)" :label="t('ui.task_row.more_for', { id: x.id })"></more-menu></td>
  </tr>
</template>
