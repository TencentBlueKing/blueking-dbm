<template>
  <DbTimeLineItem>
    <template #icon>
      <div style="width: 10px; height: 10px; background: #ea3636; border-radius: 50%" />
    </template>
    <template #title>
      <slot name="title"> {{ data.flow_type_display }} </slot>
    </template>
    <template #content>
      <!-- 人工终止 -->
      <slot
        v-if="data.err_code !== 3"
        name="content">
        <I18nT
          keypath="n 已处理_c_耗时 t"
          scope="global">
          <bk-user-display-name :user-id="ticketDetail.updater" />
          <span style="color: #ea3636">{{ t('人工终止') }}</span>
          <CostTimer
            :is-timing="false"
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
      </slot>
      <ModifyRecordList
        :flow-data="data"
        :modify-records="modifyRecords"
        :ticket-detail="ticketDetail" />
      <!-- 系统自动终止 -->
      <template v-if="data.err_code === 3">
        <div class="mt-8">
          <span style="color: #ea3636">
            {{ t('系统自动终止（超过 n 小时未处理）', { n: data.context.expire_time_hours }) }}
          </span>
          <template v-if="data.url">
            <span> ，</span>
            <a
              :href="data.url"
              rel="noopener noreferrer"
              target="_blank">
              {{ t('查看详情') }}
            </a>
          </template>
        </div>
      </template>
      <div
        v-if="data.context.remark"
        style="margin-top: 12px; line-height: 16px; color: #63656e">
        <I18nT
          keypath="备注：c"
          scope="global">
          <span>{{ data.context.remark }}</span>
        </I18nT>
      </div>
      <RenderErrorMessage
        :data="data"
        :ticket-detail="ticketDetail" />
      <Abstract
        :data="data"
        :ticket-detail="ticketDetail" />
    </template>
    <template
      v-if="data.err_code === 3 || renderTodoList.length < 1"
      #desc>
      {{ data.updateAtDisplay }}
    </template>
  </DbTimeLineItem>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { type VNode } from 'vue';
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import type TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import CostTimer from '@components/cost-timer/CostTimer.vue';

  import { utcTimeToSeconds } from '@utils';

  import DbTimeLineItem from '../time-line/TimeLineItem.vue';

  import Abstract from './components/abstract/Index.vue';
  import ModifyRecordList from './components/ModifyRecordList.vue';
  import RenderErrorMessage from './components/render-error-message/Index.vue';

  interface Props {
    data: FlowMode<unknown, any>;
    modifyRecords: TicketModifyRecordModel[];
    ticketDetail: TicketModel<unknown>;
  }

  defineOptions({
    name: FlowMode.STATUS_TERMINATED,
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
