<script setup lang="ts">
import { computed } from 'vue'
import DdMulti from '../components/DdMulti.vue'
import EmptyBox from '../components/EmptyBox.vue'
import VList from '../components/VList.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'
import TaskRow from './TaskRow.vue'

const { cols, uiItems, fHost, fRunner, fStage, fState, hostOptions, locked, d, openFresh, q, rows, runnerOptions, stageNames, stageOptions, stateOptions, taskWidths, top } = useFleet()
const selAt = computed(() => top.value?.kind === 'task' ? rows.value.findIndex(x => x.id === top.value.key) : -1)
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf">
    <dd-multi v-model="fState" :options="stateOptions" :name="t('ui.tasks_tab.state')" :title="t('ui.tasks_tab.state')"></dd-multi>
    <dd-multi v-if="stageNames.length > 1" v-model="fStage" :options="stageOptions" :name="t('ui.tasks_tab.stage')" :title="t('ui.tasks_tab.stage')"></dd-multi>
    <dd-multi v-model="fHost" :options="hostOptions" :name="t('ui.tasks_tab.machine')" :title="t('ui.tasks_tab.machine_filter_title')"></dd-multi>
    <dd-multi v-model="fRunner" :options="runnerOptions" :name="t('ui.tasks_tab.worker')" :title="t('ui.tasks_tab.worker_filter_title')"></dd-multi>
    <input id="f-q" v-model="q" type="search" class="ctl cq" :placeholder="t('ui.tasks_tab.search')" @keydown.esc.stop="q = ''">
    <span class="cmeta">{{ t('ui.tasks_tab.count', { shown: rows.length, total: d.tasks.length }) }}</span>
    <span class="csp"></span>
    <button v-if="!locked" type="button" class="ctl" :title="t('ui.tasks_tab.add_title')" @click="openFresh({ kind: 'addTask' })"><span><list-plus :size="16"></list-plus></span><span class="lbl">{{ t('ui.tasks_tab.add') }}</span></button>
  </div>
  <div class="pbody"><div class="p-4 md:p-6">
  <div v-xfade class="tframe xf">
    <table class="tbl even grp">
      <thead>
        <tr class="grow">
          <th :colspan="stageNames.length > 1 ? 3 : 2" class="ping">{{ t('ui.tasks_tab.group_task') }}</th>
          <th v-if="cols.length" :colspan="cols.length" class="gsep">{{ t('ui.tasks_tab.group_fields') }}</th>
          <th :colspan="9 + uiItems.task.length" class="gsep">{{ t('ui.tasks_tab.group_run') }}</th>
        </tr>
        <tr>
          <th class="pin0">{{ t('ui.tasks_tab.state') }}</th>
          <th class="pin1">{{ t('ui.tasks_tab.id') }}</th>
          <th v-if="stageNames.length > 1">{{ t('ui.tasks_tab.stage') }}</th>
          <th v-for="(c, i) in cols" :key="c.key" :class="{ gsep: i === 0 }">{{ tr(c.label) }}</th>
          <th class="gsep" :title="t('ui.tasks_tab.priority_title')"><span class="hed">{{ t('ui.tasks_tab.priority') }}<pencil v-if="!locked" :size="11" aria-hidden="true"></pencil></span></th>
          <th><span class="hed">{{ t('ui.tasks_tab.worker') }}<pencil v-if="!locked" :size="11" aria-hidden="true"></pencil></span></th>
          <th :title="t('ui.tasks_tab.machine_title')">{{ t('ui.tasks_tab.machine') }}</th>
          <th :title="t('ui.tasks_tab.step_title')">{{ t('ui.tasks_tab.step') }}</th>
          <th>{{ t('ui.tasks_tab.started') }}</th>
          <th>{{ t('ui.tasks_tab.finished') }}</th>
          <th class="text-right">{{ t('ui.tasks_tab.cost') }}</th>
          <th class="text-right" :title="t('ui.tasks_tab.questions_title')">{{ t('ui.tasks_tab.questions') }}</th>
          <th v-for="it in uiItems.task" :key="it.id" :data-item="it.id" :class="{ 'text-right': it.format === 'number' || it.format === 'percent' }">{{ it.label }}</th>
          <th><span class="sr-only">{{ t('ui.tasks_tab.more') }}</span></th>
        </tr>
      </thead>
      <v-list tag="tbody" :items="rows" :item-key="x => x.id" :sel="selAt"><template #default="{ item }"><task-row :x="item"></task-row></template></v-list>
      <tbody v-if="!rows.length">
        <tr v-if="!rows.length"><td :colspan="20 + uiItems.task.length" class="!h-auto !whitespace-normal"><empty-box sm icon="FilterX" :title="d.tasks.length ? t('ui.tasks_tab.no_match_title') : t('ui.tasks_tab.empty_title')" :text="d.tasks.length ? t('ui.tasks_tab.no_match_text') : t('ui.tasks_tab.empty_text')" :btn="d.tasks.length ? t('ui.tasks_tab.clear_filters') : ''" @act="fState = []; fStage = []; fHost = []; fRunner = []; q = ''"></empty-box></td></tr>
      </tbody>
      <tbody class="sizer" aria-hidden="true" inert><task-row v-for="x in taskWidths" :key="x.id" :x="x" sizer></task-row></tbody>
    </table>
  </div>
</div></div>
</div>
</template>
