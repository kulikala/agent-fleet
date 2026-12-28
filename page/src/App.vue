<script setup lang="ts">
// The page frame: the top bar (title, Fleet state, attention count, tabs, legend and run switcher), the tab content and the side panel
import { computed, nextTick, onBeforeUnmount, onMounted, watch } from 'vue'
import { useFleet } from './fleet'
import { fmt } from './lib/format'
import { t, tr } from './lib/i18n'
import { extraTabs } from './lib/tabs'
import EmptyBox from './components/EmptyBox.vue'
import FleetStatus from './components/FleetStatus.vue'
import { conn } from './lib/send'
import SidePanel from './SidePanel.vue'
import ControlTab from './tabs/ControlTab.vue'
import EventsTab from './tabs/EventsTab.vue'
import ExtraTab from './tabs/ExtraTab.vue'
import JobTab from './tabs/JobTab.vue'
import OpsTab from './tabs/OpsTab.vue'
import OverviewTab from './tabs/OverviewTab.vue'
import SettingsTab from './tabs/SettingsTab.vue'
import TasksTab from './tabs/TasksTab.vue'

const { askingOps, confirmDiscard, cur, d, drafts, go, locked, onKey, openFresh, openOps, pick, sendAll, setOptions, sets, stack, stickyHeads, switchTab, tabs, shownTab: tab, toast, top } = useFleet()
const extra = computed(() => extraTabs(d.value).find(b => b.id === tab.value))
// A tab row too wide for the screen scrolls: keep the selected tab in view
watch(() => [tab.value, tabs.value.length, !!d.value], () => nextTick(() => document.getElementById('tab-' + tab.value)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })), { immediate: true })
const toggleLegend = () => { if (top.value?.kind === 'legend') stack.value = []; else openFresh({ kind: 'legend' }) }
onMounted(() => {
  addEventListener('keydown', onKey)
  document.addEventListener('scroll', stickyHeads, true)
  addEventListener('resize', stickyHeads)
})
onBeforeUnmount(() => {
  removeEventListener('keydown', onKey)
  document.removeEventListener('scroll', stickyHeads, true)
  removeEventListener('resize', stickyHeads)
})
</script>

<template>
  <div v-if="!d" class="p-6">
    <EmptyBox v-if="conn.stale" icon="TriangleAlert" :title="t('ui.app.load_failed_title')" :text="t('ui.app.load_failed_text')" />
    <EmptyBox v-else-if="sets.length" icon="LoaderCircle" :title="t('ui.app.loading_title')" :text="t('ui.app.loading_text', { name: tr(setOptions[cur]?.label) })" />
    <EmptyBox v-else icon="LayoutDashboard" :title="t('ui.app.no_runs_title')" :text="t('ui.app.no_runs_text')" />
    <label v-if="sets.length > 1" class="mx-auto flex w-fit items-center gap-2 text-[13px]">{{ t('ui.app.run_to_show') }}<select class="ctl" :value="cur" @change="pick(+($event.target as HTMLSelectElement).value)"><option v-for="o in setOptions" :key="o.value" :value="o.value">{{ tr(o.label) }}</option></select></label>
  </div>
  <div v-else class="flex h-full flex-col">
    <!-- Top bar: title, tabs and action buttons -->
    <header class="topbar">
      <h1 class="ttl" :title="d.job.title || d.job.name"><span class="ttxt">{{ d.job.title || d.job.name }}</span><span class="mstat"><FleetStatus /></span><span class="upd">{{ t('ui.app.updated', { time: fmt(d.generated) }) }}</span></h1>
      <div v-xfade class="tabs xf" role="tablist" :aria-label="t('ui.app.views')">
        <button v-for="b in tabs" :key="b.id" type="button" role="tab" class="tab" :id="'tab-' + b.id" aria-controls="main" :aria-selected="tab === b.id" :tabindex="tab === b.id ? 0 : -1" @click="go(b.id)" @keydown.right.prevent="switchTab(1)" @keydown.left.prevent="switchTab(-1)"><span class="tl">{{ b.label }}</span><span class="ts">{{ b.short || b.label }}</span><span v-if="b.id === 'ops' && openOps.length" class="tcnt" :title="t('ui.app.open_requests', { count: openOps.length })">{{ openOps.length }}</span></button>
      </div>
      <div class="tools">
        <button type="button" class="tbtn" :aria-expanded="!!top && top.kind === 'legend'" aria-controls="sidepanel" :aria-label="t('ui.app.legend')" :title="t('ui.app.legend')" @click="toggleLegend"><span><info :size="16" /></span><span class="lbl">{{ t('ui.app.legend') }}</span></button>
        <span class="dstat"><FleetStatus /></span>
        <span class="upd tupd" :title="t('ui.app.generated_title')">{{ t('ui.app.updated', { time: fmt(d.generated) }) }}</span>
        <!-- The run shown, and the way to another run of the page; it keeps its place when the page has one run -->
        <label class="vsw"><span class="vbox"><select id="run-menu" class="vsel" :value="cur" :aria-label="t('ui.app.run_to_show')" :title="t('ui.app.switch')" @change="pick(+($event.target as HTMLSelectElement).value)">
          <option v-for="o in setOptions" :key="o.value" :value="o.value">{{ tr(o.label) }}</option>
        </select><span class="vshow" aria-hidden="true"><span class="min-w-0 truncate">{{ tr(setOptions[cur]?.short || setOptions[cur]?.label) }}</span><span><chevron-down :size="16" /></span></span></span></label>
      </div>
    </header>
    <!-- Page-wide notices: updates cannot be received, or someone other than the owner opened the page -->
    <p v-if="conn.readError" class="notice bad" role="status"><triangle-alert :size="16" />{{ t('ui.app.read_error') }}</p>
    <p v-else-if="conn.stale" class="notice bad" role="status"><triangle-alert :size="16" />{{ t('ui.app.stale', { time: fmt(d.generated) }) }}</p>
    <p v-else-if="conn.mode !== 'wait' && conn.role !== 'owner'" class="notice" role="status"><info :size="16" />{{ conn.role === 'commenter' ? t('ui.app.commenter') : t('ui.app.viewer') }}</p>

    <div class="flex min-h-0 flex-1">
      <main class="main" id="main" role="tabpanel" :aria-labelledby="'tab-' + tab">
        <OverviewTab v-if="tab === 'overview'" />
        <TasksTab v-else-if="tab === 'tasks'" />
        <ControlTab v-else-if="tab === 'control'" />
        <JobTab v-else-if="tab === 'job'" />
        <EventsTab v-else-if="tab === 'events'" />
        <OpsTab v-else-if="tab === 'ops'" />
        <SettingsTab v-else-if="tab === 'prefs'" />
        <ExtraTab v-else-if="extra" :key="extra.id" :tab="extra" />
      </main>
      <SidePanel v-if="top" />
    </div>
    <!-- The session cannot go on with a request until the owner answers it -->
    <div v-if="askingOps.length" class="askbar" role="region" :aria-label="t('ui.app.asking', { count: askingOps.length })">
      <span class="font-bold tabular-nums" role="status">{{ t('ui.app.asking', { count: askingOps.length }) }}</span>
      <span class="ask-q">{{ tr(askingOps[0].asking) }}</span>
      <button type="button" class="lnk" @click="openFresh({ kind: 'op', key: askingOps[0].id })">{{ t('ui.app.asking_show') }}</button>
    </div>
    <!-- Changes held until they are sent together -->
    <div v-if="drafts.length" class="drafts" role="region" :aria-label="t('ui.app.drafts', { count: drafts.length })">
      <span class="font-bold tabular-nums" role="status">{{ t('ui.app.drafts', { count: drafts.length }) }}</span>
      <button v-if="tab !== 'ops'" type="button" class="lnk" @click="go('ops')">{{ t('ui.app.drafts_show') }}</button>
      <span class="dsp"></span>
      <button type="button" class="ctl" @click="confirmDiscard()">{{ t('ui.app.drafts_discard') }}</button>
      <button v-if="!locked" type="button" class="ctl primary" @click="sendAll()"><span><send :size="16" /></span>{{ t('ui.app.drafts_send') }}</button>
    </div>
    <div class="toast" role="status" aria-live="polite"><span v-if="toast" class="toast-in">{{ tr(toast) }}</span></div>
  </div>
</template>
