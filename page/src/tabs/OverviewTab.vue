<script setup lang="ts">
import EmptyBox from '../components/EmptyBox.vue'
import HelpTip from '../components/HelpTip.vue'
import UiValue from '../components/UiValue.vue'
import I18nT from '../components/I18nT.vue'
import RunChip from '../components/RunChip.vue'
import SIc from '../components/SIc.vue'
import StChip from '../components/StChip.vue'
import TimeChart from '../components/TimeChart.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'
import { costSeries, trendSeries, usdTick } from '../lib/trend'
import { STATES as states } from '../lib/words'

const { uiItems, uiVal, activity, alerts, barStates, costAvg, costHelp, costHosts, costMeasured, costStages, costTip, denom, hosts, idName, locked, mixTitle, openFresh, pct, showStage, stageLabel, stageRows, t: counts, top, trend, usd } = useFleet()
// Task names wrap, so the lines depend on the width. Draw them in chunks, only the ones in view
const chunks = (ids: string[]) => Array.from({ length: Math.ceil(ids.length / 60) }, (_, i) => ids.slice(i * 60, i * 60 + 60))
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf"><span class="cmeta">{{ t('ui.overview_tab.done_of', { done: counts.done, total: denom }) }}</span><span class="cmeta">{{ t('ui.overview_tab.alert_count', { count: alerts.length }) }}</span></div>
  <div class="pbody"><div class="mx-auto grid max-w-[1240px] gap-6 p-4 md:p-6 main1100:grid-cols-[minmax(0,7fr)_minmax(0,5fr)]">
  <div class="grid content-start gap-6">
  <section>
    <h2 class="sec">{{ t('ui.overview_tab.progress') }}</h2>
    <div class="grid gap-5 main648:grid-cols-[minmax(0,1fr)_fit-content(53%)]">
    <div>
    <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <span class="text-[clamp(44px,calc((100vw-421px)*0.07),72px)] font-bold leading-none tabular-nums">{{ pct }}<span class="text-[0.45em]">%</span></span>
      <span class="whitespace-nowrap text-[16px]"><I18nT k="ui.overview_tab.done_of" :a="{ total: denom }"><template #done><b class="tabular-nums">{{ counts.done }}</b></template></I18nT></span>
    </div>
    <div class="mt-1 text-[13px] muted">
      <template v-if="counts.skipped">{{ t('ui.overview_tab.excluding_skipped', { count: counts.skipped }) }}</template>
    </div>
    <div class="mt-3 flex h-3 overflow-hidden rounded-sm bg-line" :title="mixTitle(counts)">
      <div v-for="s in barStates" :key="s.key" :style="{ width: (counts[s.key] / counts.all * 100) + '%', background: 'var(--color-' + s.tone + ')' }"></div>
    </div>
    <div v-xfade class="stboxes xf mt-4">
      <div v-for="s in states" :key="s.key" class="stbox" :class="{ sel: top && top.kind === 'state' && top.key === s.key, zero: !counts[s.key] }">
        <button type="button" class="stmain" :aria-label="t('ui.overview_tab.state_list', { state: s.label, count: counts[s.key] || 0 })" @click="openFresh({ kind: 'state', key: s.key })">
          <st-chip :s="s.key" plain></st-chip>
          <b class="stnum">{{ counts[s.key] || 0 }}</b>
        </button>
        <help-tip class="sthelp" :text="s.desc"></help-tip>
      </div>
    </div>
    </div>
    <!-- Workers: name and state only, in the same order as the cards on the Fleet tab. The column fits its content, up to 53% of the whole -->
    <div class="min-w-0">
      <h3 class="mb-1 text-[13px] font-bold muted">{{ t('ui.overview_tab.workers') }}</h3>
      <div v-if="!hosts.length" class="empty sm"><span class="empty-ic"><users :size="24"></users></span><h3>{{ t('ui.overview_tab.no_workers_title') }}</h3><p>{{ t('ui.overview_tab.no_workers_text') }}</p><button v-if="!locked" type="button" class="ctl" @click="openFresh({ kind: 'addRunner' })"><span><user-plus :size="16"></user-plus></span>{{ t('ui.overview_tab.add_worker') }}</button></div>
      <!-- One grid across the machine groups (worker tag | state). The state chips start at the same position on every row. On narrow screens it becomes horizontally scrolling cards -->
      <div v-if="hosts.length" v-xfade class="wlist xf">
        <div v-for="h in hosts" :key="h.name" class="wlg" :style="{ '--n': Math.max(1, h.runners.length) }">
          <div class="wlh"><monitor :size="14"></monitor><span class="truncate">{{ h.name }}</span></div>
          <div v-for="r in h.runners" :key="r.name" class="hrow wli" :class="{ sel: top && top.kind === 'runner' && top.key === r.name, 'opacity-60': r.released }">
            <button type="button" class="hmain wrow" @click="openFresh({ kind: 'runner', key: r.name })">
              <span class="min-w-0"><w-tag :name="r.name"></w-tag></span><span class="min-w-0"><run-chip :r="r"></run-chip></span>
            </button>
          </div>
        </div>
      </div>
    </div>
    </div>
    <!-- Task count by state over time: stacked areas. From the bottom: done, running, paused, blocked, stopped, not started -->
    <div class="mt-5">
      <h3 class="mb-1 text-[13px] font-bold muted">{{ t('ui.overview_tab.trend') }}</h3>
      <div v-if="activity" class="tc-key mb-2"><span v-for="sr in trendSeries.slice().reverse()" :key="sr.key"><i :style="{ background: sr.color }"></i>{{ tr(sr.label) }}</span></div>
      <empty-box v-if="!activity" sm icon="ChartArea" :title="t('ui.overview_tab.trend_empty_title')" :text="t('ui.overview_tab.trend_empty_text')"></empty-box>
      <time-chart v-else :series="trendSeries" :points="trend.states" stacked integer :height="150" :label="t('ui.overview_tab.trend')"></time-chart>
    </div>
  </section>
  <!-- Cost: total, per completed task, and breakdown by machine, worker and stage -->
  <!-- Optional items for the overview, as cards -->
  <section v-if="uiItems.overview.length" id="ui-items">
    <h2 class="sec">{{ t('ui.overview_tab.items') }}</h2>
    <div class="uicards"><div v-for="it in uiItems.overview" :key="it.id" class="uicard" :data-item="it.id"><span class="uic-l">{{ it.label }}</span><span class="uic-v"><ui-value :item="it" :value="uiVal(it)"></ui-value></span></div></div>
  </section>
  <section>
    <h2 class="sec flex items-center gap-1">{{ t('ui.overview_tab.cost') }}<help-tip :text="tr(costHelp)"></help-tip></h2>
    <empty-box v-if="!costMeasured" sm icon="Coins" :title="t('ui.overview_tab.cost_empty_title')" :text="t('ui.overview_tab.cost_empty_text')"></empty-box>
    <div v-else class="grid gap-5 main648:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <div>
        <div class="text-[clamp(28px,calc((100vw-421px)*0.04),40px)] font-bold leading-none tabular-nums">{{ usd(counts.cost_usd || 0) }}</div>
        <div class="mt-1 text-[13px] muted">{{ t('ui.overview_tab.total') }}</div>
        <div class="mt-3 text-[16px] font-bold tabular-nums">{{ tr(costAvg.value) }}</div>
        <div class="text-[13px] muted">{{ tr(costAvg.note) }}</div>
      </div>
      <div>
        <h4 class="csub">{{ t('ui.overview_tab.by_worker') }}</h4>
        <div v-xfade class="cgrid xf">
          <template v-for="h in costHosts" :key="h.name">
            <button type="button" class="cbr font-bold" :title="t('ui.overview_tab.cost_tip_machine', { tip: tr(costTip(h)) })" @click="openFresh({ kind: 'host', key: h.name })">
              <span class="flex items-center gap-1"><span class="muted"><monitor :size="14"></monitor></span>{{ h.name }}</span>
              <span class="cbg"><span :style="{ width: h.w + '%' }"></span></span>
              <span class="text-right tabular-nums">{{ usd(h.cost) }}</span>
            </button>
            <button v-for="r in h.runners" :key="r.name" type="button" class="cbr text-[13px]" :class="{ 'opacity-60': r.released }" :title="r.unmeasured ? t('ui.overview_tab.cost_tip_unmeasured') : t('ui.overview_tab.cost_tip_worker', { tip: tr(costTip(r)) })" @click="openFresh({ kind: 'runner', key: r.name })">
              <span class="pl-5"><w-tag :name="r.name"></w-tag></span>
              <span class="cbg"><span v-if="!r.unmeasured" :style="{ width: r.w + '%' }"></span></span>
              <span class="text-right tabular-nums" :class="{ muted: r.unmeasured }">{{ r.unmeasured ? t('ui.overview_tab.not_measured') : usd(r.cost) }}</span>
            </button>
          </template>
        </div>
        <template v-if="costStages.length > 1">
          <h4 class="csub csep">{{ t('ui.overview_tab.by_stage') }}</h4>
          <div v-xfade class="cgrid xf">
            <button v-for="g in costStages" :key="g.name" type="button" class="cbr text-[13px]" :title="t('ui.overview_tab.cost_tip_stage', { tip: tr(costTip(g)) })" @click="showStage(g.name)">
              <span>{{ tr(g.label) }}</span>
              <span class="cbg"><span :style="{ width: g.w + '%' }"></span></span>
              <span class="text-right tabular-nums">{{ usd(g.cost) }}</span>
            </button>
          </div>
        </template>
      </div>
    </div>
    <!-- Total cost over time: one line. The breakdown by machine is shown in the pointer tooltip -->
    <div v-if="costMeasured" class="mt-5">
      <h3 class="mb-1 text-[13px] font-bold muted">{{ t('ui.overview_tab.cost_trend_usd') }}</h3>
      <time-chart :series="costSeries" :points="trend.cost" :fmt-val="usd" :fmt-tick="usdTick" :height="110" :extra="trend.costBy" :label="t('ui.overview_tab.cost_trend')"></time-chart>
    </div>
  </section>
  </div>
  <div class="grid content-start gap-6">
    <section v-if="stageRows.length > 1">
      <h2 class="sec">{{ t('ui.overview_tab.stage_progress') }}</h2>
      <div class="hr">
        <div v-for="(g, i) in stageRows" :key="g.name" class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 py-2">
          <b>{{ t('ui.overview_tab.stage', { number: i + 1, name: tr(stageLabel(g.name)) }) }}</b>
          <span class="chip" :class="g.done === g.denom ? 't-done' : 't-running'" :title="mixTitle(g)"><s-ic v-if="g.done === g.denom" n="CircleCheck"></s-ic>{{ t('ui.overview_tab.stage_done', { done: g.done, total: g.denom }) }}</span>
          <div class="col-span-2 flex h-2 overflow-hidden rounded-sm bg-line" :title="mixTitle(g)">
            <div v-for="s in barStates" :key="s.key" :style="{ width: (g[s.key] / g.all * 100) + '%', background: 'var(--color-' + s.tone + ')' }"></div>
          </div>
        </div>
      </div>
    </section>
    <section>
      <h2 id="alerts-sec" class="sec">{{ t('ui.overview_tab.alerts') }}</h2>
      <empty-box v-if="!alerts.length" sm ok icon="CircleCheck" :title="t('ui.overview_tab.alerts_empty_title')" :text="t('ui.overview_tab.alerts_empty_text')"></empty-box>
      <div class="hr">
        <div v-for="(a, i) in alerts" :key="a.key" class="rowbtn flex items-start gap-2 px-1 py-2" :class="{ sel: top && top.kind === 'alert' && top.key === a.key }" tabindex="0" @click="openFresh({ kind: 'alert', key: a.key })" @keydown.enter.self="openFresh({ kind: 'alert', key: a.key })">
          <span class="mt-0.5 shrink-0 text-accent"><triangle-alert :size="16"></triangle-alert></span>
          <div class="min-w-0">
            <b>{{ tr(a.title) }}</b>
            <div class="text-[13px] muted" :title="tr(a.tip)">{{ tr(a.text) }}</div>
            <v-list v-if="a.tasks" :items="chunks(a.tasks)" :item-key="c => c[0]" :estimate="400" class="mt-1 text-[13px]"><template #default="{ item: c }"><div class="flex flex-wrap gap-x-3">
              <button v-for="id in c" :key="id" type="button" class="lnk" @click.stop="openFresh({ kind: 'task', key: id })">{{ idName(id) }}</button>
            </div></template></v-list>
            <div v-if="a.runners" class="mt-1 flex flex-wrap gap-x-3 text-[13px]">
              <w-tag v-for="n in a.runners" :key="n" as="button" :name="n" @click.stop="openFresh({ kind: 'runner', key: n })"></w-tag>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</div></div></div>
</template>
