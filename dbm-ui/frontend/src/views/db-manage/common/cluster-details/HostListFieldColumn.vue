<template>
  <TableColumn
    col-key="ip"
    :filter="tableFilter['ip']"
    fixed="left"
    min-width="150"
    title="IP">
  </TableColumn>
  <TableColumn
    col-key="host_info.alive"
    min-width="96"
    :title="t('Agent 状态')">
    <template #default="{ row }: { row: IRowData }">
      <HostAgentStatus :data="row?.host_info?.alive || 0" />
    </template>
  </TableColumn>
  <TableColumn
    col-key="instance_role"
    :filter="tableFilter['instance_role']"
    min-width="150"
    :title="t('部署角色')">
    <template #default="{ row }: { row: IRowData }">
      <RenderClusterRole :data="[row.instance_role]" />
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_cloud_region"
    :filter="tableFilter['bk_cloud_region']"
    :title="t('地域')"
    width="120">
    <template #default="{ row }: { row: IRowData }">
      {{ getCloudRegionNameDisplay(row.bk_cloud_region) || t('未知') }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_cloud_zone"
    :filter="tableFilter['bk_cloud_zone']"
    :title="t('可用区')"
    width="120">
    <template #default="{ row }: { row: IRowData }">
      {{ getCloudZoneName(row.bk_cloud_zone) || t('未知') }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_sub_zone"
    :filter="tableFilter['bk_sub_zone']"
    :title="t('园区')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_sub_zone || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_rack_id"
    :title="t('机架 ID')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_rack_id || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_os_name"
    :filter="tableFilter['bk_os_name']"
    :min-width="150"
    :title="t('操作系统')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_os_name || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="spec_id"
    :filter="tableFilter['spec_id']"
    :min-width="160"
    :title="t('绑定规格')">
    <template #default="{ row }: { row: IRowData }">
      <SpecDetailPopover
        v-if="row.spec_name"
        :data="row.spec_config">
        <span class="host-list-spec-name">
          <span :class="{ ' host-list-spec-disabled': !row.spec_enable }">{{ row.spec_name }}</span>
          <DbTag
            v-if="!row.spec_enable"
            class="ml-4"
            size="small">
            {{ t('已停用') }}
          </DbTag>
        </span>
      </SpecDetailPopover>
      <span
        v-else
        class="host-list-spec-unbound">
        {{ t('未绑定') }}
      </span>
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_svr_device_cls_name"
    :filter="tableFilter['bk_svr_device_cls_name']"
    :title="t('机型')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_svr_device_cls_name || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="host_info.bk_cpu_architecture"
    :min-width="100"
    :title="t('CPU_核_')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.host_info.bk_cpu || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="host_info.bk_mem"
    :min-width="100"
    :title="t('内存G')">
    <template #default="{ row }: { row: IRowData }">
      {{ transformMToG(row.host_info.bk_mem) }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="host_info.bk_disk"
    :min-width="100"
    :title="t('磁盘G')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.host_info.bk_disk || '--' }}
    </template>
  </TableColumn>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import type { ClusterTypes } from '@common/const';
  import { getCloudRegionNameDisplay, getCloudZoneName } from '@common/const';

  import HostAgentStatus from '@components/host-agent-status/Index.vue';
  import SpecDetailPopover from '@components/spec-detail-popover/Index.vue';

  import RenderClusterRole from '@views/db-manage/common/RenderRole.vue';
  import useClusterMachineList from '@views/db-manage/hooks/useClusterMachineList';

  import { useHostListTableFilter } from './hooks';

  type IRowData = ServiceReturnType<ReturnType<typeof useClusterMachineList>>['results'][number];

  interface Props {
    clusterId: number;
    clusterType: ClusterTypes;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const tableFilter = useHostListTableFilter(props.clusterType, props.clusterId);

  const transformMToG = (value: number) => {
    return value ? (value / 1024).toFixed(2) : '--';
  };
</script>
<style lang="less">
  .host-list-spec-name {
    padding-bottom: 2px;
    border-bottom: 1px dashed #979ba5;
  }

  .host-list-spec-disabled {
    color: #c4c6cc;
    text-decoration: line-through #c4c6cc;
  }

  .host-list-spec-unbound {
    color: #ea3636;
  }
</style>
