<script setup lang="ts">
import { computed } from 'vue'
import DdMulti from '../components/DdMulti.vue'
import DdSelect from '../components/DdSelect.vue'
import EmptyBox from '../components/EmptyBox.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { isBad, kindLabel } from '../lib/words'

const ORDERS = [{ value: 'desc', get label () { return t('ui.events_tab.newest_first') } }, { value: 'asc', get label () { return t('ui.events_tab.oldest_first') } }]
const { d, eOrder, eRunner, eWhat, evRows, eventKindOptions, eventRunnerOptions, fleetState, go, idName, openFresh, pNav, top } = useFleet()
const evHosts = computed(() => [...new Set<string>((d.value?.events || []).filter(e => !e.runner && e.host).map(e => e.host))])
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf">
    <dd-multi v-model="eRunner" :options="eventRunnerOptions" :name="t('ui.events_tab.worker')" :title="t('ui.events_tab.worker')"></dd-multi>
    <dd-multi v-model="eWhat" :options="eventKindOptions" :name="t('ui.events_tab.kind')" :title="t('ui.events_tab.kind_title')"></dd-multi>
    <dd-select v-model="eOrder" :options="ORDERS" :title="t('ui.events_tab.order_title')"></dd-select>
    <span class="cmeta">{{ t('ui.events_tab.count', { count: evRows.length }) }}</span>
  </div>
  <div class="pbody"><div class="mx-auto max-w-[1240px] p-4 md:p-6">
  <empty-box v-if="!evRows.length && (d.events || []).length" icon="FilterX" :title="t('ui.events_tab.no_match_title')" :text="t('ui.events_tab.no_match_text')" :btn="t('ui.events_tab.clear_filters')" @act="eRunner = []; eWhat = []"></empty-box>
  <empty-box v-else-if="!evRows.length" icon="History" :title="t('ui.events_tab.empty_title')" :text="t('ui.events_tab.empty_text')" :btn="fleetState === 'running' ? '' : t('ui.events_tab.start_on_fleet')" @act="go('control')"></empty-box>
  <div v-if="evRows.length" class="evtbl">
  <!-- Invisible row that sets the column widths: the list draws only the visible rows, so every worker, machine and kind name in the history is stacked here -->
  <div class="lhead evsize" aria-hidden="true"><span>{{ t('ui.events_tab.time') }}</span><span><w-tag v-for="o in eventRunnerOptions" :key="o.value" :name="o.value"></w-tag><span v-for="h in evHosts" :key="h" class="evhost"><monitor :size="13"></monitor>{{ h }}</span></span><span><span v-for="o in eventKindOptions" :key="o.value" class="ktag sm">{{ tr(o.label) }}</span></span></div>
  <div class="lhead" aria-hidden="true"><span>{{ t('ui.events_tab.time') }}</span><span>{{ t('ui.events_tab.worker') }}</span><span>{{ t('ui.events_tab.kind') }}</span><span>{{ t('ui.events_tab.task_and_text') }}</span></div>
  <v-list v-if="evRows.length" tag="ol" :items="evRows" :item-key="e => e.n" :estimate="33" :sel="top?.kind === 'event' ? pNav.i : -1" class="evlist m-0 list-none p-0 hr text-[13px]"><template #default="{ item: e }">
    <li class="evrow rowbtn py-1.5" :class="{ sel: top && top.kind === 'event' && top.key === e }" tabindex="0" @click="openFresh({ kind: 'event', key: e })" @keydown.enter.self="openFresh({ kind: 'event', key: e })">
      <span class="tabular-nums muted">{{ fmt(e.at) }}</span>
      <span><w-tag v-if="e.runner" :name="e.runner"></w-tag><span v-else-if="e.host" class="evhost"><monitor :size="13"></monitor>{{ e.host }}</span></span>
      <span><span class="ktag sm" :class="{ bad: isBad(e.what) }">{{ kindLabel(e.what) }}</span></span>
      <span><button v-if="e.task" type="button" class="lnk mr-2" @click.stop="openFresh({ kind: 'task', key: e.task })">{{ idName(e.task) }}</button><span class="muted">{{ tr(e.text) }}</span></span>
    </li>
  </template></v-list>
  </div>
</div></div></div>
</template>
