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
    <!-- 「确认是否执行」步骤内的修改记录（待执行免审批下的多次重新提交）：位于信息行之后、操作按钮之前 -->
    <ModifyRecordList
      v-if="flowData.flow_type === FlowMode.TYPE_PAUSE"
      :flow-data="flowData"
      :modify-records="modifyRecords"
      :ticket-detail="ticketData" />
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
      <!-- 待执行下提单人可从本步骤重新编辑原单，提交后按修改后的内容重新判断是否需审批 -->
      <BkButton
        v-if="isReEditable"
        class="w-88 ml-8 mt-12"
        @click="handleReEdit">
        {{ t('重新编辑') }}
      </BkButton>
    </template>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import { useUserProfile } from '@stores';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import ProcessApproveExce from '@views/ticket-center/common/action-confirm/ProcessApproveExce.vue';
  import { isTicketModifiable } from '@views/ticket-center/common/ticket-modify/registry';
  import useOpenTicketModify from '@views/ticket-center/common/ticket-modify/useOpenTicketModify';

  import { utcDisplayTime, utcTimeToSeconds } from '@utils';

  import ModifyRecordList from '../../flow-type-common/components/ModifyRecordList.vue';

  interface Props {
    data: FlowMode<unknown>['todos'][number];
    flowData: FlowMode<unknown>;
    // 改单记录；未传时（如内部确认待办）不展示步骤内修改记录
    modifyRecords?: TicketModifyRecordModel[];
    ticketData: TicketModel;
  }

  defineOptions({
    name: FlowMode.TODO_STATUS_TODO,
  });

  const props = withDefaults(defineProps<Props>(), {
    modifyRecords: () => [],
  });

  const { t } = useI18n();
  const { username } = useUserProfile();
  const openTicketModify = useOpenTicketModify();

  // 重新编辑入口只在待执行、提单人且单据类型已接入改单时出现，与改单页进入校验一致
  const isReEditable = computed(
    () =>
      props.ticketData.status === TicketModel.STATUS_TODO &&
      props.ticketData.creator === username &&
      isTicketModifiable(props.ticketData.ticket_type),
  );

  const handleReEdit = () => {
    openTicketModify(props.ticketData, TicketModifyRecordModel.MODE_RE_EDIT);
  };
</script>
