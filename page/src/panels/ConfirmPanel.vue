<script setup lang="ts">
import DdSelect from '../components/DdSelect.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'

const { back, doConfirm, top } = useFleet()
</script>

<template>
<dl class="kv"><template v-for="[k, v, tags] in top.conf.items" :key="tr(k)"><dt>{{ tr(k) }}</dt><dd>{{ tr(v) }}<span v-if="tags" class="mt-1 flex flex-wrap gap-1"><w-tag v-for="n in tags" :key="n" :name="n"></w-tag></span></dd></template></dl>
<div v-if="top.conf.fields" class="mt-3 grid gap-2"><label v-for="f in top.conf.fields" :key="f.key" class="flex items-center gap-3"><span class="muted w-24 shrink-0">{{ tr(f.label) }}</span><dd-select v-model="top.conf.form[f.key]" :options="f.options" :title="tr(f.title)"></dd-select></label></div>
<label v-if="top.conf.option" class="mt-3 flex cursor-pointer items-center gap-2"><input v-model="top.conf.option.on" type="checkbox">{{ tr(top.conf.option.label) }}</label>
<div class="ops pfoot mt-4">
  <button type="button" class="ctl mob-only" @click="back()">{{ t('ui.confirm_panel.cancel') }}</button>
  <button type="button" class="ctl danger" @click="doConfirm()">{{ tr(top.conf.button) }}</button>
</div>
</template>
