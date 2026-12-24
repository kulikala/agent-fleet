<script setup lang="ts">
// Worker tag: the name with the engine icon in the worker's color. as="button" makes it a pressable tag
import { computed } from 'vue'
import { t } from '../lib/i18n'
import { engineIcon } from '../lib/icons'
import { WINFO } from '../lib/winfo'

const props = defineProps<{ name: string, big?: boolean, as?: string }>()
const i = computed(() => WINFO[props.name] || { label: '', kind: '', icon: null, color: 'var(--color-muted)', released: false, engine: '' })
const shown = computed(() => i.value.label || props.name)
</script>

<template>
  <component :is="as || 'span'" :type="as === 'button' ? 'button' : undefined" class="wt" :class="{ big, rel: i.released }" :style="{ '--wt': i.color }" :title="i.engine ? t('ui.wtag.title', { name: shown, engine: i.engine }) : shown"><span class="wt-ic" aria-hidden="true"><component :is="engineIcon(i.icon)" :size="big ? 15 : 13" /></span><span class="wt-n">{{ shown }}</span></component>
</template>
