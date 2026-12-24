<script setup lang="ts">
import I18nT from '../components/I18nT.vue'
import SIc from '../components/SIc.vue'
import StChip from '../components/StChip.vue'
import UseBar from '../components/UseBar.vue'
import { useFleet } from '../fleet'
import { computed } from 'vue'
import { engineName } from '../lib/engines'
import { t } from '../lib/i18n'
import { KINDS, OP_STATES as opStates, RUN_STATES as runStates, STATES as states } from '../lib/words'
import { engineIcon } from '../lib/icons'

const { d, pct } = useFleet()
// The engines of the status, with their icons
const engines = computed(() => (d.value?.engines || []).map(e => [e.name, engineName(d.value, e.name), e.icon]))
</script>

<template>
<h3 class="sec sm">{{ t('ui.legend.task_states') }}</h3>
<div class="hr">
  <div v-for="s in states" :key="s.key" class="lg-row"><span><st-chip :s="s.key"></st-chip></span><span>{{ s.desc }}</span></div>
</div>
<div class="hr">
  <div class="lg-row"><span><span class="chip t-failed">{{ t('ui.legend.stale') }}</span></span><span>{{ t('ui.legend.stale_desc') }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.worker_tags') }}</h3>
<p class="lg-note">{{ t('ui.legend.worker_tags_desc') }}</p>
<div class="hr">
  <div v-for="e in engines" :key="e[0]" class="lg-row"><span><span class="wt" style="--wt: var(--color-muted)"><span class="wt-ic" aria-hidden="true"><component :is="engineIcon(e[2])" :size="13"></component></span><span class="wt-n">{{ t('ui.legend.tag_name') }}</span></span></span><span>{{ e[1] }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.worker_states') }}</h3>
<div class="hr">
  <div v-for="s in runStates" :key="s.key" class="lg-row"><span><span class="chip" :class="s.tone"><s-ic v-if="s.ic" :n="s.ic"></s-ic>{{ s.label }}</span></span><span>{{ s.desc }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.op_states') }}</h3>
<p class="lg-note">{{ t('ui.legend.op_states_desc') }}</p>
<div class="hr">
  <div v-for="s in opStates" :key="s.key" class="lg-row"><span><span class="chip" :class="s.tone"><s-ic v-if="s.ic" :n="s.ic"></s-ic>{{ s.label }}</span></span><span>{{ s.desc }}</span></div>
  <div class="lg-row"><span><span class="pend">{{ t('ui.legend.pending') }}</span></span><span>{{ t('ui.legend.pending_desc') }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.usage_graph') }}</h3>
<div class="lg-bars">
  <use-bar :w="{ label: t('ui.legend.window_five_hour'), pct: 58, cap: 60, resets: null, over: false }"></use-bar>
  <use-bar :w="{ label: t('ui.legend.window_seven_day'), pct: null, cap: 95, resets: null, over: false }"></use-bar>
</div>
<div class="hr">
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.bar_length') }}</span><span>{{ t('ui.legend.bar_length_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.dashed') }}</span><span>{{ t('ui.legend.dashed_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.windows') }}</span><span>{{ t('ui.legend.windows_desc') }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.event_kinds') }}</h3>
<div class="hr">
  <div v-for="k in KINDS" :key="k.label" class="lg-row"><span><span class="ktag sm">{{ k.label }}</span></span><span>{{ k.desc }}</span></div>
</div>
<h3 class="sec sm">{{ t('ui.legend.terms') }}</h3>
<div class="hr">
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.fleet') }}</span><span>{{ t('ui.legend.fleet_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.worker') }}</span><span>{{ t('ui.legend.worker_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.priority') }}</span><span><I18nT k="ui.legend.priority_desc"><template #high><span class="ptag hi"><arrow-up :size="12"></arrow-up>{{ t('ui.legend.prio.high') }}</span></template><template #normal><span class="ptag nm">{{ t('ui.legend.prio.normal') }}</span></template><template #low><span class="ptag lo"><arrow-down :size="12"></arrow-down>{{ t('ui.legend.prio.low') }}</span></template></I18nT></span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.stage') }}</span><span>{{ t('ui.legend.stage_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.unpinned') }}</span><span>{{ t('ui.legend.unpinned_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.pin_worker') }}</span><span>{{ t('ui.legend.pin_worker_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.pin_machine') }}</span><span>{{ t('ui.legend.pin_machine_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.step') }}</span><span>{{ t('ui.legend.step_desc') }}</span></div>
  <div class="lg-row"><span class="lg-term">{{ t('ui.legend.conflict') }}</span><span>{{ t('ui.legend.conflict_desc') }}</span></div>
</div>
</template>
