<script setup lang="ts">
import { computed } from 'vue'
import I18nT from '../components/I18nT.vue'
import CopyPath from '../components/CopyPath.vue'
import UiValue from '../components/UiValue.vue'
import CommentBox from '../components/CommentBox.vue'
import DdSelect from '../components/DdSelect.vue'
import FileTree from '../components/FileTree.vue'
import MoreMenu from '../components/MoreMenu.vue'
import OpList from '../components/OpList.vue'
import PendMark from '../components/PendMark.vue'
import StChip from '../components/StChip.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt, varText } from '../lib/format'
import { num, t, tr } from '../lib/i18n'
import { linkLabel, linksFiles, linkUrl, outputPath } from '../lib/output'
import { FEW, remembered } from '../lib/seen'
import { buildTree, useTree, varEntry, varFile, type Entry, type Root } from '../lib/files'

const { uiItems, uiVal, canOpen, openFile, openFolder, d, PRIO, allCols, canPin, canRedo, canRerun, taskNow, lockReason, locked, confirmRedo, retryLabel, busyOf, commentsOf, followers, opsOf, markOf, idName, unmeasured, pTask, pinKey, pinLabel, pinOptions, pinReason, prioKey, prioOf, push, runName, setPin, setPriority, stageLabel, stageNames, stateOf, taskMenu, taskTarget, usd } = useFleet()

// pTask is empty while moving to another panel, so computed values must cope with it being empty
// Output files: the files in the completion record, shown with the same rows as the folder panel. Modification time and kind are added when the folder list has them
const live = useTree(() => runName.value, () => canOpen.value ? d.value : null, () => 'out')
const files = computed<any[]>(() => pTask.value?.files || [])
const tree = computed(() => buildTree(files.value.map(f => {
  const e = live.value.tree?.byPath.get(pTask.value?.id + '/' + f.path)
  return e && !e.children ? [f.path, e.size, e.mtime, e.kind] : [f.path, f.size, 0]
}), { del: [], set: [], state: 'ok', more: false, max: 0, at: 0 }))
const few = computed(() => files.value.length <= FEW)
// When the output files change (rerun or retry), restore the initial open and closed state
const seen = computed(() => remembered([runName.value, pTask.value?.id, ...few.value ? files.value.map(f => f.path) : ['']].join('\n'), () => few.value ? [...tree.value.byPath.values()].filter(e => e.children).map(e => e.path) : null))
// Job definition fields: values that point to files are shown with the same rows as the output list; other values are shown as text
const varsOf = (key: string) => [pTask.value?.vars?.[key]].flat()
const varFiles = (key: string) => canOpen.value ? varsOf(key).flatMap(v => { const f = varFile(d.value.job, key, v); return f ? [{ f, v }] : [] }) : []
const usesInput = computed(() => allCols.value.some((c: any) => varFiles(c.key).some(x => x.f.root === 'in')))
const inputs = useTree(() => runName.value, () => usesInput.value ? d.value : null, () => 'in')
const fields = computed(() => allCols.value.map((c: any) => {
  const found = varFiles(c.key)
  const list = varsOf(c.key)
  return {
    ...c,
    entries: [...new Map(found.map(({ f, v }) => { const e = varEntry(f, v, (f.root === 'in' ? inputs : live).value.tree); return [e.path, e] })).values()],
    texts: !found.length ? [] : list.filter(v => !varFile(d.value.job, c.key, v)),
    list: !found.length && Array.isArray(pTask.value?.vars?.[c.key]) ? list : []
  }
}))
function openVar (e: Entry) {
  seen.value.field = e.path
  const cut = e.path.indexOf(':')
  const root = e.path.slice(0, cut) as Root
  if (e.kind.startsWith('dir')) openFolder(root, e.path.slice(cut + 1)); else openFile(root, e.path.slice(cut + 1))
}
function openOutput (e: Entry) { seen.value.last = e.path; openFile('out', pTask.value.id + '/' + e.path) }
</script>

<template>
<div class="phead"><div class="flex flex-wrap items-center gap-2"><st-chip :s="pTask.state" :now="taskNow(pTask)" :failed="pTask._failed" big></st-chip><span v-if="pTask.stale" class="chip t-failed" :title="t('ui.task_panel.stale_title')">{{ t('ui.task_panel.stale') }}</span><pend-mark :m="markOf(pTask.id)"></pend-mark><span v-if="stageNames.length > 1" class="muted">{{ t('ui.task_panel.stage', { stage: stageLabel(pTask.stage) }) }}</span></div><div class="pacts"><button v-if="!locked && canRedo(pTask)" type="button" class="ctl" :disabled="busyOf(canRerun(pTask) ? 'task.rerun' : 'task.retry', pTask.id)" :title="canRerun(pTask) ? t('ui.task_panel.rerun_title') : t('ui.task_panel.retry_title')" @click="confirmRedo(pTask)">{{ tr(retryLabel(pTask)) }}</button><more-menu v-if="!locked" :items="taskMenu(pTask)" :label="t('ui.task_panel.more_actions')"></more-menu></div></div>
<template v-if="pTask.state === 'done' && outputPath(d)">
  <h3 class="sec aux">{{ t('ui.task_panel.output') }}</h3>
  <template v-if="pTask.files?.length">
    <copy-path :path="outputPath(d, pTask.id)" :url="linkUrl(d, 'out', pTask.id)" :url-label="linkLabel(d, 'out')" :label="t('ui.task_panel.copy_output')"><button v-if="canOpen" type="button" class="ctl" :title="t('ui.task_panel.show_folder_title')" @click="openFolder('out', pTask.id)"><folder-open :size="16"></folder-open>{{ t('ui.task_panel.show_folder') }}</button></copy-path>
    <p v-if="d.job.output_shared === false" class="onlypc"><monitor :size="14"></monitor>{{ t('ui.task_panel.local_only', { host: pTask.host }) }}</p>
    <details class="files" :open="seen.shown" @toggle="seen.shown = ($event.target as HTMLDetailsElement).open">
      <summary>{{ t('ui.task_panel.files', { count: files.length + (pTask.files_more || 0), n: num(files.length + (pTask.files_more || 0)) }) }}</summary>
      <file-tree v-if="seen.shown" :top="tree.top" :open="seen.open" :last="seen.last" :href="canOpen ? undefined : e => (linksFiles(d, 'out') ? linkUrl(d, 'out', pTask.id + '/' + e.path, true) : '')" @pick="openOutput"></file-tree>
      <p v-if="pTask.files_more" class="m-0 mt-1 text-[13px] muted">{{ t('ui.task_panel.files_more', { count: pTask.files_more, n: num(pTask.files_more) }) }}</p>
    </details>
  </template>
  <div v-else class="muted">{{ t('ui.task_panel.no_output') }}</div>
</template>
<template v-if="allCols.length">
  <h3 class="sec aux">{{ t('ui.task_panel.fields') }}</h3>
  <dl class="kv">
    <template v-for="c in fields" :key="c.key"><dt>{{ tr(c.label) }}</dt><dd :class="{ vfiles: c.entries.length }">
      <file-tree v-if="c.entries.length" :top="c.entries" :last="seen.field" @pick="openVar"></file-tree>
      <ul v-if="c.texts.length || c.list.length" class="vlist"><li v-for="(v, i) in c.entries.length ? c.texts : c.list" :key="i">{{ v }}</li></ul>
      <template v-else-if="!c.entries.length">{{ varText(pTask.vars?.[c.key]) || t('ui.task_panel.not_entered') }}</template>
    </dd></template>
  </dl>
</template>
<h3 class="sec aux">{{ t('ui.task_panel.status') }}</h3>
<dl class="kv">
  <dt>{{ t('ui.task_panel.pin') }}</dt>
  <dd><dd-select v-if="canPin(pTask)" :model-value="pinKey(pTask)" :options="pinOptions" :title="t('ui.task_panel.pin_title')" @update:model-value="v => setPin(pTask, v)"></dd-select><span v-else :title="tr(pinReason(pTask))">{{ tr(pinLabel(pTask)) }}</span></dd>
  <dt>{{ t('ui.task_panel.worker') }}</dt><dd><w-tag v-if="pTask.runner" :name="pTask.runner"></w-tag><span v-else class="muted">—</span></dd>
  <dt>{{ t('ui.task_panel.machine') }}</dt><dd>{{ pTask.host || '—' }}</dd>
  <dt>{{ t('ui.task_panel.priority') }}</dt><dd><span v-if="locked" :title="tr(lockReason)">{{ tr(PRIO.find(p => p.value === prioKey(prioOf(pTask))).label) }}</span><dd-select v-else :model-value="prioKey(prioOf(pTask))" :options="PRIO" :title="t('ui.task_panel.priority_title')" @update:model-value="v => setPriority(pTask, v)"></dd-select></dd>
  <dt>{{ t('ui.task_panel.step') }}</dt><dd>{{ tr(pTask.skip || pTask.step) || t('ui.task_panel.not_entered') }}</dd>
  <dt>{{ t('ui.task_panel.times') }}</dt><dd class="tabular-nums">{{ fmt(pTask.started) || t('ui.task_panel.undecided') }} → {{ fmt(pTask.finished) || t('ui.task_panel.undecided') }}</dd>
  <dt>{{ t('ui.task_panel.cost') }}</dt><dd>{{ pTask.cost_usd ? usd(pTask.cost_usd) : unmeasured(pTask.runner) ? t('ui.task_panel.cost_unmeasured') : ['done', 'failed'].includes(pTask.state) && pTask.attempt ? t('ui.task_panel.cost_none') : t('ui.task_panel.not_entered') }}</dd>
  <dt>{{ t('ui.task_panel.questions') }}</dt><dd>{{ pTask.questions != null ? t('ui.task_panel.count', { count: pTask.questions }) : t('ui.task_panel.not_entered') }}</dd>
  <dt>{{ t('ui.task_panel.weight') }}</dt><dd>{{ pTask.weight ?? 1 }}</dd>
  <template v-if="pTask.origin"><dt>{{ t('ui.task_panel.origin') }}</dt><dd><I18nT k="ui.task_panel.rerun_of"><template #task><button type="button" class="lnk" @click="push({ kind: 'task', key: pTask.origin })">{{ tr(idName(pTask.origin)) }}</button></template></I18nT></dd></template>
  <dt>{{ t('ui.task_panel.attempts') }}</dt><dd>{{ t('ui.task_panel.times_count', { count: pTask.attempt ?? 0 }) }}</dd>
  <template v-if="pTask.gen"><dt>{{ t('ui.task_panel.retries') }}</dt><dd>{{ t('ui.task_panel.times_count', { count: pTask.gen }) }}</dd></template>
  <template v-for="it in uiItems.task" :key="it.id"><dt>{{ it.label }}</dt><dd :data-item="it.id"><ui-value :item="it" :value="uiVal(it, pTask.id)"></ui-value></dd></template>
  <template v-if="pTask.result"><dt>{{ t('ui.task_panel.result') }}</dt><dd class="break-all">{{ tr(pTask.result) }}</dd></template>
</dl>
<h3 class="sec aux">{{ t('ui.task_panel.after') }}</h3>
<v-list v-if="pTask.after && pTask.after.length" :items="pTask.after" :estimate="38" class="hr"><template #default="{ item: a }">
  <div class="flex items-center gap-2 py-1.5"><st-chip :s="stateOf(a)"></st-chip><button type="button" class="lnk" @click="push({ kind: 'task', key: a })">{{ tr(idName(a)) }}</button></div>
</template></v-list>
<div v-else class="muted">{{ t('ui.task_panel.none') }}</div>
<template v-if="followers(pTask.id).length">
  <h3 class="sec aux">{{ t('ui.task_panel.followers') }}</h3>
  <v-list :items="followers(pTask.id)" :estimate="38" class="hr"><template #default="{ item: f }"><div class="flex items-center gap-2 py-1.5"><st-chip :s="stateOf(f)"></st-chip><button type="button" class="lnk" @click="push({ kind: 'task', key: f })">{{ tr(idName(f)) }}</button></div></template></v-list>
</template>
<h3 class="sec aux">{{ t('ui.task_panel.history') }}</h3>
<v-list v-if="pTask.history && pTask.history.length" tag="ol" :items="pTask.history" :estimate="28" class="m-0 list-none p-0 hr"><template #default="{ item: h }">
  <li class="grid grid-cols-[6.5em_minmax(0,1fr)] gap-2 py-1"><span class="tabular-nums muted">{{ fmt(h.at) }}</span><span>{{ tr(h.text) }}</span></li>
</template></v-list>
<div v-else class="muted">{{ t('ui.task_panel.no_history') }}</div>
<op-list :list="opsOf(pTask.id)"></op-list>
<comment-box :list="commentsOf(pTask.id)" :target="taskTarget(pTask)"></comment-box>
</template>
