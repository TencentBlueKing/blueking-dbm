<template>
  <div>
    <div class="mt-12">
      <I18nT
        keypath="处理人_p"
        scope="global">
        <bk-user-display-name :user-id="data.operators.join(',')" />
      </I18nT>
      <I18nT
        v-if="ticketData.todo_helpers.length > 0"
        keypath="_协助人_p"
        scope="global">
        <bk-user-display-name :user-id="ticketData.todo_helpers.join(',')" />
      </I18nT>
      <I18nT
        keypath="_耗时_t"
        scope="global">
        <CostTimer
          is-timing
          :start-time="utcTimeToSeconds(flowData.start_time)"
          :value="flowData.cost_time" />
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
    </div>
    <div
      v-if="data.done_at"
      class="mt-12"
      style="color: #979ba5">
      {{ utcDisplayTime(data.done_at) }}
    </div>
    <template v-if="data.operators.includes(username) || ticketData.todo_helpers.includes(username)">
      <ProcessApproveExce
        :data="ticketData"
        :todo-data="data">
        <BkButton
          class="w-88 mt-12"
          theme="primary">
          {{ t('确认执行') }}
        </BkButton>
      </ProcessApproveExce>
    </template>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import TicketModel from '@services/model/ticket/ticket';

  import { useUserProfile } from '@stores';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import ProcessApproveExce from '@views/ticket-center/common/action-confirm/ProcessApproveExce.vue';

  import { utcDisplayTime, utcTimeToSeconds } from '@utils';

  interface Props {
    data: FlowMode<unknown>['todos'][number];
    flowData: FlowMode<unknown>;
    ticketData: TicketModel;
  }

  defineOptions({
    name: FlowMode.TODO_STATUS_TODO,
  });

  defineProps<Props>();

  const { t } = useI18n();
  const { username } = useUserProfile();
</script>
