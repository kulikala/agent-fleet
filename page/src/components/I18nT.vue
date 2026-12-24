<script setup lang="ts">
// A translated sentence with elements inside it. Each `{name}` in the message is filled by the slot of that name,
// or by the argument of that name when there is no such slot:
//   <I18nT k="<key>" :a="{ count }"><template #link><a href="...">...</a></template></I18nT>
import { computed } from 'vue'
import { pieces, t } from '../lib/i18n'

const props = defineProps<{ k: string, a?: Record<string, any> }>()
const parts = computed(() => pieces(props.k, props.a))
const fill = (name: string) => t('{' + name + '}', props.a)
</script>

<template><template v-for="(p, i) in parts" :key="i"><template v-if="p.text != null">{{ p.text }}</template><slot v-else-if="$slots[p.name!]" :name="p.name"></slot><template v-else>{{ fill(p.name!) }}</template></template></template>
