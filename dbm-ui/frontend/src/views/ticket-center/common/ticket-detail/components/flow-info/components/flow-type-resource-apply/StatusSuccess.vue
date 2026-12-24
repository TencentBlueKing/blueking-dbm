<template>
  <StatusSucceeded
    :data="data"
    :modify-records="modifyRecords"
    :ticket-detail="ticketDetail">
    <template #title>
      {{ data.flow_type_display }}
    </template>
    <template #content>
      <TodoList
        v-if="data.todos.length > 0"
        :data="data.todos"
        :flow-data="data"
        :modify-records="modifyRecords" />
      <span v-else>
        <I18nT
          keypath="m_耗时_t"
          scope="global">
          <span style="color: #2dcb56">{{ t('执行成功') }}</span>
          <CostTimer
            :is-timing="false"
            :start-time="utcTimeToSeconds(data.start_time)"
            :value="data.cost_time" />
        </I18nT>
      </span>
      <ResourceDetail
        class="mt-16"
        :resource-spec="resourceSpec"
        :ticket-detail="ticketDetail" />
    </template>
  </StatusSucceeded>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import type TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import { useEventBus } from '@hooks';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import { utcTimeToSeconds } from '@utils';

  import StatusSucceeded from '../flow-type-common/StatusSucceeded.vue';
  import TodoList from '../todo-list/Index.vue';

  import ResourceDetail from './components/ResourceDetail.vue';
  import type { IResouce } from './components/ResourceDetailHostTable.vue';

  interface Props {
    data: FlowMode;
    modifyRecords: TicketModifyRecordModel[];
    ticketDetail: TicketModel<{
      nodes: Record<string, IResouce[] | Record<string, IResouce>[]>;
    }>;
  }

  defineOptions({
    name: FlowMode.STATUS_SUCCEEDED,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();
  const eventBus = useEventBus();

  const resourceSpec = computed(() => {
    // 批量申请复用本组件，保留其带序号的资源分组展示
    if (props.data.flow_type !== FlowMode.TYPE_RESOURCE_APPLY) {
      return undefined;
    }
    return (props.data.details as { resource_spec?: Record<string, unknown> })?.resource_spec;
  });

  eventBus.emit('refreshTicketData');
</script>
