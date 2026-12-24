<script setup lang="ts">
// A slider in an input form: the slider with its range is visible from the start (concurrency when adding a worker)
defineProps<{ min: number, max: number, label: string }>()
const model = defineModel<number>({ required: true })
</script>

<template>
  <div class="rng-field"><div class="rng-track"><input type="range" :min="min" :max="max" step="1" :value="model" :aria-label="label" @input="model = Number(($event.target as HTMLInputElement).value)"><div class="rng-ends" aria-hidden="true"><span>{{ min }}</span><span>{{ max }}</span></div></div><b class="rng-val tabular-nums">{{ model }}</b></div>
</template>
