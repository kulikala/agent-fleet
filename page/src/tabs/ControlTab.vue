<script setup lang="ts">
import CapSelect from '../components/CapSelect.vue'
import I18nT from '../components/I18nT.vue'
import MoreMenu from '../components/MoreMenu.vue'
import PendMark from '../components/PendMark.vue'
import RangeNum from '../components/RangeNum.vue'
import RunChip from '../components/RunChip.vue'
import SIc from '../components/SIc.vue'
import StChip from '../components/StChip.vue'
import UsageNote from '../components/UsageNote.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { useLevel, useTip, windows } from '../lib/caps'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'

const { usageOf, fleetMark, fleetPhase, runPhase, activeRunners, closed, lockReason, locked, concMax, confirmFleetStop, fleetMenu, isOn, openOps, markOf, runnerView, confirmRunnerStop, controlRunners, engIcon, engineLabel, fleetMeta, fleetState, hosts, idName, openFresh, runnerMenu, runnerTasks, setAlive, setConcurrency, setRun, showRunnerTasks, startReason, stateCounts, t: counts, top } = useFleet()
</script>

<template>
        <div class="pane">
          <div v-if="!locked" v-xfade class="cbar xf"><span class="csp"></span><button type="button" class="ctl" :title="t('ui.control_tab.add_worker')" @click="openFresh({ kind: 'addRunner' })"><span><user-plus :size="16"></user-plus></span>{{ t('ui.control_tab.add_worker') }}</button></div>
          <div class="pbody"><div class="mx-auto max-w-[1240px] p-4 md:p-6">
            <section class="fleet-hero">
              <div class="min-w-0">
                <div class="text-[13px] font-bold muted">{{ t('ui.control_tab.state') }}</div>
                <div class="fleet-state" :class="fleetMeta.tone"><s-ic :n="fleetMeta.ic" big></s-ic>{{ tr(fleetMeta.label) }}</div>
                <div v-if="fleetMark?.key === 'applied' || openOps.some(o => o.kind === 'fleet.start' || o.kind === 'fleet.stop' || o.kind === 'fleet.close')" class="mt-1"><pend-mark :m="fleetMark"></pend-mark></div>
                <div v-xfade class="hline xf mt-1 text-[13px] muted tabular-nums">{{ t('ui.control_tab.summary', { alive: activeRunners.filter(r => r.alive).length, active: activeRunners.length, running: counts.running || 0 }) }}</div>
              </div>
              <div v-if="!locked" class="flex flex-wrap items-center gap-2">
                <button v-if="fleetPhase === 'starting'" type="button" class="ctl primary big off" aria-disabled="true" :title="t('ui.control_tab.fleet_starting_title')"><span><loader-circle class="pend-spin" :size="20"></loader-circle></span>{{ t('ui.control_tab.starting') }}</button>
                <button v-else-if="fleetPhase === 'stopping'" type="button" class="ctl big off" aria-disabled="true" :title="t('ui.control_tab.fleet_stopping_title')"><span><loader-circle class="pend-spin" :size="20"></loader-circle></span>{{ t('ui.control_tab.stopping') }}</button>
                <button v-else-if="activeRunners.some(r => isOn(runnerView(r)))" type="button" class="ctl danger big" :title="t('ui.control_tab.fleet_stop_title')" @click="confirmFleetStop()"><span><circle-stop :size="20"></circle-stop></span>{{ t('ui.control_tab.fleet_stop') }}</button>
                <button v-else type="button" class="ctl primary big" :class="{ off: !!startReason }" :aria-disabled="!!startReason" :title="startReason ? tr(startReason) : t('ui.control_tab.fleet_start_title')" @click="startReason ? null : setRun(false)"><span><play :size="20"></play></span>{{ t('ui.control_tab.fleet_start') }}</button>
                <more-menu :items="fleetMenu" :label="t('ui.control_tab.fleet_more')"></more-menu>
              </div>
            </section>
<div v-if="closed" class="banner mt-6"><span><circle-minus :size="16"></circle-minus></span><span>{{ t('ui.control_tab.closed') }}</span></div>
<template v-if="!controlRunners.length"><div class="empty"><span class="empty-ic"><users :size="40"></users></span><h3>{{ t('ui.control_tab.no_workers_title') }}</h3><p>{{ t('ui.control_tab.no_workers_text') }}</p><button v-if="!locked" type="button" class="ctl primary big" @click="openFresh({ kind: 'addRunner' })"><span><user-plus :size="18"></user-plus></span>{{ t('ui.control_tab.add_worker') }}</button></div></template>
            <template v-else>
            <div class="mt-8"></div>
          <div v-for="h in hosts" :key="h.name" class="mb-8">
            <h2 class="sec flex flex-wrap items-baseline gap-x-3"><span class="flex items-center gap-2"><span><monitor :size="18"></monitor></span>{{ h.name }}</span><span v-xfade class="hstats xf"><span><I18nT k="ui.control_tab.host_alive"><template #value><b>{{ t('ui.control_tab.ratio', { alive: h.alive, active: h.active }) }}</b></template></I18nT></span><span><I18nT k="ui.control_tab.host_running"><template #value><b>{{ h.running }}</b></template></I18nT></span><span><I18nT k="ui.control_tab.host_done"><template #value><b>{{ h.done }}</b></template></I18nT></span><span v-if="h.pinnedLeft"><I18nT k="ui.control_tab.host_pinned"><template #value><b>{{ h.pinnedLeft }}</b></template></I18nT></span></span></h2>
            <!-- Worker cards: name, state and usage of the windows come first, the rest is small below. Clicking opens the details in the side panel -->
            <div v-xfade class="wcards xf">
              <div v-for="r in h.runners" :key="r.name" class="wcard" role="button" tabindex="0" :inert="!!r._pending" :aria-label="t('ui.control_tab.worker_details', { name: r.name })" :class="{ sel: top && top.kind === 'runner' && top.key === r.name, rel: r.released }" @click="openFresh({ kind: 'runner', key: r.name })" @keydown.enter.self="openFresh({ kind: 'runner', key: r.name })">
                <span class="wtop"><w-tag big :name="r.name"></w-tag><span class="flex shrink-0 items-center gap-1"><run-chip :r="r"></run-chip></span></span>
                <span v-if="r.released" class="wuse" aria-hidden="true"></span>
                <span v-else class="wuse" :class="{ stale: usageOf(r).old }">
                  <span v-for="w in windows(r)" :key="w.label" class="wwin" :class="{ 'w-old': usageOf(r).oldWin[w.key] }">
                    <span class="text-[12px] muted">{{ tr(w.label) }}</span>
                    <span class="wpct tabular-nums" :class="'l-' + useLevel(w)" :title="useTip(w)"><template v-if="w.pct == null"><span class="text-[18px] font-normal muted">{{ usageOf(r).key === 'reading' ? t('ui.control_tab.usage_reading') : t('ui.control_tab.usage_none') }}</span></template><template v-else>{{ w.pct }}<small>%</small></template></span>
                    <span class="ub" :class="{ none: w.pct == null }"><i v-if="w.pct != null" :class="'l-' + useLevel(w)" :style="{ width: Math.min(100, w.pct) + '%' }"></i><b v-if="w.cap != null" :style="{ left: 'calc(' + Math.min(100, w.cap) + '% - 1px)' }"></b></span>
                    <span class="ukv"><span>{{ t('ui.control_tab.cap_label') }}</span><b class="tabular-nums">{{ w.cap != null ? t('ui.common.percent', { value: w.cap }) : t('ui.cap.none') }}</b></span>
                    <span class="ukv wrst"><span>{{ t('ui.control_tab.reset_label') }}</span><b class="tabular-nums">{{ w.resets ? fmt(w.resets) : '—' }}</b></span>
                  </span>
                </span>
                <!-- The request progress mark would crowd the name if it sat on the name row, so it leads the usage-reading row (the card height stays the same) -->
                <span v-if="markOf(r.name) || !r.released" class="wnote"><pend-mark v-if="markOf(r.name)" :m="markOf(r.name)"></pend-mark><usage-note v-if="!r.released" :r="r"></usage-note></span>
                <span v-else class="wnote" aria-hidden="true"></span>
                <span class="wrun">
                  <template v-for="x in runnerTasks(r.name, 'running').slice(0, 2)" :key="x.id"><button type="button" class="wrun-i" :title="idName(x.id)" @click.stop="openFresh({ kind: 'task', key: x.id })"><st-chip :s="x.state"></st-chip><span class="cut">{{ idName(x.id) }}</span></button></template>
                  <span v-if="runnerTasks(r.name, 'running').length > 2" class="text-[12px] muted">{{ t('ui.control_tab.more_tasks', { count: runnerTasks(r.name, 'running').length - 2 }) }}</span>
                  <span v-if="!runnerTasks(r.name, 'running').length" class="text-[13px] muted">{{ t('ui.control_tab.no_running') }}</span>
                </span>
                <span class="wfoot">
                  <span class="wcnts"><button v-for="c in stateCounts(r.name)" :key="c.key" type="button" class="wcnt" :class="'t-' + c.key" :title="t('ui.control_tab.show_state_tasks', { state: tr(c.label) })" @click.stop="showRunnerTasks(r.name, c.key)"><s-ic v-if="c.ic" :n="c.ic"></s-ic>{{ tr(c.label) }} <b>{{ c.n }}</b></button><span v-if="!stateCounts(r.name).length" class="text-[13px] muted">{{ t('ui.control_tab.no_assigned') }}</span></span>
                  <span class="text-[12px] muted"><span class="eng"><component :is="engIcon(r)" :size="14" class="shrink-0"></component><span class="cut" :title="tr(engineLabel(r))">{{ tr(engineLabel(r)) }}</span></span></span>
                </span>
              </div>
            </div>
          </div>
            <h2 id="runner-table" class="sec mt-2">{{ t('ui.control_tab.worker_list') }}</h2>
            <div v-xfade class="tframe xf">
              <table class="tbl even">
                <thead>
                  <tr>
                    <th>{{ t('ui.control_tab.col_worker') }}</th>
                    <th>{{ t('ui.control_tab.state') }}</th>
                    <th>{{ t('ui.control_tab.col_machine') }}</th>
                    <th>{{ t('ui.control_tab.col_engine') }}</th>
                    <th>{{ t('ui.control_tab.col_activity') }}</th>
                    <th :title="t('ui.control_tab.concurrency_title')">{{ t('ui.control_tab.col_concurrency') }}</th>
                    <th :title="t('ui.control_tab.cap_five_hour_title')">{{ t('ui.control_tab.col_cap_five_hour') }}</th>
                    <th :title="t('ui.control_tab.cap_seven_day_title')">{{ t('ui.control_tab.col_cap_seven_day') }}</th>
                    <th class="w-10"><span class="sr-only">{{ t('ui.control_tab.col_more') }}</span></th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="r in controlRunners" :key="r.name" :id="'row-' + r.name" :class="{ 'opacity-60': r.released || r._pending }" :inert="!!r._pending">
                    <td><w-tag as="button" :name="r.name" @click="openFresh({ kind: 'runner', key: r.name })"></w-tag></td>
                    <td class="whitespace-nowrap"><run-chip :r="r"></run-chip> <pend-mark :m="markOf(r.name)"></pend-mark></td>
                    <td class="whitespace-nowrap">{{ r.host }}</td>
                    <td class="max-w-[16em]"><span class="eng"><component :is="engIcon(r)" :size="14" class="shrink-0"></component><span class="cut" :title="tr(engineLabel(r))">{{ tr(engineLabel(r)) }}</span></span></td>
                    <td class="whitespace-nowrap">
                      <span v-if="locked" class="muted">—</span>
                      <button v-else-if="runPhase(r) === 'starting' || runPhase(r) === 'stopping'" type="button" class="ctl" disabled :title="runPhase(r) === 'starting' ? t('ui.control_tab.start_sent') : t('ui.control_tab.stop_sent')"><span><loader-circle class="pend-spin" :size="16"></loader-circle></span>{{ runPhase(r) === 'starting' ? t('ui.control_tab.starting') : t('ui.control_tab.stopping') }}</button>
                      <button v-else-if="isOn(runnerView(r)) && !runnerView(r).released" type="button" class="ctl" :title="t('ui.control_tab.worker_stop_title')" @click="confirmRunnerStop(r)"><span><circle-stop :size="16"></circle-stop></span>{{ t('ui.control_tab.worker_stop') }}</button>
                      <button v-else type="button" class="ctl" :disabled="runnerView(r).released" :title="runnerView(r).released ? t('ui.control_tab.worker_start_retired') : t('ui.control_tab.worker_start_title')" @click="setAlive(r, true)"><span><play :size="16"></play></span>{{ t('ui.control_tab.worker_start') }}</button>
                    </td>
                    <td><range-num :value="runnerView(r).concurrency" :min="1" :max="concMax(r)" :disabled="runnerView(r).released || locked" :label="t('ui.control_tab.concurrency_of', { name: r.name })" :title="locked ? tr(lockReason) : runnerView(r).released ? t('ui.control_tab.retired_locked') : t('ui.control_tab.concurrency_range', { max: concMax(r) })" @commit="v => setConcurrency(r, v)"></range-num></td>
                    <td><cap-select :r="r" w="five_hour"></cap-select></td>
                    <td><cap-select :r="r" w="seven_day"></cap-select></td>
                     <td class="text-right"><more-menu v-if="!locked" :items="runnerMenu(r)" :label="t('ui.control_tab.more_for', { name: r.name })"></more-menu></td>
                  </tr>
                </tbody>
              </table>
            </div>
            </template>
          </div></div>
        </div>
</template>
