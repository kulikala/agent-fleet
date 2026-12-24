<script setup lang="ts">
// Empty state: icon, a heading for the state, one line on what to do to get items here, and the next action (if any). `sm` is the smaller form inside a section; `ok` is a good state with no problems
defineProps<{ icon: string, title: string, text?: string, btn?: string, sm?: boolean, ok?: boolean }>()
defineEmits<{ act: [] }>()
</script>

<template>
  <div class="empty" :class="{ sm, ok }"><span class="empty-ic"><component :is="icon" :size="sm ? 22 : 40" /></span><h3>{{ title }}</h3><p v-if="text">{{ text }}</p><button v-if="btn" type="button" class="ctl" :class="{ 'primary big': !sm }" @click="$emit('act')">{{ btn }}</button></div>
</template>
