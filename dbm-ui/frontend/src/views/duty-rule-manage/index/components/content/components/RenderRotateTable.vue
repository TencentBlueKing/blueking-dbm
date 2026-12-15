<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License athttps://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<template>
  <div class="render-rotate-table-title">
    {{ t('轮值表') }}
  </div>
  <PrimaryTable
    :data="tableData"
    max-height="300"
    row-key="dateTime"
    @scroll="handleScroll">
    <TableColumn
      col-key="dateTime"
      :min-width="120"
      :title="t('日期')">
      <template #default="{ row: rowData }: { row: RowData }">
        <div class="date">
          {{ rowData.dateTime }}
          <MiniTag
            v-if="rowData.dateTime === dayjs(new Date()).format('YYYY-MM-DD')"
            :content="t('今日')"
            theme="info" />
        </div>
      </template>
    </TableColumn>
    <TableColumn
      col-key="timeRange"
      :min-width="200"
      :title="t('时段')">
      <template #default="{ row: rowData }: { row: RowData }">
        {{ rowData.timeRange.join(',') }}
      </template>
    </TableColumn>
    <TableColumn
      col-key="peoples"
      :title="t('轮值人员')">
      <template #default="{ row: rowData }: { row: RowData }">
        <bk-user-display-name :user-id="rowData.peoples.join(',')" />
      </template>
    </TableColumn>
  </PrimaryTable>
</template>

<script setup lang="tsx">
  import dayjs from 'dayjs';
  import { useI18n } from 'vue-i18n';

  import type { DutyCustomItem, DutyCycleItem } from '@services/model/monitor/duty-rule';
  import DutyRuleModel from '@services/model/monitor/duty-rule';

  import MiniTag from '@components/mini-tag/index.vue';

  import { getDiffDays } from '@utils';

  interface Props {
    data: DutyRuleModel;
  }

  interface RowData {
    dateTime: string;
    peoples: string[];
    timeRange: string[];
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const isShowAllData = ref(false);

  // 完整轮值表（未截断）
  const allTableData = computed<RowData[]>(() => {
    if (props.data.category === 'regular') {
      // 自定义轮值
      return (props.data.duty_arranges as DutyCustomItem[]).map((item) => ({
        dateTime: item.date,
        peoples: item.members,
        timeRange: item.work_times.map((data) => data.replace('--', '~')),
      }));
    }
    // 周期轮值
    const startDate = props.data.effective_time.split(' ')[0];
    const endDate = props.data.end_time.split(' ')[0];
    let dateArr = getDiffDays(startDate, endDate);
    const dutyArranges = props.data.duty_arranges as DutyCycleItem[];
    if (dutyArranges[0].work_type !== 'daily') {
      // 按周
      dateArr = dateArr.filter((item) => {
        let weekday = dayjs(item).day() as number;
        weekday = weekday === 0 ? 7 : weekday;
        if (dutyArranges[0].work_days.includes(weekday)) {
          return true;
        }
        return false;
      });
    }
    // 周期轮值的 duty_arranges 只有一条规则，需按日期逐天展开排班
    // 算法与后端 DutyRule.person_schedule 一致：人员首尾相接成链，第 index 个值班日从 (index // duty_day * duty_number) % 人数 开始取 duty_number 人
    const { duty_day: dutyDay, duty_number: dutyNumber, members, work_times: workTimes } = dutyArranges[0];
    if (!members.length) {
      return [];
    }
    const persons = [...members, ...members.slice(0, -1)];
    const timeRange = workTimes.map((data) => data.replace('--', '~'));
    return dateArr.map((dateTime, index) => {
      const start = (Math.floor(index / Math.max(dutyDay, 1)) * dutyNumber) % members.length;
      return {
        dateTime,
        peoples: persons.slice(start, start + dutyNumber),
        timeRange,
      };
    });
  });

  const tableData = computed(() => (isShowAllData.value ? allTableData.value : allTableData.value.slice(0, 8)));

  const handleScroll = ({ e }: { e: Event }) => {
    const target = e.target as HTMLElement;
    if (target.scrollTop + target.clientHeight >= target.scrollHeight) {
      handleScrollToBottom();
    }
  };

  const handleScrollToBottom = () => {
    if (allTableData.value.length > 8) {
      isShowAllData.value = true;
    }
  };
</script>
<style lang="less" scoped>
  .render-rotate-table-title {
    margin-top: 10px;
    margin-bottom: 17px;
    font-weight: 700;
    color: #313238;
  }
</style>
