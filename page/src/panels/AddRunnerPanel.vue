<script setup lang="ts">
import CapSelect from '../components/CapSelect.vue'
import DdSelect from '../components/DdSelect.vue'
import RangeField from '../components/RangeField.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'

const { addRunner, back, d, engineOptions, nr, nrBad, nrEngine, nrErrs, nrFields, nrSeen, nrShow, nrTried, pcOptions } = useFleet()
</script>

<template>
<dl class="form">
  <dt>{{ t('ui.add_worker.name') }}</dt><dd><input v-model="nr.name" class="field" :placeholder="t('ui.add_worker.name_placeholder')" :aria-invalid="!!nrShow('name')" @blur="nrSeen.name = true" @keydown.esc.stop="back()"><span v-if="nrShow('name')" class="ferr">{{ tr(nrShow('name')) }}</span></dd>
  <dt>{{ t('ui.add_worker.machine') }}</dt><dd><div class="flex items-center gap-2"><dd-select v-model="nr.hostPick" :options="pcOptions" :placeholder="t('ui.add_worker.machine_select')" @update:model-value="nrSeen.host = true"></dd-select><input v-if="nr.hostPick === '__other'" v-model="nr.hostOther" class="field" :placeholder="t('ui.add_worker.machine_name')" :aria-label="t('ui.add_worker.machine_name')" @blur="nrSeen.host = true" @keydown.esc.stop="back()"></div><span v-if="nrShow('host')" class="ferr">{{ tr(nrShow('host')) }}</span></dd>
  <dt>{{ t('ui.add_worker.engine') }}</dt><dd id="engine-field"><dd-select v-model="nr.engine" :options="engineOptions" :placeholder="t('ui.add_worker.engine_select')" @update:model-value="nrSeen.engine = true"></dd-select><span v-if="nrErrs.engine && nr.engine" class="ferr">{{ tr(nrErrs.engine) }}<template v-if="nrEngine.reason"> {{ t('ui.add_worker.engine_reason', { reason: nrEngine.reason }) }}</template></span><span v-else-if="nrShow('engine')" class="ferr">{{ tr(nrShow('engine')) }}</span><span v-else-if="nr.engine && nr.hostPick && nrEngine.available === null" class="fnote">{{ t('ui.add_worker.engine_unknown') }}</span><span v-if="nrEngine.isolation" class="fnote">{{ nrEngine.isolation }}</span></dd>
  <!-- The extra fields of the chosen engine, as the status describes them -->
  <template v-for="f in nrFields" :key="f.key"><dt>{{ f.label }}</dt><dd :data-field="f.key"><dd-select v-if="f.type === 'select'" v-model="nr.fields[f.key]" :options="f.options" :placeholder="t('ui.add_worker.field_select')" @update:model-value="nrSeen['f:' + f.key] = true"></dd-select><input v-else v-model="nr.fields[f.key]" class="field" :inputmode="f.type === 'number' ? 'decimal' : undefined" :aria-label="f.label" :aria-invalid="!!nrShow('f:' + f.key)" @blur="nrSeen['f:' + f.key] = true" @keydown.esc.stop="back()"><span v-if="nrShow('f:' + f.key)" class="ferr">{{ tr(nrShow('f:' + f.key)) }}</span></dd></template>
  <dt>{{ t('ui.add_worker.concurrency') }}</dt><dd><range-field v-model="nr.concurrency" :min="1" :max="Math.max(d.job?.parallel?.max_total || 8, 1)" :label="t('ui.add_worker.concurrency')"></range-field></dd>
  <dt>{{ t('ui.add_worker.cap_five_hour') }}</dt><dd><cap-select :r="nr" w="five_hour"></cap-select></dd>
  <dt>{{ t('ui.add_worker.cap_seven_day') }}</dt><dd><cap-select :r="nr" w="seven_day"></cap-select></dd>
  <dt>{{ t('ui.add_worker.start') }}</dt><dd id="start-field"><label class="flex cursor-pointer items-center gap-2"><input v-model="nr.start" type="checkbox">{{ t('ui.add_worker.start_now') }}</label><span class="fnote">{{ t(nr.start ? 'ui.add_worker.start_now_note' : 'ui.add_worker.start_later_note') }}</span></dd>
</dl>
<div class="ops pfoot"><button type="button" class="ctl mob-only" @click="back()">{{ t('ui.add_worker.cancel') }}</button><button type="button" class="ctl primary" :class="{ off: nrBad }" :aria-disabled="nrBad" :title="nrBad ? Object.values(nrErrs).filter(Boolean).map(tr).join(t('ui.add_worker.error_sep')) : ''" @click="nrBad ? (nrTried = true) : addRunner()">{{ t('ui.add_worker.submit') }}</button></div>
</template>
