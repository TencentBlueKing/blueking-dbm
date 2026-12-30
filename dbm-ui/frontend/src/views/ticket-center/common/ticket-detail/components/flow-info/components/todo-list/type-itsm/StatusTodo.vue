<template>
  <div>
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
    <div
      class="mt-12"
      style="color: #979ba5">
      {{ utcDisplayTime(data.done_at) }}
    </div>
    <div
      v-if="isCanOperation"
      class="mt-12">
      <ProcessPass
        v-if="ticketData.hasAction('APPROVE_TICKET')"
        :data="ticketData"
        :todo-data="data">
        <BkButton
          class="w-88"
          theme="primary">
          {{ t('通过') }}
        </BkButton>
      </ProcessPass>
      <ProcessRefuse
        v-if="ticketData.hasAction('REFUSE_TICKET')"
        :data="ticketData"
        :todo-data="data">
        <BkButton
          class="w-88 ml-8"
          theme="danger">
          {{ t('拒绝') }}
        </BkButton>
      </ProcessRefuse>
      <BkButton
        v-if="ticketData.hasAction('MODIFY_ON_BEHALF') && isTicketModifiable(ticketData.ticket_type)"
        class="w-88 ml-8"
        @click="handleOnBehalf">
        {{ t('代为修改') }}
      </BkButton>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import ProcessPass from '@views/ticket-center/common/action-confirm/ProcessPass.vue';
  import ProcessRefuse from '@views/ticket-center/common/action-confirm/ProcessRefuse.vue';
  import { isTicketModifiable } from '@views/ticket-center/common/ticket-modify/registry';
  import useOpenTicketModify from '@views/ticket-center/common/ticket-modify/useOpenTicketModify';

  import { utcDisplayTime, utcTimeToSeconds } from '@utils';

  interface Props {
    data: FlowMode<unknown>['todos'][number];
    flowData: FlowMode<unknown>;
    ticketData: TicketModel;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();
  const openTicketModify = useOpenTicketModify();

  // 与后端审批权限同源，代为修改仍另受改单接入名单约束
  const isCanOperation = computed(
    () =>
      props.ticketData.hasAction('APPROVE_TICKET') ||
      props.ticketData.hasAction('REFUSE_TICKET') ||
      props.ticketData.hasAction('MODIFY_ON_BEHALF'),
  );

  const handleOnBehalf = () => {
    openTicketModify(props.ticketData, TicketModifyRecordModel.MODE_ON_BEHALF);
  };
</script>
