<script setup lang="ts">
// One value of an optional item (lib/uiitems.ts), drawn by its format: text, number, percent, link or badge
import { computed } from 'vue'
import { type UiItem, uiEmpty, uiLink, uiText } from '../lib/uiitems'

const props = defineProps<{ item: UiItem, value: any }>()
const text = computed(() => uiText(props.item, props.value))
const url = computed(() => (props.item.format === 'link' ? uiLink(props.value) : ''))
</script>

<template>
  <span v-if="uiEmpty(value) || !text" class="muted">—</span>
  <a v-else-if="url" class="lnk uiv" :href="url" target="_blank" rel="noopener noreferrer" :data-format="item.format">{{ text }}</a>
  <span v-else-if="item.format === 'badge'" class="ktag sm uiv" :data-format="item.format">{{ text }}</span>
  <span v-else class="uiv" :class="{ 'tabular-nums': item.format === 'number' || item.format === 'percent' }" :data-format="item.format">{{ text }}</span>
</template>
