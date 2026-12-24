<script setup lang="ts">
// State icon: a Lucide icon in the state color (currentColor). `n` is the icon name
defineProps<{ n: string, big?: boolean }>()
</script>

<template>
  <span class="sic" :class="{ big, 'pend-spin': n === 'LoaderCircle' }" aria-hidden="true"><component :is="n" :size="big ? 40 : 13" :stroke-width="big ? 2.5 : 2.25" /></span>
</template>
