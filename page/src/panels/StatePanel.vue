<script setup lang="ts">
// The tasks in one state. Pressing anywhere on a row opens the task details
import { computed } from 'vue'
import StChip from '../components/StChip.vue'
import VList from '../components/VList.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt, span, varText } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { st } from '../lib/words'

const { cols, push, showState, stageLabel, stageNames, stateTasks, top } = useFleet()
const groups = computed(() => {
  const all = stateTasks.value
  if (stageNames.value.length < 2) return [{ key: '', list: all }]
  const known = stageNames.value.map(s => ({ key: s, list: all.filter(x => x.stage === s) }))
  const rest = all.filter(x => !stageNames.value.includes(x.stage))
  return [...known, { key: '', list: rest }].filter(g => g.list.length)
})
const about = x => cols.value.map(c => varText(x.vars?.[c.key])).filter(Boolean).join(t('ui.state_panel.about_sep'))
// Text equal to the state name is omitted, since the heading already says it
const note = x => { const s = tr(x.skip || x.step); return s === st(x.state).label ? '' : s }
const files = x => (x.files?.length || 0) + (x.files_more || 0)
</script>

<template>
<div class="stl-top">
  <st-chip :s="top.key" big></st-chip><b class="tabular-nums">{{ t('ui.state_panel.count', { count: stateTasks.length }) }}</b>
  <button v-if="stateTasks.length" type="button" class="ctl ml-auto" :title="t('ui.state_panel.table_title')" @click="showState(top.key)"><span><list-checks :size="16"></list-checks></span>{{ t('ui.state_panel.table') }}</button>
</div>
<p class="m-0 mt-2 muted">{{ st(top.key).desc }}</p>
<p v-if="!stateTasks.length" class="m-0 mt-5">{{ t('ui.state_panel.empty') }}</p>
<section v-for="g in groups" :key="g.key">
  <h3 v-if="g.key" class="stl-stage">{{ tr(stageLabel(g.key)) }}<span class="tabular-nums muted">{{ t('ui.state_panel.count', { count: g.list.length }) }}</span></h3>
  <v-list tag="ul" :items="g.list" :item-key="x => x.id" :estimate="96" class="stl" :class="{ first: !g.key }"><template #default="{ item: x }">
    <li>
      <button type="button" class="stl-row" @click="push({ kind: 'task', key: x.id })">
        <span class="stl-main">
          <b class="stl-id">{{ x.id }}</b>
          <span v-if="about(x)" class="stl-about">{{ about(x) }}</span>
          <span v-if="note(x)" class="stl-note">{{ note(x) }}</span>
          <span v-if="x.questions" class="stl-q">{{ t('ui.state_panel.questions', { count: x.questions }) }}</span>
          <span class="stl-meta">
            <w-tag v-if="x.runner" :name="x.runner"></w-tag>
            <span v-if="x.finished" class="tabular-nums">{{ span(x.started, x.finished) ? t('ui.state_panel.span', { time: fmt(x.finished), span: span(x.started, x.finished) }) : fmt(x.finished) }}</span>
            <span v-else-if="x.started" class="tabular-nums">{{ t('ui.state_panel.started', { time: fmt(x.started) }) }}</span>
            <span v-if="x.state === 'done' && files(x)" class="stl-files"><file-text :size="13" aria-hidden="true"></file-text>{{ t('ui.state_panel.files', { count: files(x) }) }}</span>
          </span>
        </span>
        <chevron-right :size="18" class="stl-go" aria-hidden="true"></chevron-right>
      </button>
    </li>
  </template></v-list>
</section>
</template>
