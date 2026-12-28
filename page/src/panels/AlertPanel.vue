<script setup lang="ts">
import CapSelect from '../components/CapSelect.vue'
import CommentBox from '../components/CommentBox.vue'
import DdSelect from '../components/DdSelect.vue'
import PendMark from '../components/PendMark.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { isBad, kindLabel } from '../lib/words'

const { ago, alertTarget, busyOf, markOf, runPhase, canPin, canRetry, locked, commentsOf, confirmRetry, confirmSkip, idName, pAlert, pAlertInfo, pinKey, pinOptions, politeIssue, push, resumeText, resolveAlert, runnerBy, setAlive, setPin, setRun, startReason, fleetPhase } = useFleet()
</script>

<template>
<div class="ev-fix ev-fix1">
  <span class="ev-c1"><span class="ktag bad">{{ tr(pAlert.kind) }}</span></span>
  <span class="ev-c2 tabular-nums muted">{{ pAlertInfo.since ? t('ui.alert_panel.since', { time: fmt(pAlertInfo.since), ago: ago(pAlertInfo.since) }) : t('ui.alert_panel.since_unknown') }}</span>
</div>
<p class="m-0 mt-2"><b>{{ tr(pAlert.title) }}</b></p>
<p class="ev-desc">{{ tr(pAlert.text) }}</p>
<h3 class="sec aux">{{ t('ui.alert_panel.section') }}</h3>
<v-list v-if="['failed', 'stale', 'paused', 'pin'].includes(pAlert.type)" :items="pAlertInfo.taskObjs" :item-key="x => x.id" :estimate="110" class="hr"><template #default="{ item: x }">
  <div class="ablock">
    <span class="flex flex-wrap items-center gap-2"><button type="button" class="lnk min-w-0 self-start text-left" @click="push({ kind: 'task', key: x.id })">{{ tr(idName(x.id)) }}</button><pend-mark :m="markOf(x.id)"></pend-mark></span>
    <div v-if="pAlert.type === 'failed' && !locked" class="afield">
      <span class="alb">{{ t('ui.alert_panel.action') }}</span>
      <div class="actl"><button type="button" class="ctl" :disabled="busyOf('task.retry', x.id)" :title="t('ui.alert_panel.retry_title')" @click="confirmRetry(x)"><span><rotate-ccw :size="14"></rotate-ccw></span>{{ t('ui.alert_panel.retry') }}</button><button type="button" class="ctl" :disabled="busyOf('task.skip', x.id)" :title="t('ui.alert_panel.skip_title')" @click="confirmSkip(x)"><span><ban :size="14"></ban></span>{{ t('ui.alert_panel.skip') }}</button></div>
    </div>
    <template v-else-if="pAlert.type === 'stale'">
      <div class="agrid">
        <div class="afield"><span class="alb">{{ t('ui.alert_panel.assigned_worker') }}</span><span v-if="runnerBy[x.runner]"><w-tag as="button" :name="x.runner" @click="push({ kind: 'runner', key: x.runner })"></w-tag></span><span v-else>—</span></div>
        <div class="afield"><span class="alb">{{ t('ui.alert_panel.machine_step') }}</span><span>{{ x.step ? t('ui.alert_panel.host_step', { host: x.host || '—', step: tr(x.step) }) : x.host || '—' }}</span></div>
      </div>
      <div v-if="!locked && canRetry(x)" class="afield">
        <span class="alb">{{ t('ui.alert_panel.action') }}</span>
        <div class="actl"><button type="button" class="ctl" :disabled="busyOf('task.retry', x.id)" :title="t('ui.alert_panel.retry_other_title')" @click="confirmRetry(x)"><span><rotate-ccw :size="14"></rotate-ccw></span>{{ t('ui.alert_panel.retry') }}</button></div>
        <p class="anote">{{ t('ui.alert_panel.stale_note') }}</p>
      </div>
    </template>
    <template v-else-if="pAlert.type === 'pin'">
      <p class="m-0 text-[12px] muted">{{ tr(politeIssue(x.pin_issue)) }}</p>
      <div class="afield">
        <span class="alb">{{ t('ui.alert_panel.change_worker') }}</span>
        <div class="actl"><dd-select :model-value="pinKey(x)" :options="pinOptions" :disabled="!canPin(x)" :title="t('ui.alert_panel.pin_title')" @update:model-value="v => setPin(x, v)"></dd-select></div>
      </div>
    </template>
    <template v-else>
      <div class="agrid">
        <div class="afield"><span class="alb">{{ t('ui.alert_panel.paused_worker') }}</span><span v-if="runnerBy[x.runner]"><w-tag as="button" :name="x.runner" @click="push({ kind: 'runner', key: x.runner })"></w-tag></span><span v-else>—</span></div>
        <div class="afield"><span class="alb">{{ t('ui.alert_panel.resume') }}</span><span>{{ tr(resumeText(x)) }}</span></div>
      </div>
      <div v-if="runnerBy[x.runner]" class="afield">
        <span class="alb">{{ t('ui.alert_panel.worker_cap') }}</span>
        <div class="agrid">
          <div class="afield"><span class="alb sub">{{ t('ui.alert_panel.five_hours') }}</span><div class="actl"><cap-select :r="runnerBy[x.runner]" w="five_hour"></cap-select></div></div>
          <div class="afield"><span class="alb sub">{{ t('ui.alert_panel.seven_days') }}</span><div class="actl"><cap-select :r="runnerBy[x.runner]" w="seven_day"></cap-select></div></div>
        </div>
      </div>
      <div class="afield">
        <span class="alb">{{ t('ui.alert_panel.change_worker') }}</span>
        <div class="actl"><dd-select :model-value="pinKey(x)" :options="pinOptions" :disabled="!canPin(x)" :title="t('ui.alert_panel.pin_title')" @update:model-value="v => setPin(x, v)"></dd-select></div>
        <p class="anote">{{ t('ui.alert_panel.repin_note') }}</p>
      </div>
    </template>
  </div>
</template></v-list>
<div v-else-if="pAlert.type === 'stopped'" class="hr">
  <div v-for="r in pAlertInfo.runnerObjs" :key="r.name" class="flex flex-wrap items-center gap-2 py-2">
    <span class="mr-auto flex flex-wrap items-center gap-2"><w-tag as="button" :name="r.name" @click="push({ kind: 'runner', key: r.name })"></w-tag><pend-mark :m="markOf(r.name)"></pend-mark></span>
    <button v-if="!locked && runPhase(r) === 'starting'" type="button" class="ctl" disabled :title="t('ui.alert_panel.start_requested')"><span><loader-circle class="pend-spin" :size="14"></loader-circle></span>{{ t('ui.alert_panel.starting') }}</button>
    <button v-else-if="!locked" type="button" class="ctl" :title="t('ui.alert_panel.start_worker_title')" @click="setAlive(r, true)"><span><play :size="14"></play></span>{{ t('ui.alert_panel.start_worker') }}</button>
  </div>
</div>
<div v-else-if="['version_stopped', 'version_old'].includes(pAlert.type)" class="hr">
  <div v-for="r in pAlertInfo.runnerObjs" :key="r.name" class="flex flex-wrap items-center gap-2 py-2"><w-tag as="button" :name="r.name" @click="push({ kind: 'runner', key: r.name })"></w-tag><span class="muted">{{ r.host }}</span><span class="tabular-nums">{{ r.tool_version?.version || t('ui.worker_panel.version_unrecorded') }}</span><span v-if="r.tool_version?.state === 'old'" class="muted basis-full text-[12px]">{{ r.tool_version.restart ? t('ui.worker_panel.version_restart', { host: r.host }) : t('ui.worker_panel.version_old', { host: r.host }) }}</span></div>
</div>
<div v-else-if="pAlert.type === 'version_machines'" class="hr">
  <div v-for="m in pAlert.machines" :key="m.host" class="flex flex-wrap items-center gap-2 py-2"><span>{{ m.host }}</span><span class="tabular-nums">{{ m.version || t('ui.worker_panel.version_unrecorded') }}</span></div>
</div>
<div v-else-if="pAlert.type === 'idle' && !locked" class="ops">
  <button v-if="!startReason" type="button" class="ctl primary" :disabled="fleetPhase === 'starting'" :title="t('ui.alert_panel.start_fleet_title')" @click="setRun(false)"><span><play :size="14"></play></span>{{ t('ui.alert_panel.start_fleet') }}</button>
  <button v-else type="button" class="ctl primary" @click="push({ kind: 'addRunner' })"><span><user-plus :size="14"></user-plus></span>{{ t('ui.alert_panel.add_worker') }}</button>
</div>
<div v-else-if="pAlert.type === 'conflict'">
  <p class="ev-desc">{{ t('ui.alert_panel.conflict_note') }}</p>
  <ul class="m-0 mt-2 list-disc pl-5 text-[12px]"><li v-for="f in pAlert.files.slice(0, 12)" :key="f" class="break-all">{{ f }}</li><li v-if="pAlert.files.length > 12" class="muted">{{ t('ui.alert_panel.more', { count: pAlert.files.length - 12 }) }}</li></ul>
</div>
<div v-if="!locked" class="ops mt-3"><button type="button" class="ctl" :title="t('ui.alert_panel.resolve_title')" @click="resolveAlert(pAlert)"><span><check :size="14"></check></span>{{ t('ui.alert_panel.resolve') }}</button></div>
<h3 class="sec aux">{{ t('ui.alert_panel.history') }}</h3>
<ol v-if="pAlertInfo.recent.length" class="m-0 list-none p-0 hr">
  <li v-for="(e, i) in pAlertInfo.recent" :key="i" class="rowbtn arow" tabindex="0" @click="push({ kind: 'event', key: e })" @keydown.enter.self="push({ kind: 'event', key: e })"><span class="tabular-nums muted">{{ fmt(e.at) }}</span><span class="ktag sm" :class="{ bad: isBad(e.what) }">{{ kindLabel(e.what) }}</span><span class="truncate">{{ e.task ? tr(idName(e.task)) : tr(e.text) }}</span></li>
</ol>
<p v-else class="muted">—</p>
<comment-box :list="commentsOf(pAlert.key)" :target="alertTarget(pAlert)"></comment-box>
</template>
