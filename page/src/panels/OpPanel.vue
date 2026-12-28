<script setup lang="ts">
// Request details: kind, state, target, content, result and times. A request that has not reached the session also shows the text to paste for it. It can be cancelled while there is no reply
import { computed } from 'vue'
import OpChip from '../components/OpChip.vue'
import WTag from '../components/WTag.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { renderMarkdown } from '../lib/markdown'
import { opKind, opState } from '../lib/words'

const { ago, cancelOp, go, opDetail, opTarget, pasteOf, pOp, push, stack, toCopy } = useFleet()
const tg = computed(() => opTarget(pOp.value))
function toOps () { stack.value = []; go('ops') }
</script>

<template>
<div class="flex flex-wrap items-center gap-2"><span class="ktag">{{ opKind(pOp.kind) }}</span><op-chip :s="pOp.st"></op-chip></div>
<p class="ev-desc mt-2">{{ opState(pOp.st).desc }}</p>
<dl class="kv mt-3">
  <dt>{{ t('ui.op_panel.target') }}</dt><dd><w-tag v-if="tg.kind === 'runner'" as="button" :name="tg.key" @click="push({ kind: 'runner', key: tg.key })"></w-tag><button v-else-if="tg.kind" type="button" class="lnk text-left" @click="push({ kind: tg.kind, key: tg.key })">{{ tr(tg.label) }}</button><span v-else>{{ tr(tg.label) || '—' }}</span></dd>
  <template v-if="opDetail(pOp)"><dt>{{ t('ui.op_panel.content') }}</dt><dd class="whitespace-pre-wrap break-words">{{ tr(opDetail(pOp)) }}</dd></template>
  <dt>{{ pOp.st === 'asking' ? t('ui.op_panel.asking') : t('ui.op_panel.result') }}</dt><dd class="break-words"><div v-if="!pOp.error && (pOp.st === 'asking' || pOp.result)" class="md" v-html="renderMarkdown(tr(pOp.st === 'asking' ? pOp.asking : pOp.result))"></div><template v-else>{{ tr(pOp.error) || (pOp.st === 'requested' ? t('ui.op_panel.waiting_accept') : pOp.st === 'draft' ? t('ui.fleet.mark.draft_title') : pOp.st === 'unsent' ? t('ui.op_panel.unsent') : t('ui.op_panel.not_entered')) }}</template></dd>
  <template v-if="pOp.waiting && pOp.waiting.length"><dt>{{ t('ui.op_panel.waiting_hosts') }}</dt><dd>{{ pOp.waiting.join(t('ui.common.list_sep')) }}</dd></template>
  <template v-if="pOp.st !== 'draft'"><dt>{{ t('ui.op_panel.sent_at') }}</dt><dd class="tabular-nums">{{ t('ui.op_panel.time_ago', { time: fmt(pOp.at), ago: ago(pOp.at) }) }}</dd></template>
  <template v-if="pOp.taken_at"><dt>{{ t('ui.op_panel.taken_at') }}</dt><dd class="tabular-nums">{{ pOp.host ? t('ui.op_panel.taken_host', { time: fmt(pOp.taken_at), host: pOp.host }) : fmt(pOp.taken_at) }}</dd></template>
  <template v-if="pOp.closed_at"><dt>{{ t('ui.op_panel.closed_at') }}</dt><dd class="tabular-nums">{{ fmt(pOp.closed_at) }}</dd></template>
  <dt>{{ t('ui.op_panel.id') }}</dt><dd class="break-all text-[12px]">{{ pOp.id }}</dd>
</dl>
<div v-if="['draft', 'unsent', 'requested'].includes(pOp.st)" class="ops mt-4"><button type="button" class="ctl" :title="t('ui.op_panel.cancel_title')" @click="cancelOp(pOp)"><span><x :size="16"></x></span>{{ t('ui.op_panel.cancel') }}</button></div>
<template v-if="toCopy.some(o => o.id === pOp.id)">
  <h3 class="sec aux">{{ t('ui.op_panel.paste') }}</h3>
  <textarea class="paste" readonly :value="tr(pasteOf([pOp]))" :aria-label="t('ui.op_panel.paste')" @focus="($event.target as HTMLTextAreaElement).select()"></textarea>
  <div class="ops mt-2"><button type="button" class="ctl" @click="toOps()"><span><mouse-pointer-click :size="16"></mouse-pointer-click></span>{{ t('ui.op_panel.with_others') }}</button></div>
</template>
</template>
