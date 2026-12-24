<script setup lang="ts">
// A field that copies a written place, plus a link when the link provider gives a `url`. Where the clipboard is
// unavailable, the path is selected so it can be copied by hand.
// `small`: just the buttons, for a list row. The place is shown only when copying fails.
// `urlLabel`: the provider's label for the link. A place that is not below the home folder gets a hint on how to
// find its path on this machine
import { computed, nextTick, ref } from 'vue'
import { t } from '../lib/i18n'
import { placeHint } from '../lib/output'

const props = defineProps<{ path: string, label: string, small?: boolean, url?: string, urlLabel?: string }>()
const hint = computed(() => placeHint(props.path))
const linkText = computed(() => props.urlLabel || t('ui.copy_path.open'))
const text = ref<HTMLElement | null>(null)
const state = ref<'' | 'done' | 'select'>('')
let timer: ReturnType<typeof setTimeout> | undefined
async function copy () {
  clearTimeout(timer)
  try {
    await navigator.clipboard.writeText(props.path)
    state.value = 'done'
    timer = setTimeout(() => { state.value = '' }, 4000)
  } catch {
    state.value = 'select'
    await nextTick()
    if (text.value) getSelection()?.selectAllChildren(text.value)
  }
}
</script>

<template>
<span class="cpath" :class="{ small }">
  <code v-if="!small || state === 'select'" ref="text" class="ptext">{{ path }}</code>
  <button type="button" class="ctl" :class="{ ic: small }" :aria-label="label" :title="label" @click="copy"><check v-if="state === 'done'" :size="16"></check><clipboard-copy v-else :size="16"></clipboard-copy><template v-if="!small">{{ state === 'done' ? t('ui.copy_path.copied') : t('ui.copy_path.copy') }}</template></button>
  <a v-if="url" class="ctl" :class="{ ic: small }" :href="url" target="_blank" rel="noopener noreferrer" :aria-label="small ? linkText : undefined" :title="small ? linkText : undefined"><external-link :size="16"></external-link><template v-if="!small">{{ linkText }}</template></a>
  <slot></slot>
  <span v-if="hint && !small" class="cnote whint">{{ hint }}</span>
  <span class="cnote" role="status">{{ state === 'select' ? t('ui.copy_path.selected') : small && state === 'done' ? t('ui.copy_path.copied') : '' }}</span>
</span>
</template>
