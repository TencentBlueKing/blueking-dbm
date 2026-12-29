<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<!-- 待执行下重新提交且改后需审批：后端把原「确认是否执行」节点置为跳过，标题下展示改单出口与本次变更对比；
     其它原因被跳过的「确认是否执行」节点（如数据校验一致时跳过人工确认）沿用通用跳过展示 -->
<template>
  <StatusSkipped
    :data="data"
    :modify-records="modifyRecords"
    :ticket-detail="ticketDetail">
    <template #title>
      <I18nT
        keypath="确认是否执行 n"
        scope="global">
        {{ data.flow_type_display }}
      </I18nT>
    </template>
    <template
      v-if="reEditRecord"
      #content>
      <ProcessedLine
        :cost-time="data.cost_time"
        exit-color="#63656e"
        :exit-text="t('重新提交')"
        :operator="reEditRecord.operator"
        :operators="pauseOperators"
        :start-time="utcTimeToSeconds(data.start_time)" />
      <SummaryModifyRecord
        v-if="summaryRecord"
        :record="summaryRecord"
        :ticket-detail="ticketDetail" />
      <!-- 本组件不渲染已关闭的待办；有待办时公共外壳不显示底部时间，已结束时间在此展示 -->
      <div
        v-if="hasRenderTodo"
        class="mt-12"
        style="color: #979ba5">
        {{ data.updateAtDisplay }}
      </div>
    </template>
  </StatusSkipped>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import { utcTimeToSeconds } from '@utils';

  import ProcessedLine from '../components/ProcessedLine.vue';
  import SummaryModifyRecord from '../components/SummaryModifyRecord.vue';
  import { getSummaryRecord } from '../components/summaryRecord';
  import StatusSkipped from '../flow-type-common/StatusSkipped.vue';

  interface Props {
    data: FlowMode<unknown, any>;
    modifyRecords: TicketModifyRecordModel[];
    ticketDetail: TicketModel<unknown>;
  }

  defineOptions({
    name: FlowMode.STATUS_SKIPPED,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  // 接口顺序即版本递增，取本步骤最后一条重新编辑记录：它才是结束该步骤的那次处理
  const reEditRecord = computed(() =>
    _.findLast(
      props.modifyRecords,
      (item) => item.flow_id === props.data.id && item.mode === TicketModifyRecordModel.MODE_RE_EDIT,
    ),
  );

  // 本步骤待办的处理人集合，展示协助人时去掉实际处理人（PAUSE 待办的处理人即提单人）
  const pauseOperators = computed(
    () => props.data.todos.find((item) => item.type === FlowMode.TODO_TYPE_APPROVE)?.operators || [],
  );

  // 与公共外壳的 desc 显示条件一致：有待办（排除内部失败待办）时底部不显示时间
  const hasRenderTodo = computed(() => props.data.todos.some((item) => item.type !== FlowMode.TODO_TYPE_INNER_FAILED));

  // 只有这一次重新提交时，变更对比并入主摘要，记录块不再重复展示
  const summaryRecord = computed(() => getSummaryRecord(props.data, props.modifyRecords));
</script>
