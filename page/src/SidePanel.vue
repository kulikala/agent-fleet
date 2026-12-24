<script setup lang="ts">
// Side panel: details of the item selected in a list, confirmations and add forms. The content switches by the kind at the
// top of the stack (top), and "Back" returns to the previous one. On small screens it is a sheet that rises from the bottom
import { useFleet } from './fleet'
import { t, tr } from './lib/i18n'
import AddRunnerPanel from './panels/AddRunnerPanel.vue'
import AddTaskPanel from './panels/AddTaskPanel.vue'
import AlertPanel from './panels/AlertPanel.vue'
import ConfirmPanel from './panels/ConfirmPanel.vue'
import EditRunnerPanel from './panels/EditRunnerPanel.vue'
import EventPanel from './panels/EventPanel.vue'
import FilePanel from './panels/FilePanel.vue'
import FilesPanel from './panels/FilesPanel.vue'
import HostPanel from './panels/HostPanel.vue'
import LegendPanel from './panels/LegendPanel.vue'
import OpPanel from './panels/OpPanel.vue'
import RunnerPanel from './panels/RunnerPanel.vue'
import StatePanel from './panels/StatePanel.vue'
import TaskPanel from './panels/TaskPanel.vue'

const { back, pAlert, pEdit, pEvent, pHost, pNav, pOp, pRunner, pTask, panelTitle, stack, stepItem, top } = useFleet()
const PREV = { event: 'ui.side_panel.prev_event', op: 'ui.side_panel.prev_op', alert: 'ui.side_panel.prev_alert' } as Record<string, string>
const NEXT = { event: 'ui.side_panel.next_event', op: 'ui.side_panel.next_op', alert: 'ui.side_panel.next_alert' } as Record<string, string>
</script>

<template>
  <div class="scrim" aria-hidden="true"></div>
  <aside id="sidepanel" class="side" role="dialog" :aria-label="tr(panelTitle)">
    <div class="side-head flex min-h-12 flex-none items-center gap-2 border-b border-line px-3">
      <button v-if="stack.length > 1" type="button" class="ctl flex-none" :title="t('ui.side_panel.back_title')" :aria-label="t('ui.side_panel.back_label')" @click="back()"><span><arrow-left :size="16" /></span><span class="wide-only">{{ t('ui.side_panel.back') }}</span></button>
      <b class="side-ttl mr-auto min-w-0 truncate" :title="tr(panelTitle)">{{ tr(panelTitle) }}</b>
      <span v-if="['event', 'op', 'alert'].includes(top.kind) && pNav.n && pNav.i >= 0" class="pnav"><span class="pnav-n tabular-nums">{{ t('ui.side_panel.position', { index: pNav.i + 1, total: pNav.n }) }}</span><button type="button" class="ctl ic" :disabled="pNav.i <= 0" :title="t('ui.side_panel.with_key', { label: t(PREV[top.kind]), key: '↑' })" :aria-label="t(PREV[top.kind])" @click="stepItem(-1)"><chevron-up :size="16" /></button><button type="button" class="ctl ic" :disabled="pNav.i >= pNav.n - 1" :title="t('ui.side_panel.with_key', { label: t(NEXT[top.kind]), key: '↓' })" :aria-label="t(NEXT[top.kind])" @click="stepItem(1)"><chevron-down :size="16" /></button></span>
      <button type="button" class="ctl" :title="stack.length > 1 ? t('ui.side_panel.back_label') : t('ui.side_panel.close_title')" :aria-label="stack.length > 1 ? t('ui.side_panel.back_label') : t('ui.side_panel.close')" @click="back()"><span><x :size="16" /></span></button>
    </div>
    <div class="side-body min-h-0 flex-1 overflow-auto p-4 text-[13px]">
      <TaskPanel v-if="top.kind === 'task' && pTask" />
      <RunnerPanel v-else-if="top.kind === 'runner' && pRunner" />
      <HostPanel v-else-if="top.kind === 'host' && pHost" />
      <StatePanel v-else-if="top.kind === 'state'" />
      <ConfirmPanel v-else-if="top.kind === 'confirm' && top.conf" />
      <AddTaskPanel v-else-if="top.kind === 'addTask'" />
      <EditRunnerPanel v-else-if="top.kind === 'editRunner' && pEdit" />
      <AddRunnerPanel v-else-if="top.kind === 'addRunner'" />
      <AlertPanel v-else-if="top.kind === 'alert' && pAlert" />
      <EventPanel v-else-if="top.kind === 'event' && pEvent" />
      <OpPanel v-else-if="top.kind === 'op' && pOp" />
      <FilesPanel v-else-if="top.kind === 'files'" :key="top.key.root" />
      <FilePanel v-else-if="top.kind === 'file'" :key="top.key.root + ':' + top.key.path" />
      <LegendPanel v-else-if="top.kind === 'legend'" />
    </div>
  </aside>
</template>
