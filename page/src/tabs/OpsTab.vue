<script setup lang="ts">
// Request log: the requests sent from this page and whether they were accepted and applied. If some have not reached the session,
// a text to copy them all at once is shown
import { computed, ref } from 'vue'
import EmptyBox from '../components/EmptyBox.vue'
import VList from '../components/VList.vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { lang, msg, t, tr } from '../lib/i18n'
import { conn } from '../lib/send'
import { widestBy } from '../lib/widest'
import { opKind, opState } from '../lib/words'
import OpRow from './OpRow.vue'

const { closed, doneOps, openOps, opDetail, opTarget, ops, paste, resendAll, toCopy, top, unsent } = useFleet()
// The rows that set the column widths. Text lengths are remembered per row, so they are measured again when the language changes
const pick = computed(() => {
  lang.value
  return widestBy(o => [fmt(o.at), tr(opTarget(o).label), opKind(o.kind), tr(opDetail(o)), opState(o.st).label, tr(o.error || (o.st === 'asking' ? o.asking : o.result))])
})
// Why the requests were not sent and what to do, as one message per situation
const why = computed(() => {
  if (conn.role === 'commenter') return conn.mode === 'db' ? t('ui.ops_tab.why_commenter_db') : t('ui.ops_tab.why_commenter_no_db')
  if (unsent.value.length === toCopy.value.length) return conn.mode === 'db' ? t('ui.ops_tab.why_unsent_db') : t('ui.ops_tab.why_unsent_no_db')
  return t('ui.ops_tab.why_no_response')
})
const box = ref<HTMLTextAreaElement | null>(null)
const copied = ref<any>('')
// Copy the text. In a view where the clipboard is unavailable, select the text and let the person copy it by hand
async function copy () {
  try { await navigator.clipboard.writeText(paste.value); copied.value = conn.role === 'commenter' ? msg('ui.ops_tab.copied_owner') : msg('ui.ops_tab.copied_agent') } catch {
    box.value?.focus(); box.value?.select()
    copied.value = msg('ui.ops_tab.selected')
  }
}
</script>

<template>
<div class="pane">
  <div v-xfade class="cbar xf"><span class="cmeta">{{ t('ui.ops_tab.open_count', { count: openOps.length }) }}</span><span class="cmeta">{{ t('ui.ops_tab.done_count', { count: doneOps.length }) }}</span></div>
  <div class="pbody"><div class="mx-auto max-w-[1240px] p-4 md:p-6">
  <div v-if="closed" class="banner"><span><circle-minus :size="16"></circle-minus></span><span>{{ t('ui.ops_tab.closed') }}</span></div>
  <template v-if="toCopy.length">
    <h2 class="sec">{{ conn.role === 'commenter' ? t('ui.ops_tab.waiting_comments', { count: toCopy.length }) : t('ui.ops_tab.undelivered', { count: toCopy.length }) }}</h2>
    <p class="m-0 mb-2 text-[13px] muted" role="status">{{ why }}</p>
    <textarea ref="box" class="paste" readonly :value="paste" :aria-label="t('ui.ops_tab.paste_label')" @focus="($event.target as HTMLTextAreaElement).select()"></textarea>
    <div class="mt-2 mb-8 flex flex-wrap items-center gap-3"><button type="button" class="ctl primary" @click="copy()"><span><clipboard-copy :size="16"></clipboard-copy></span>{{ t('ui.ops_tab.copy') }}</button><button v-if="unsent.length && conn.mode === 'db'" type="button" class="ctl" :title="t('ui.ops_tab.resend_title')" @click="resendAll()"><span><send :size="16"></send></span>{{ t('ui.ops_tab.resend') }}</button><span class="text-[13px] muted" role="status">{{ tr(copied) }}</span></div>
  </template>
  <empty-box v-if="!ops.length" icon="MousePointerClick" :title="t('ui.ops_tab.empty_title')" :text="closed ? t('ui.ops_tab.empty_closed') : conn.role === 'commenter' ? t('ui.ops_tab.empty_commenter') : conn.role === 'viewer' ? t('ui.ops_tab.empty_viewer') : t('ui.ops_tab.empty_owner')"></empty-box>
  <template v-for="g in [{ id: 'open', title: t('ui.ops_tab.open_title'), list: openOps, empty: t('ui.ops_tab.open_empty'), text: t('ui.ops_tab.open_text') }, { id: 'done', title: t('ui.ops_tab.done_title'), list: doneOps, empty: t('ui.ops_tab.done_empty'), text: t('ui.ops_tab.done_text') }]" :key="g.id">
    <template v-if="ops.length">
      <h2 class="sec" :class="{ 'mt-8': g.id === 'done' }">{{ t('ui.ops_tab.section', { title: g.title, count: g.list.length }) }}</h2>
      <empty-box v-if="!g.list.length" sm ok icon="CircleCheck" :title="g.empty" :text="g.text"></empty-box>
      <template v-else>
        <div v-xfade class="tframe xf">
          <table class="tbl even">
            <thead>
              <tr>
                <th>{{ t('ui.ops_tab.col_time') }}</th>
                <th>{{ t('ui.ops_tab.col_target') }}</th>
                <th>{{ t('ui.ops_tab.col_request') }}</th>
                <th>{{ t('ui.ops_tab.col_detail') }}</th>
                <th>{{ t('ui.ops_tab.col_state') }}</th>
                <th>{{ t('ui.ops_tab.col_result') }}</th>
              </tr>
            </thead>
            <v-list tag="tbody" :items="g.list" :item-key="o => o.id" :sel="top?.kind === 'op' ? g.list.findIndex(o => o.id === top.key) : -1"><template #default="{ item }"><op-row :o="item"></op-row></template></v-list>
            <tbody class="sizer" aria-hidden="true" inert><op-row v-for="o in pick(g.list)" :key="o.id" :o="o" sizer></op-row></tbody>
          </table>
        </div>
      </template>
    </template>
  </template>
</div></div></div>
</template>
