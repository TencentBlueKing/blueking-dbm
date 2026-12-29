<template>
  <TableColumn
    col-key="major_version"
    :filter="columnFilter?.['major_version']"
    :min-width="150"
    :title="t('版本')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.major_version || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    v-if="!clusterType.includes('k8s')"
    col-key="disaster_tolerance_level"
    :filter="columnFilter?.['disaster_tolerance_level']"
    :min-width="160"
    :title="t('容灾要求')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.disasterToleranceLevelName || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    v-if="clusterType.includes('k8s')"
    col-key="region"
    :filter="columnFilter?.['region']"
    :min-width="150"
    :title="t('地域')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.region || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    v-else
    col-key="bk_cloud_region"
    :filter="columnFilter?.['bk_cloud_region']"
    :min-width="150"
    :title="t('地域可用区')">
    <template #default="{ row }: { row: IRowData }">
      <div>{{ row.regionDisplay }}</div>
      <TextOverflowLayout>{{ row.clusterZonesDisplay }}</TextOverflowLayout>
    </template>
  </TableColumn>
  <TableColumn
    v-if="!clusterType.includes('k8s')"
    col-key="cluster_spec"
    :min-width="220"
    :title="t('规格')">
    <template #default="{ row }: { row: IRowData }">
      <MachineSpecCell
        mode="list"
        :specs="row.machine_specs" />
    </template>
  </TableColumn>
  <TableColumn
    v-if="!clusterType.includes('k8s')"
    col-key="bk_cloud_id"
    :filter="columnFilter?.['bk_cloud_id']"
    :min-width="120"
    :title="t('管控区域')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.bk_cloud_name ? `${row.bk_cloud_name}[${row.bk_cloud_id}]` : '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="creator"
    :filter="columnFilter?.['creator']"
    :min-width="140"
    :title="t('创建人')">
    <template #default="{ row }: { row: IRowData }">
      <bk-user-display-name :user-id="row.creator" />
    </template>
  </TableColumn>
  <TableColumn
    col-key="create_at"
    :filter="columnFilter?.['create_at']"
    :min-width="180"
    sorter
    :title="t('部署时间')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.createAtDisplay || '--' }}
    </template>
  </TableColumn>
  <TableColumn
    col-key="time_zone"
    :filter="columnFilter?.['time_zone']"
    :min-width="100"
    :title="t('时区')">
    <template #default="{ row }: { row: IRowData }">
      {{ row.cluster_time_zone || '--' }}
    </template>
  </TableColumn>
</template>
<script setup lang="ts" generic="T extends ISupportClusterType">
  import { useI18n } from 'vue-i18n';

  import { useClusterColumnFilter } from '@hooks';

  import TextOverflowLayout from '@components/text-overflow-layout/Index.vue';

  import MachineSpecCell from '@views/db-manage/common/cluster-details/components/machine-spec-cell/Index.vue';

  import type { ClusterModel, ISupportClusterType } from './types';

  export interface Props {
    clusterType: ISupportClusterType;
  }

  export type Emits = (e: 'refresh') => void;

  const props = defineProps<Props>();

  const { t } = useI18n();

  type IRowData = ClusterModel<T>;

  const { data: columnFilter } = useClusterColumnFilter({
    cluster_attrs: [
      'bk_cloud_id',
      'bk_cloud_region',
      'db_module_id',
      'major_version',
      'region',
      'time_zone',
      'disaster_tolerance_level',
    ] as const,
    cluster_type: props.clusterType,
  });
</script>
