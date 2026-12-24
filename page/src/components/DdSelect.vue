<script setup lang="ts">
// A custom dropdown (the browser's select is not used). Choosing applies the value; Esc or a press outside closes it.
// In the open list, a check mark sits left of the chosen option (other rows leave the same width so the text lines up).
// `cell` is the form for a table cell (no border; a down mark instead of a pencil). An option's `tag` shows a worker tag; `cls` and `ic` show a marked name
import { computed, ref, type Component } from 'vue'
import { useFloat } from '../lib/float'
import { t, tr } from '../lib/i18n'
import WTag from './WTag.vue'

export interface Opt { value: string | number, label: string, short?: string, tag?: string, note?: string, cls?: string, ic?: string | Component, group?: string, pin?: boolean, disabled?: boolean }
const props = defineProps<{ modelValue?: string | number, options: Opt[], title?: string, disabled?: boolean, align?: string, short?: boolean, placeholder?: string, cell?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [v: string | number] }>()
const root = ref<HTMLElement | null>(null)
const btn = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
const { open, esc } = useFloat(root, btn, list)
const curOpt = computed(() => props.options.find(o => o.value === props.modelValue))
const cur = computed(() => { const o = curOpt.value; return o ? ((props.short || props.cell) && o.short ? o.short : o.label) : (props.placeholder || t('ui.common.undecided')) })
// A disabled option (one that only shows the current value) cannot be chosen
function choose (o: Opt) { if (o.disabled) return; open.value = false; if (o.value !== props.modelValue) emit('update:modelValue', o.value); btn.value?.focus() }
</script>

<template>
  <div ref="root" class="dd" @keydown.esc="esc">
    <button v-if="cell" ref="btn" type="button" class="cellbtn" :class="{ dis: disabled }" :aria-disabled="disabled" :title="title" aria-haspopup="listbox" :aria-expanded="open" @click="disabled || (open = !open)"><span v-if="curOpt && curOpt.pin" class="pinmk" :title="t('ui.dd.pinned')"><pin :size="12" /></span><WTag v-if="curOpt?.tag" :name="curOpt.tag" /><span v-else-if="curOpt && curOpt.cls" class="ptag" :class="curOpt.cls"><component :is="curOpt.ic" v-if="curOpt.ic" :size="12" />{{ cur }}</span><span v-else class="muted">{{ cur }}</span><span v-if="!disabled" class="cell-ic"><chevron-down :size="14" /></span></button>
    <button v-else ref="btn" type="button" class="ctl" :disabled="disabled" :title="title" aria-haspopup="listbox" :aria-expanded="open" @click="open = !open"><component :is="curOpt.ic" v-if="curOpt?.ic" :size="14" class="shrink-0" /><span class="truncate" :class="{ muted: placeholder && !curOpt }">{{ cur }}</span><span class="muted"><chevron-down :size="14" /></span></button>
    <Teleport to="body">
      <ul v-if="open" ref="list" class="dd-list" :class="{ right: align === 'right' }" role="listbox" @keydown.esc="esc">
        <li v-for="(o, i) in options" :key="o.value"><div v-if="o.group && o.group !== (options[i - 1] || {}).group" class="dd-grp" role="presentation">{{ o.group }}</div><button type="button" role="option" class="dd-opt" :aria-selected="o.value === modelValue ? 'true' : 'false'" :aria-disabled="o.disabled || undefined" @click="choose(o)"><span class="dd-ck" aria-hidden="true"><Check v-if="o.value === modelValue" :size="14" /></span><span class="min-w-0"><WTag v-if="o.tag" :name="o.tag" /><span v-if="o.tag && o.note" class="muted">{{ tr(o.note) }}</span><template v-if="!o.tag"><component :is="o.ic" v-if="o.ic" :size="14" class="mr-1.5 inline-block align-[-2px]" />{{ o.label }}<span v-if="o.note" class="muted ml-2">{{ tr(o.note) }}</span></template></span></button></li>
      </ul>
    </Teleport>
  </div>
</template>
