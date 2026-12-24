<script setup lang="ts">
import DdSelect from '../components/DdSelect.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'

const { applyEdit, back, er, erBad, erDiff, erErr, erFields, pEdit } = useFleet()
</script>

<template>
<dl class="form">
  <dt>{{ t('ui.edit_worker.worker') }}</dt><dd><w-tag :name="pEdit.name"></w-tag><span class="fnote">{{ t('ui.edit_worker.internal_name', { name: pEdit.name }) }}</span></dd>
  <dt>{{ t('ui.edit_worker.display_name') }}</dt><dd><input v-model="er.label" class="field" :aria-invalid="!!erErr.label" @keydown.esc.stop="back()"><span v-if="erErr.label" class="ferr">{{ tr(erErr.label) }}</span></dd>
  <!-- The fields of the worker's engine, as the status describes them -->
  <template v-for="f in erFields" :key="f.key"><dt>{{ f.label }}</dt><dd :data-field="f.key"><dd-select v-if="f.type === 'select'" v-model="er.fields[f.key]" :options="f.options"></dd-select><input v-else v-model="er.fields[f.key]" class="field" :inputmode="f.type === 'number' ? 'decimal' : undefined" :aria-label="f.label" :aria-invalid="!!erErr['f:' + f.key]" @keydown.esc.stop="back()"><span v-if="erErr['f:' + f.key]" class="ferr">{{ tr(erErr['f:' + f.key]) }}</span><span class="fnote">{{ t('ui.edit_worker.field_note') }}</span></dd></template>
</dl>
<h3 class="sec aux">{{ t('ui.edit_worker.changes') }}</h3>
<div v-if="erDiff.length" class="hr mb-6"><div v-for="d in erDiff" :key="tr(d[0])" class="lg-row"><span class="lg-term">{{ tr(d[0]) }}</span><span>{{ tr(d[1]) }} → <b>{{ tr(d[2]) }}</b></span></div></div>
<p v-else class="muted mb-6">{{ t('ui.edit_worker.no_changes') }}</p>
<div class="ops pfoot"><button type="button" class="ctl" @click="back()">{{ t('ui.edit_worker.cancel') }}</button><button type="button" class="ctl primary" :class="{ off: erBad }" :aria-disabled="erBad" @click="applyEdit()">{{ t('ui.edit_worker.apply') }}</button></div>
</template>
