<script setup lang="ts">
// “Requests sent” in a panel: the 5 newest requests sent for that target. Pressing one opens its details
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { opKind } from '../lib/words'
import I18nT from './I18nT.vue'
import OpChip from './OpChip.vue'

defineProps<{ list: any[] }>()
const { opDetail, push } = useFleet()
</script>

<template>
  <h3 class="sec aux">{{ t('ui.op_list.heading', { count: list.length }) }}</h3>
  <p v-if="!list.length" class="muted">{{ t('ui.op_list.empty') }}</p>
  <ol v-else class="m-0 list-none p-0 hr">
    <li v-for="o in list.slice(0, 5)" :key="o.id" class="rowbtn arow" tabindex="0" @click="push({ kind: 'op', key: o.id })" @keydown.enter.self="push({ kind: 'op', key: o.id })"><span class="tabular-nums muted">{{ fmt(o.at) }}</span><op-chip :s="o.st"></op-chip><span class="truncate"><I18nT v-if="opDetail(o)" k="ui.op_list.row"><template #kind><b>{{ opKind(o.kind) }}</b></template><template #detail>{{ tr(opDetail(o)) }}</template></I18nT><b v-else>{{ opKind(o.kind) }}</b></span></li>
  </ol>
</template>
