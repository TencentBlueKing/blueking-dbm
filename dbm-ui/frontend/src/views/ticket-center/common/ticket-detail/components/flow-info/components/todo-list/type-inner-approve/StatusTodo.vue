<template>
  <div>
    <I18nT
      keypath="m_耗时_t"
      scope="global">
      <span style="color: #ff9c01">{{ t('待继续') }}</span>
      <CostTimer
        :is-timing="false"
        :start-time="utcTimeToSeconds(data.done_at)"
        :value="data.cost_time" />
    </I18nT>
    <template v-if="flowData.url">
      <span> ，</span>
      <a
        :href="flowData.url"
        rel="noopener noreferrer"
        target="_blank">
        {{ t('查看详情') }}
      </a>
    </template>
    <div
      class="mt-12"
      style="color: #979ba5">
      {{ utcDisplayTime(data.done_at) }}
    </div>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import { utcDisplayTime, utcTimeToSeconds } from '@utils';

  interface Props {
    data: FlowMode<unknown>['todos'][number];
    flowData: FlowMode<unknown>;
  }

  defineProps<Props>();

  const { t } = useI18n();
</script>
