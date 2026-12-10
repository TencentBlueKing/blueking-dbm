<template>
  <AssistTab
    v-model="todoType"
    @change="handleTypeChange" />
  <div class="host-todo-container">
    <div class="operation-wrapper">
      <template v-if="isFaultPool">
        <AuthButton
          action-id="resource_pool_manage"
          :disabled="!selected.length"
          @click="handleBatchImport">
          {{ t('批量导入资源池') }}
        </AuthButton>
        <AuthButton
          action-id="resource_pool_manage"
          class="ml-8"
          :disabled="!selected.length"
          @click="handleBatchConvertToRecyclePool">
          {{ t('批量转入回收池') }}
        </AuthButton>
      </template>
      <template v-else>
        <AuthButton
          v-db-console="'common.hcmRecycle'"
          action-id="resource_pool_manage"
          class="mr-8"
          :disabled="!selected.length"
          theme="primary"
          @click="handleBatchRecycle">
          {{ t('批量回收') }}
        </AuthButton>
        <AuthButton
          action-id="resource_pool_manage"
          :disabled="!selected.length"
          @click="handleBatchDelete">
          {{ t('批量删除') }}
        </AuthButton>
      </template>
      <DbDropdown class="ml-8">
        <BkButton>
          {{ t('复制') }}
          <DbIcon
            class="ml-8"
            type="down-big" />
        </BkButton>
        <template #content>
          <DbDropdownMenu>
            <DbDropdownItem @click="handleCopySelectHost">{{ t('已选 IP') }}</DbDropdownItem>
            <DbDropdownItem @click="handleCopyAllHost">
              {{ `${t('所有 IP')}（${isSearching ? t('筛选后') : t('全量')}）` }}
            </DbDropdownItem>
          </DbDropdownMenu>
        </template>
      </DbDropdown>
      <DbQuickSearch
        v-model="quickSearchValue"
        :data="quickSearchData"
        parse-url
        style="width: 500px; margin-left: auto"
        @change="handleQuickSearchChange" />
    </div>
    <DbTable
      ref="tableRef"
      :data-source="dataSource"
      :disable-select-method="disableSelectMethod"
      :filter-value="quickSearchValue"
      releate-url-query
      row-key="bk_host_id"
      selectable
      @filter-change="handleFilterChange"
      @selection="handleSelection">
      <template #disableSelectTip="{ row }: { row: FaultOrRecycleMachineModel }">
        <ImportingHostTip
          v-if="row.importing_ticket_ids?.length"
          :ticket-ids="row.importing_ticket_ids || []" />
      </template>
      <TableColumn
        col-key="ips"
        :filter="columnFilter?.ips"
        fixed="left"
        title="IP"
        :width="120">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.ip || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="agent_status"
        :title="t('Agent 状态')"
        :width="110">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          <DbStatus :theme="row.statusInfo.theme">{{ row.statusInfo.text }}</DbStatus>
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_cloud_region"
        :filter="columnFilter?.bk_cloud_region"
        :title="t('地域')"
        :width="80">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ getCloudRegionNameDisplay(row.bk_cloud_region) }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_cloud_zone"
        :filter="columnFilter?.bk_cloud_zone"
        :title="t('可用区')"
        :width="90">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ getCloudZoneName(row.bk_cloud_zone) || t('未知') }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="sub_zone"
        :filter="columnFilter?.sub_zone"
        :title="t('园区')"
        :width="90">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.sub_zone || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="rack_id"
        :filter="columnFilter?.rack_id"
        :title="t('机架')"
        :width="80">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.rack_id || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="os_name"
        :filter="columnFilter?.os_name"
        :title="t('操作系统名称')"
        :width="150">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.os_name || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="device_class"
        :filter="columnFilter?.device_class"
        :title="t('机型')"
        :width="130">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.device_class || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_cpu"
        :title="t('CPU（核）')">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.bk_cpu || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="bkMemText"
        :min-width="90"
        :title="t('内存（G）')" />
      <TableColumn
        col-key="bk_disk"
        :title="t('磁盘总容量（G）')"
        :width="110">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          {{ row.bk_disk || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="updateAtDisplay"
        :filter="columnFilter?.update_at"
        :title="t('转入时间')"
        :width="180">
      </TableColumn>
      <TableColumn
        col-key="latest_event"
        :title="t('转入原因')"
        :width="300">
        <template #default="{ row }: { row: FaultOrRecycleMachineModel }">
          <OperationDetail :data="row.latest_event" />
        </template>
      </TableColumn>
    </DbTable>
    <ReviewDataDialog
      v-model:is-show="isBatchRecycleShow"
      :confirm-handler="handleRecycleSubmit"
      :selected="selected.map((item) => item.ip)"
      theme="danger"
      :tip="t('确认后，主机将从系统中删除主机记录并自动在「海垒」创建回收单据，请谨慎操作！')"
      :title="t('确认批量回收 {n} 台主机？', { n: selected.length })"
      @success="handleRecycleRefresh">
    </ReviewDataDialog>
    <ReviewDataDialog
      v-model:is-show="isBatchDeleteShow"
      :confirm-handler="handleDeleteSubmit"
      :selected="selected.map((item) => item.ip)"
      theme="danger"
      :tip="t('确认后，主机将从系统中删除主机记录，请谨慎操作！')"
      :title="t('确认批量删除 {n} 台主机？', { n: selected.length })"
      @success="handleRefresh">
    </ReviewDataDialog>
    <ReviewDataDialog
      v-model:is-show="isBatchConvertToRecyclePool"
      :confirm-handler="handleConvertSubmit"
      :selected="selected.map((item) => item.ip)"
      show-remark
      :tip="t('确认后，主机将标记为待回收，等待处理')"
      :title="t('确认批量将 {n} 台主机转入待回收池？', { n: selected.length })"
      @success="handleRefresh" />
    <BatchImportResourcePool
      v-model:is-show="isBatchImportResourcePoolShow"
      :host-list="selected"
      @refresh="handleRefresh" />
  </div>
</template>

<script setup lang="tsx">
  import BkButton from 'bkui-vue/lib/button';
  import { useI18n } from 'vue-i18n';

  import FaultOrRecycleMachineModel from '@services/model/db-resource/FaultOrRecycleMachine';
  import { getMachinePool, transferMachinePool } from '@services/source/dbdirty';

  import { useHostTodoCount } from '@hooks';

  import { getCloudRegionNameDisplay, getCloudZoneName, HostHandleTodoType } from '@common/const';

  import DbStatus from '@components/db-status/index.vue';
  import DbTable from '@components/db-table/IndexNew.vue';

  import BatchImportResourcePool from '@views/resource-manage/common/components/fault-pool-batch-import/Index.vue';
  import ImportingHostTip from '@views/resource-manage/common/components/importing-host-tip/Index.vue';
  import OperationDetail from '@views/resource-manage/common/components/operation-detail/Index.vue';
  import ReviewDataDialog from '@views/resource-manage/common/components/review-data-dialog/Index.vue';
  import { useRecycleRefresh } from '@views/resource-manage/common/hooks/useRecycleRefresh';

  import { execCopy, messageWarn } from '@utils';

  import AssistTab from './components/AssistTab.vue';
  import { useColumnFilter } from './useColumnFilter';
  import { useQuickSearch } from './useQuickSearch';

  const { t } = useI18n();
  const route = useRoute();

  const tableRef = useTemplateRef('tableRef');

  const todoType = ref((route.params.type || HostHandleTodoType.FAULT_HOST) as HostHandleTodoType);
  const selected = ref<FaultOrRecycleMachineModel[]>([]);
  const isBatchRecycleShow = ref(false);
  const isBatchDeleteShow = ref(false);
  const isBatchImportResourcePoolShow = ref(false);
  const isBatchConvertToRecyclePool = ref(false);

  const isFaultPool = computed(() => todoType.value === HostHandleTodoType.FAULT_HOST);
  const pool = computed(() => (isFaultPool.value ? 'fault' : 'recycle'));
  const { isSearching, quickSearchData, quickSearchValue } = useQuickSearch(pool);
  const { data: columnFilter } = useColumnFilter(pool);
  const { handleRecycleRefresh } = useRecycleRefresh({
    onSucess() {
      handleRefresh();
    },
  });
  const { run: runGetHostTodoCount } = useHostTodoCount();

  const dataSource = (params: ServiceParameters<typeof getMachinePool>) =>
    getMachinePool({
      ...params,
      is_todo: true,
      todo_type: todoType.value,
    });

  const fetchData = () => {
    tableRef.value!.fetchData(quickSearchValue.value);
  };

  const handleTypeChange = () => {
    fetchData();
  };

  const handleQuickSearchChange = () => {
    fetchData();
  };

  const handleFilterChange = (filterValue: Record<string, any>) => {
    quickSearchValue.value = filterValue;
  };

  const disableSelectMethod = (data: FaultOrRecycleMachineModel) =>
    data.importing_ticket_ids?.length ? t('主机正在导入中') : false;

  const handleSelection = (_key: string[], list: FaultOrRecycleMachineModel[]) => {
    selected.value = list;
  };

  const clearSelection = () => {
    // tableRef.value!.clearSelected();
    selected.value = [];
  };

  const handleBatchImport = () => {
    isBatchImportResourcePoolShow.value = true;
  };

  const handleBatchRecycle = () => {
    isBatchRecycleShow.value = true;
  };

  const handleBatchDelete = () => {
    isBatchDeleteShow.value = true;
  };

  const handleBatchConvertToRecyclePool = () => {
    isBatchConvertToRecyclePool.value = true;
  };

  const handleRecycleSubmit = () => {
    return transferMachinePool({
      bk_host_ids: selected.value.map((item) => item.bk_host_id),
      hcm_recycle: true,
      source: 'recycle',
      target: 'recycled',
    });
  };

  const handleDeleteSubmit = () => {
    return transferMachinePool({
      bk_host_ids: selected.value.map((item) => item.bk_host_id),
      source: 'recycle',
      target: 'recycled',
    });
  };

  const handleConvertSubmit = ({ remark }: { remark: string }) => {
    return transferMachinePool({
      bk_host_ids: selected.value.map((item) => item.bk_host_id),
      remark,
      source: 'fault',
      target: 'recycle',
    });
  };

  const handleCopyAllHost = () => {
    tableRef.value!.fetchAllData<FaultOrRecycleMachineModel>().then((data) => {
      if (data.length < 1) {
        messageWarn(t('暂无数据可复制'));
        return;
      }
      const ipList = data.map((item) => item.ip);
      execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
    });
  };

  const handleCopySelectHost = () => {
    const ipList = selected.value.map((item) => item.ip);
    execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
  };

  const handleRefresh = () => {
    clearSelection();
    fetchData();
    runGetHostTodoCount();
  };

  onMounted(() => {
    fetchData();
  });
</script>

<style lang="less">
  .host-todo-container {
    padding: 20px 24px;

    .operation-wrapper {
      display: flex;
      align-items: center;
      margin-bottom: 16px;

      .pool-search-selector {
        width: 560px;
        margin-left: auto;
      }
    }
  }

  .pool-recycle-pop-confirm-content {
    font-size: 12px;
    color: #63656e;

    .ip {
      color: #313238;
    }

    .tip {
      margin-top: 4px;
      margin-bottom: 14px;
    }
  }
</style>
