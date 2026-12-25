<script setup lang="ts">
// The language of the run, which its owner sets for every viewer, and the settings of this viewer, kept in the browser
import { computed } from 'vue'
import { useFleet } from '../fleet'
import { languages, runLang, savedLang, setLang, t } from '../lib/i18n'
import { batch, setBatch } from '../lib/send'

const { locked, runLanguage, runLanguageSet, runLanguageOp, setRunLanguage } = useFleet()
const runName = computed(() => languages.value.find(o => o.value === runLang.value)?.label || runLang.value)
// While a change waits to be applied, the menu shows the language asked for
const asked = computed(() => runLanguageOp.value?.args?.language ?? runLanguageSet.value)
// Without a language set for the run, the default names the language it comes to
const defaultName = computed(() => (runLanguageSet.value ? '' : languages.value.find(o => o.value === runLanguage.value)?.label || runLanguage.value))
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf"><span class="cmeta">{{ t('ui.settings_tab.scope') }}</span></div>
  <div class="pbody"><div class="mx-auto max-w-[1040px] p-4 md:p-6">
  <dl class="m-0 hr">
    <div v-if="!locked" id="run-language" class="grid gap-x-6 py-2.5 main560:grid-cols-[9em_minmax(0,1fr)]">
      <dt class="font-medium"><label for="run-lang-menu">{{ t('ui.settings_tab.run_language') }}</label></dt>
      <dd class="m-0">
        <select id="run-lang-menu" class="ctl" :value="asked" :disabled="!!runLanguageOp" @change="setRunLanguage(($event.target as HTMLSelectElement).value)">
          <option value="">{{ defaultName ? t('ui.settings_tab.run_language_default_now', { name: defaultName }) : t('ui.settings_tab.run_language_default') }}</option>
          <option v-if="asked && !languages.some(o => o.value === asked)" :value="asked">{{ asked }}</option>
          <option v-for="o in languages" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <p class="mt-2 mb-0 text-[13px] text-muted">{{ t(runLanguageOp ? 'ui.settings_tab.run_language_pending' : 'ui.settings_tab.run_language_note') }}</p>
      </dd>
    </div>
    <div id="own-language" class="grid gap-x-6 py-2.5 main560:grid-cols-[9em_minmax(0,1fr)]">
      <dt class="font-medium"><label for="lang-menu">{{ t('ui.settings_tab.language') }}</label></dt>
      <dd class="m-0">
        <select id="lang-menu" class="ctl" :value="savedLang" @change="setLang(($event.target as HTMLSelectElement).value)">
          <option value="">{{ t('ui.settings_tab.language_of_run', { name: runName }) }}</option>
          <option v-for="o in languages" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <p class="mt-2 mb-0 text-[13px] text-muted">{{ t(savedLang ? 'ui.settings_tab.language_note_own' : 'ui.settings_tab.language_note_run') }}</p>
      </dd>
    </div>
    <div v-if="!locked" id="batch" class="grid gap-x-6 py-2.5 main560:grid-cols-[9em_minmax(0,1fr)]">
      <dt class="font-medium">{{ t('ui.settings_tab.sending') }}</dt>
      <dd class="m-0">
        <label class="flex cursor-pointer items-center gap-2"><input id="batch-check" type="checkbox" :checked="batch" @change="setBatch(($event.target as HTMLInputElement).checked)">{{ t('ui.settings_tab.batch') }}</label>
        <p class="mt-2 mb-0 text-[13px] text-muted">{{ t('ui.settings_tab.batch_note') }}</p>
      </dd>
    </div>
  </dl>
</div></div></div>
</template>
