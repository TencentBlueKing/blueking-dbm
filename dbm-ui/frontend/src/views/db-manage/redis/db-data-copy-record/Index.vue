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
  <div
    ref="pageRef"
    class="redis-data-copy-record-page">
    <BkAlert
      closable
      theme="info"
      :title="t('数据复制记录：数据复制记录提供数据复制后相关操作')" />
    <div class="top-operate">
      <DbInput
        v-model.trim="searchValue"
        clearable
        :placeholder="t('请输入集群名称')"
        style="width: 500px; margin-bottom: 16px"
        type="search"
        @clear="handleClickSearch"
        @enter="handleClickSearch" />
      <DatePicker
        v-model="dateTimeRange"
        behavior="normal"
        :disabled="false"
        :version="2"
        @update:model-value="handleValueChange" />
    </div>
    <DbTable
      ref="tableRef"
      :container-height="tableContainerHeight"
      :data-source="getRedisDTSHistoryJobs"
      releate-url-query
      row-key="id"
      @clear-search="handleClearSearch">
      <TableColumn
        col-key="src_cluster"
        fixed="left"
        :min-width="220"
        :title="t('源集群')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <BkButton
            text
            theme="primary"
            @click="handleClickOpenTransferDetail(row)">
            {{ row.src_cluster }}
          </BkButton>
        </template>
      </TableColumn>
      <TableColumn
        col-key="dst_cluster"
        :min-width="220"
        :title="t('目标集群')" />
      <TableColumn
        col-key="dts_copy_type"
        :min-width="120"
        :title="t('复制类型')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          {{ copyTypesMap[row.dts_copy_type] || row.dts_copy_type || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="key_white_regex"
        :min-width="240"
        :title="t('包含 key')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <TagBlock :data="row.key_white_regex ? row.key_white_regex.split('\n') : []" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="key_black_regex"
        :min-width="240"
        :title="t('排除 key')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <TagBlock :data="row.key_black_regex ? row.key_black_regex.split('\n') : []" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="bill_id"
        :min-width="120"
        :title="t('关联单据')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <RouterLink
            v-if="row.bill_id"
            target="_blank"
            :to="{
              name: 'bizTicketManage',
              params: {
                ticketId: row.bill_id,
              },
            }">
            {{ row.bill_id }}
          </RouterLink>
          <span v-else>--</span>
        </template>
      </TableColumn>
      <TableColumn
        col-key="update_time"
        :title="t('最近一次修复单')"
        :width="180">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          {{ row.updateTimeDisplay }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="status"
        :min-width="120"
        :title="t('状态')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <ExecuteStatus :type="row.status" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="create_time"
        :title="t('创建时间')"
        :width="180">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          {{ row.createTimeDisplay }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="row-operation"
        fixed="right"
        :min-width="180"
        :title="t('操作')">
        <template #default="{ row }: { row: RedisDSTHistoryJobModel }">
          <BkButton
            v-if="isRecopyVisible(row)"
            text
            theme="primary"
            @click="handleClickRecopy(row)">
            {{ t('重新复制') }}
          </BkButton>
          <template v-else>
            <BkButton
              :disabled="!isDisconnectAvailable(row)"
              text
              theme="primary"
              @click="handleClickDisconnectSync(row)">
              {{ t('断开同步') }}
            </BkButton>
            <BkButton
              class="ml-8"
              :disabled="!isDataCheckAndRepairAvailable(row)"
              text
              theme="primary"
              @click="handleClickDataCheckAndRepair(row)">
              {{ t('数据校验与修复') }}
            </BkButton>
          </template>
        </template>
      </TableColumn>
    </DbTable>
    <DataCopyTransferDetail
      :data="currentActiveRow"
      :is-show="isShowDataCopyTransferDetail"
      @on-close="handleCloseTransferDetail" />
  </div>
</template>

<script setup lang="ts">
  import { InfoBox } from 'bkui-vue';
  import type { Dayjs } from 'dayjs';
  import { useI18n } from 'vue-i18n';
  import { useRoute, useRouter } from 'vue-router';

  import DatePicker, { DateRange, type DateValue } from '@blueking/date-picker';

  import RedisDSTHistoryJobModel, { CopyModes, TransmissionTypes } from '@services/model/redis/redis-dst-history-job';
  import { getRedisDTSHistoryJobs, setJobDisconnectSync } from '@services/source/redisDts';

  import { TicketTypes } from '@common/const';

  import DbTable from '@components/db-table/IndexNew.vue';
  import TagBlock from '@components/tag-block/Index.vue';

  import { useEventListener, useResizeObserver } from '@vueuse/core';

  import DataCopyTransferDetail from './components/DataCopyTransferDetail.vue';
  import ExecuteStatus from './components/ExecuteStatus.vue';

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();

  const datePickerFormat = 'YYYY-MM-DDTHH:mm:ssZ';

  const generateUTCDateTime = (value?: [string, string]) =>
    new DateRange(value ? value : dateTimeRange.value, datePickerFormat)
      .toEmitValue()[1]
      .map((item) => item.formatText) as [string, string];

  const queryClusterName = typeof route.query.cluster_name === 'string' ? route.query.cluster_name : '';
  const queryStartTime = typeof route.query.start_time === 'string' ? route.query.start_time : '';
  const queryEndTime = typeof route.query.end_time === 'string' ? route.query.end_time : '';

  const tableRef = useTemplateRef('tableRef');
  const pageRef = useTemplateRef('pageRef');
  const searchValue = ref(queryClusterName);
  const tableContainerHeight = ref(0);
  const dateTimeRange = ref<[string, string]>(
    queryStartTime && queryEndTime ? [queryStartTime, queryEndTime] : ['now-30d/d', 'now'],
  );
  const dateTimeRangeUTC = ref<[string, string]>(
    queryStartTime && queryEndTime ? [queryStartTime, queryEndTime] : generateUTCDateTime(),
  );
  const isShowDataCopyTransferDetail = ref(false);
  const currentActiveRow = ref<RedisDSTHistoryJobModel>();
  const searchTimer = ref();

  const copyTypesMap = {
    [CopyModes.COPY_FROM_ROLLBACK_INSTANCE]: t('构造实例至业务内'),
    [CopyModes.COPY_FROM_ROLLBACK_TEMP]: t('从回滚临时环境复制数据'),
    [CopyModes.CROSS_BISNESS]: t('跨业务'),
    [CopyModes.INTRA_BISNESS]: t('业务内'),
    [CopyModes.INTRA_TO_THIRD]: t('业务内至第三方'),
    [CopyModes.SELFBUILT_TO_INTRA]: t('自建集群至业务内'),
    REDIS_CLUSTER_SHARD_NUM_UPDATE: t('集群分片变更'),
    REDIS_CLUSTER_TYPE_UPDATE: t('集群类型变更'),
  };

  const fetchTableData = () => {
    tableRef.value!.fetchData({
      ...(searchValue.value ? { cluster_name: searchValue.value } : {}),
      end_time: dateTimeRangeUTC.value[1],
      start_time: dateTimeRangeUTC.value[0],
    });
  };

  // 同步 watcher 保证清空/回车时能取消同一次操作里挂起的防抖定时器，避免重复请求
  watch(
    searchValue,
    () => {
      clearTimeout(searchTimer.value);
      searchTimer.value = setTimeout(() => {
        fetchTableData();
      }, 200);
    },
    { flush: 'sync' },
  );

  // 工具箱外层 ScrollFaker 已提供滚动容器，按容器实际剩余高度传入 DbTable 的 container-height
  const updateTableHeight = () => {
    const pageEl = pageRef.value;
    const tableEl = pageEl?.querySelector<HTMLElement>('.db-table');
    const scrollContentEl = pageEl?.closest('.scroll-faker-content') as HTMLElement | null;
    if (!pageEl || !tableEl || !scrollContentEl) {
      return;
    }
    const offsetTop =
      tableEl.getBoundingClientRect().top - scrollContentEl.getBoundingClientRect().top + scrollContentEl.scrollTop;
    const availableHeight = scrollContentEl.clientHeight - offsetTop;
    if (availableHeight > 0) {
      tableContainerHeight.value = availableHeight;
      tableRef.value?.updateTableHeight(availableHeight);
    }
  };

  onMounted(() => {
    fetchTableData();
    nextTick(updateTableHeight);
  });

  useResizeObserver(pageRef, updateTableHeight);
  useEventListener(window, 'resize', updateTableHeight);

  onBeforeUnmount(() => {
    // 搜索防抖的定时器不清会让离开页面后的回调继续发请求、写已卸载组件的数据
    clearTimeout(searchTimer.value);
  });

  const handleClickSearch = () => {
    clearTimeout(searchTimer.value);
    fetchTableData();
  };

  const handleClearSearch = () => {
    searchValue.value = '';
    handleClickSearch();
  };

  const handleValueChange = (
    _value: DateValue | undefined,
    info: { dayjs: Dayjs | null; formatText: string | null }[],
  ) => {
    const [startInfo, endInfo] = info;
    if (!startInfo?.formatText || !endInfo?.formatText) {
      return;
    }
    const { formatText: startDate } = startInfo;
    const { formatText: endDate } = endInfo;
    dateTimeRangeUTC.value = generateUTCDateTime([startDate, endDate]);
    fetchTableData();
  };

  const isRecopyVisible = (row: RedisDSTHistoryJobModel) =>
    [TransmissionTypes.END_OF_TRANSMISSION, TransmissionTypes.TRANSSION_TERMINATE].includes(row.status);

  const isDisconnectAvailable = (row: RedisDSTHistoryJobModel) => row.running_cnt > 0 || row.pending_exec_cnt > 0;

  const isDataCheckAndRepairAvailable = (row: RedisDSTHistoryJobModel) =>
    row.status === TransmissionTypes.INCREMENTAL_TRANSFERING;

  const handleClickOpenTransferDetail = (row: RedisDSTHistoryJobModel) => {
    currentActiveRow.value = row;
    isShowDataCopyTransferDetail.value = true;
  };

  const handleCloseTransferDetail = () => {
    isShowDataCopyTransferDetail.value = false;
  };

  const handleClickDisconnectSync = (row: RedisDSTHistoryJobModel) => {
    InfoBox({
      confirmText: t('断开同步'),
      onConfirm: async () => {
        await setJobDisconnectSync({
          bill_id: row.bill_id,
          dst_cluster: row.dst_cluster,
          src_cluster: row.src_cluster,
        });
        // 列表会被搜索、翻页整体替换，按 id 定位当前行，不能用在渲染时闭包进来的下标
        const targetRow = tableRef.value!.getData<RedisDSTHistoryJobModel>().find((item) => item.id === row.id);
        if (targetRow) {
          targetRow.status =
            row.status === TransmissionTypes.INCREMENTAL_TRANSFERING
              ? TransmissionTypes.END_OF_TRANSMISSION
              : TransmissionTypes.TRANSSION_TERMINATE;
        }
      },
      subTitle: t('断开后，数据将不会再自动同步，请谨慎操作！'),
      title: t('确认断开同步？'),
      width: 420,
    });
  };

  const handleClickDataCheckAndRepair = (row: RedisDSTHistoryJobModel) => {
    router.push({
      name: TicketTypes.REDIS_DATACOPY_CHECK_REPAIR,
      query: {
        from: String(route.name),
        historyJobId: row.id,
      },
    });
  };

  const handleClickRecopy = (row: RedisDSTHistoryJobModel) => {
    router.push({
      name: TicketTypes.REDIS_CLUSTER_DATA_COPY,
      query: {
        historyJobId: row.id,
      },
    });
  };

  defineExpose({
    routerBack() {
      router.push({
        name: 'RedisToolboxIndex',
      });
    },
  });
</script>

<style lang="less" scoped>
  .redis-data-copy-record-page {
    .top-operate {
      display: flex;
      width: 100%;
      gap: 20px;
      margin-top: 16px;
    }
  }
</style>
