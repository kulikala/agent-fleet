<script setup lang="ts">
// The Fleet state on the top bar and the “items to check” button. They sit in different places on wide and narrow screens, so the same pair is rendered in two places
import { useFleet } from '../fleet'
import { t } from '../lib/i18n'
import RunState from './RunState.vue'

const { alertBump, alerts, fleetMeta, go, goAlerts } = useFleet()
</script>

<template>
  <button type="button" class="fchip" :title="t('ui.fleet_status.state_title')" @click="go('control')"><RunState :m="fleetMeta" /></button><button v-if="alerts.length" type="button" class="falert " :title="t('ui.fleet_status.alerts_title', { count: alerts.length })" @click="goAlerts()"><span class="al-ic" :class="{ bump: alertBump }" aria-hidden="true"><triangle-alert :size="14" /></span>{{ t('ui.fleet_status.alerts', { count: alerts.length }) }}</button>
</template>
