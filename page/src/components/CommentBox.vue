<script setup lang="ts">
// Comments to the agent: the list of sent comments and the input. A comment is sent as a `comment` request and read by the agent running this job.
// `list` holds the comments to show (rows of the request list); `target` is what the comment is about (`key` is the request's target, `label` its display name).
// A comment from someone other than the owner gets a note that it arrives when the owner's session next runs.
// On narrow screens the input is folded to one line and expands when pressed. Pressing outside while empty folds it again; a draft keeps it open. No input on a closed run
import { onMounted, onUnmounted, ref } from 'vue'
import { useFleet } from '../fleet'
import { fmt } from '../lib/format'
import { t, tr } from '../lib/i18n'
import { renderMarkdown } from '../lib/markdown'
import { conn } from '../lib/send'
import OpChip from './OpChip.vue'

defineProps<{ list: any[], target: { key: string, label: string } }>()
const { back, canComment, closed, draft, push, sendComment } = useFleet()
const box = ref<HTMLElement | null>(null)
const open = ref(false)
const mq = window.matchMedia('(max-width: 800px)')
const narrow = ref(mq.matches)
const onMq = () => { narrow.value = mq.matches }
const onDoc = (e: Event) => { if (open.value && !box.value?.contains(e.target as Node) && !draft.value.trim()) open.value = false }
onMounted(() => { document.addEventListener('pointerdown', onDoc); mq.addEventListener('change', onMq) })
onUnmounted(() => { document.removeEventListener('pointerdown', onDoc); mq.removeEventListener('change', onMq) })
</script>

<template>
  <div class="csec"><h3 class="sec aux">{{ t('ui.comment_box.heading', { count: list.length }) }}</h3><p v-if="!list.length" class="muted">{{ t('ui.comment_box.empty') }}</p><ul v-else class="clist"><li v-for="c in list" :key="c.id" class="citem rowbtn" tabindex="0" @click="push({ kind: 'op', key: c.id })" @keydown.enter.self="push({ kind: 'op', key: c.id })"><div class="ch"><span class="tabular-nums">{{ fmt(c.at) }}</span><op-chip class="cstat" :s="c.st"></op-chip></div><p class="ct">{{ c.text }}</p><div v-if="c.st === 'asking' || (c.result && c.st !== 'accepted')" class="ct md muted" v-html="renderMarkdown(tr(c.st === 'asking' ? c.asking : c.result))"></div></li></ul></div>
  <div v-if="canComment" ref="box" class="cmtbox" :class="{ fold: narrow && !open && !draft.trim() }" @focusin="open = true"><label class="dk" for="cmt-in"><message-square :size="14" />{{ t('ui.comment_box.label') }}</label><textarea id="cmt-in" v-model="draft" class="field cmt-in" rows="3" :placeholder="narrow ? t('ui.comment_box.placeholder_short') : t('ui.comment_box.placeholder')" @keydown.esc.stop="back()"></textarea><div class="cfoot"><span class="hint">{{ t('ui.comment_box.target', { target: target.label }) }}<template v-if="conn.role === 'commenter'"><br>{{ t('ui.comment_box.guest_note') }}</template></span><button type="button" class="ctl primary" :class="{ off: !draft.trim() }" :aria-disabled="!draft.trim()" @click="sendComment(target)"><span><send :size="14" /></span>{{ t('ui.comment_box.send') }}</button></div></div>
  <p v-else-if="!closed && conn.role === 'viewer'" class="muted">{{ t('ui.comment_box.view_only') }}</p>
</template>
