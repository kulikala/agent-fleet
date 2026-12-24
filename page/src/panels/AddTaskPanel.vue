<script setup lang="ts">
// Adding tasks: the text is sent as a request (`request`) to the agent. The agent adds tasks in line with the job definition and publishes the page again
import { computed } from 'vue'
import OpChip from '../components/OpChip.vue'
import { useFleet } from '../fleet'
import { t, tr } from '../lib/i18n'

const { back, cancelTaskReq, ops, push, sendTaskReq, tq } = useFleet()
const sent = computed(() => (tq.sent ? ops.value.find(o => o.id === tq.sent) : null))
</script>

<template>
<div v-if="!sent" class="tq-in">
  <label for="tq-in" class="alb">{{ t('ui.add_task.label') }}</label>
  <p id="tq-desc" class="anote">{{ t('ui.add_task.help') }}</p>
  <textarea id="tq-in" v-model="tq.text" class="field ftext" rows="5" :placeholder="t('ui.add_task.placeholder')" aria-describedby="tq-desc" @keydown.esc.stop="back()"></textarea>
  <div class="flex justify-end"><button type="button" class="ctl primary" :class="{ off: !tq.text.trim() }" :aria-disabled="!tq.text.trim()" @click="sendTaskReq()"><span><send :size="16"></send></span>{{ t('ui.add_task.send') }}</button></div>
</div>
<template v-else>
  <div class="flex flex-wrap items-center gap-2"><op-chip :s="sent.st"></op-chip><span class="muted">{{ sent.st === 'unsent' ? t('ui.add_task.unsent') : t('ui.add_task.sent') }}</span></div>
  <p class="m-0 mt-3 whitespace-pre-wrap break-words">{{ tr(sent.text) }}</p>
  <div class="ops mt-4 justify-end"><button type="button" class="ctl" @click="push({ kind: 'op', key: sent.id })">{{ t('ui.add_task.details') }}</button><button type="button" class="ctl primary" @click="cancelTaskReq()"><span><list-plus :size="16"></list-plus></span>{{ t('ui.add_task.another') }}</button></div>
</template>
</template>
