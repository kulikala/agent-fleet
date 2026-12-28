<script setup lang="ts">
// One row of the request table. A sizer row is an invisible row placed only to set the column widths
import OpChip from '../components/OpChip.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { tr } from '../lib/i18n'
import { renderInline } from '../lib/markdown'
import { opKind } from '../lib/words'

defineProps<{ o: any, sizer?: boolean }>()
const { openFresh, opDetail, opTarget, top } = useFleet()
</script>

<template>
  <tr :class="{ rowbtn: !sizer, sel: top && top.kind === 'op' && top.key === o.id }" :tabindex="sizer ? undefined : 0" @click="openFresh({ kind: 'op', key: o.id })" @keydown.enter.self="openFresh({ kind: 'op', key: o.id })">
    <td class="tabular-nums muted">{{ fmt(o.at) }}</td>
    <td class="max-w-[14em]"><w-tag v-if="opTarget(o).kind === 'runner'" as="button" :name="opTarget(o).key" @click.stop="openFresh({ kind: 'runner', key: opTarget(o).key })"></w-tag><button v-else-if="opTarget(o).kind" type="button" class="lnk cut max-w-full" :title="tr(opTarget(o).label)" @click.stop="openFresh({ kind: opTarget(o).kind, key: opTarget(o).key })">{{ tr(opTarget(o).label) }}</button><span v-else class="cut" :title="tr(opTarget(o).label)">{{ tr(opTarget(o).label) }}</span></td>
    <td class="font-bold">{{ opKind(o.kind) }}</td>
    <td class="max-w-[22em] muted"><span class="cut" :title="tr(opDetail(o))">{{ tr(opDetail(o)) }}</span></td>
    <td><op-chip :s="o.st"></op-chip></td>
    <td class="max-w-[24em] muted"><span class="cut" :title="tr(o.error || (o.st === 'asking' ? o.asking : o.result))" v-html="renderInline(tr(o.error || (o.st === 'asking' ? o.asking : o.result)))"></span></td>
  </tr>
</template>
