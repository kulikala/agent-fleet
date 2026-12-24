<script setup lang="ts">
// Multi-select filter. Nothing selected means all. Stays open while items are picked; Esc or a press outside closes it
import { computed, ref } from 'vue'
import { useFloat } from '../lib/float'
import { t } from '../lib/i18n'
import WTag from './WTag.vue'

interface Opt { value: string, label: string, short?: string, tag?: string, count?: number }
const props = defineProps<{ options: Opt[], name: string, title?: string, align?: string }>()
const model = defineModel<string[]>({ required: true })
const root = ref<HTMLElement | null>(null)
const btn = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
const { open, esc } = useFloat(root, btn, list)
const cur = computed(() => {
  const sel = props.options.filter(o => model.value.includes(o.value))
  if (!sel.length) return t('ui.dd.all', { name: props.name })
  if (sel.length <= 2) return t('ui.dd.selected', { name: props.name, items: sel.map(o => o.short || o.label).join(t('ui.dd.item_sep')) })
  return t('ui.dd.count', { name: props.name, count: sel.length })
})
function toggle (v: string) {
  const a = model.value.includes(v) ? model.value.filter(x => x !== v) : [...model.value, v]
  model.value = props.options.map(o => o.value).filter(x => a.includes(x))
}
</script>

<template>
  <div ref="root" class="dd" @keydown.esc="esc">
    <button ref="btn" type="button" class="ctl" :class="{ on: model.length }" :title="title" aria-haspopup="true" :aria-expanded="open" @click="open = !open"><span class="truncate">{{ cur }}</span><span class="muted"><chevron-down :size="14" /></span></button>
    <Teleport to="body">
      <div v-if="open" ref="list" class="dd-list" :class="{ right: align === 'right' }" role="group" :aria-label="title || name" @keydown.esc="esc">
        <button type="button" class="ddm-clear" :disabled="!model.length" @click="model = []">{{ t('ui.dd.clear') }}</button>
        <label v-for="o in options" :key="o.value" class="ddm-item"><input type="checkbox" :checked="model.includes(o.value)" @change="toggle(o.value)"><span class="min-w-0 flex-1 truncate"><WTag v-if="o.tag" :name="o.tag" /><template v-else>{{ o.label }}</template></span><span class="muted tabular-nums">{{ o.count }}</span></label>
      </div>
    </Teleport>
  </div>
</template>
