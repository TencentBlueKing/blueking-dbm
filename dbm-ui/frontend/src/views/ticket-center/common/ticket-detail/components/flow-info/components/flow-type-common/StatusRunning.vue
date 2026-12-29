<template>
  <DbTimeLineItem>
    <template #icon>
      <DbIcon
        class="rotate-loading"
        style="font-size: 14px; color: #3a84ff"
        svg
        type="loading-tubiao" />
    </template>
    <template #title>
      <slot name="title">
        {{ data.flow_type_display }}
      </slot>
    </template>
    <template #content>
      <slot name="content">
        <TodoList
          v-if="renderTodoList.length > 0"
          :data="renderTodoList"
          :flow-data="data"
          :modify-records="modifyRecords" />
        <span v-else>
          <I18nT
            keypath="m_耗时_t"
            scope="global">
            <span style="color: #3a84ff">{{ t('执行中') }}</span>
            <CostTimer
              is-timing
              :start-time="utcTimeToSeconds(data.start_time)"
              :value="data.cost_time" />
          </I18nT>
          <template v-if="data.url">
            <span> ，</span>
            <a
              :href="data.url"
              rel="noopener noreferrer"
              target="_blank">
              {{ t('查看详情') }}
            </a>
          </template>
        </span>
      </slot>
      <!-- 「确认是否执行」步骤的记录由待办组件展示在信息行与操作按钮之间，这里不重复渲染 -->
      <ModifyRecordList
        v-if="data.flow_type !== FlowMode.TYPE_PAUSE"
        :flow-data="data"
        :modify-records="modifyRecords"
        :ticket-detail="ticketDetail" />
      <RenderErrorMessage
        v-if="data.err_msg"
        :data="data"
        :flow-type="data.flow_type"
        :ticket-detail="ticketDetail" />
      <Abstract
        :data="data"
        :ticket-detail="ticketDetail" />
    </template>
  </DbTimeLineItem>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import type { VNode } from 'vue';
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import type TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import { utcTimeToSeconds } from '@utils';

  import DbTimeLineItem from '../time-line/TimeLineItem.vue';
  import TodoList from '../todo-list/Index.vue';

  import Abstract from './components/abstract/Index.vue';
  import ModifyRecordList from './components/ModifyRecordList.vue';
  import RenderErrorMessage from './components/render-error-message/Index.vue';

  interface Props {
    data: FlowMode<unknown, any>;
    modifyRecords: TicketModifyRecordModel[];
    ticketDetail: TicketModel<unknown>;
  }

  defineOptions({
    name: FlowMode.STATUS_RUNNING,
  });

  const props = defineProps<Props>();

  defineSlots<{
    content: () => VNode;
    title: () => VNode;
  }>();

  const { t } = useI18n();

  const renderTodoList = computed(() =>
    _.filter(props.data.todos, (item) => item.type !== FlowMode.TODO_TYPE_INNER_FAILED),
  );
</script>
