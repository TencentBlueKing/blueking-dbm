<template>
  <TableColumn
    col-key="status"
    :filter="columnFilter?.['status']"
    min-width="100"
    :title="t('状态')">
    <template #default="{ row }: { row: IRowData }">
      <ClusterInstanceStatus :data="row.status" />
    </template>
  </TableColumn>
  <TableColumn
    col-key="role"
    :filter="columnFilter?.['role']"
    :min-width="140"
    :title="t('部署角色')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.role }}
    </template>
  </TableColumn>
  <slot name="mongodbState" />
  <TableColumn
    col-key="version"
    :filter="columnFilter?.['version']"
    :min-width="240"
    :title="t('版本')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.version || '--' }}
    </template>
  </TableColumn>
  <slot name="relatedCluster" />
  <slot name="ip" />
  <TableColumn
    col-key="bk_cloud_zone"
    :filter="columnFilter?.['bk_cloud_zone']"
    :title="t('可用区')"
    :width="140">
    <template #default="{ row }: { row: IRowData }">
      {{ getCloudZoneName(row.bk_cloud_zone) || t('未知') }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_sub_zone"
    :filter="columnFilter?.['bk_sub_zone']"
    :min-width="140"
    :title="t('园区')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_sub_zone || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="bk_os_name"
    :filter="columnFilter?.['bk_os_name']"
    :min-width="140"
    :title="t('操作系统')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_os_name || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="create_at"
    :filter="columnFilter?.['create_at']"
    :min-width="140"
    sorter
    :title="t('部署时间')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.createAtDisplay || '--' }}
    </template>
  </TableColumn>
</template>
<script setup lang="ts" generic="T extends ISupportClusterType">
  import type { VNode } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { useInstanceColumnFilter } from '@hooks';

  import { getCloudZoneName } from '@common/const';

  import ClusterInstanceStatus from '@components/cluster-instance-status/Index.vue';

  import type { InstanceModel, ISupportClusterType } from './types';

  export interface Props {
    clusterType: ISupportClusterType;
  }

  export type Emits = (e: 'refresh') => void;

  export interface Slots {
    ip: () => VNode;
    mongodbState: () => VNode;
    relatedCluster: () => VNode;
  }

  const props = defineProps<Props>();
  defineSlots<Slots>();

  const { t } = useI18n();

  type IRowData = InstanceModel<T>;

  const { data: columnFilter } = useInstanceColumnFilter({
    cluster_type: props.clusterType,
    instance_attrs: ['role', 'version', 'bk_os_name', 'bk_sub_zone', 'bk_cloud_zone'] as const,
  });
</script>
