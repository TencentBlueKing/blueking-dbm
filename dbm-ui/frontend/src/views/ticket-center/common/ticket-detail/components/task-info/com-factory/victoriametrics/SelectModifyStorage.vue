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
<template>
  <TicketInfoTable
    :data="tableData"
    row-key="cluster_id">
    <TicketInfoTableColumn
      col-key="cluster_name"
      :get-copy-value="(row: RowData) => getClusterName(row.cluster_id)"
      :title="t('集群')">
      <template #default="{ row }: { row: RowData }">
        {{ getClusterName(row.cluster_id) }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="before_storage_clusters"
      :title="t('变更前')">
      <template #default>
        <template v-if="getBeforeStorageClusters().length">
          <div
            v-for="item in getBeforeStorageClusters()"
            :key="item.id">
            {{ item.name }}
          </div>
        </template>
        <span v-else>--</span>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="after_storage_clusters"
      :title="t('变更后')">
      <template #default>
        <template v-if="getAfterStorageClusters().length">
          <div
            v-for="item in getAfterStorageClusters()"
            :key="item.id">
            {{ item.name }}
          </div>
        </template>
        <span v-else>--</span>
      </template>
    </TicketInfoTableColumn>
  </TicketInfoTable>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type VictoriaMetrics } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  interface Props {
    ticketDetails: TicketModel<VictoriaMetrics.SelectModifyStorage>;
  }

  defineOptions({
    name: TicketTypes.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const tableData = [
    {
      cluster_id: props.ticketDetails.details.cluster_id,
    },
  ];

  type RowData = (typeof tableData)[number];

  const getClusterName = (clusterId: number) => {
    const cluster = props.ticketDetails.details.clusters?.[clusterId];
    return cluster?.name || cluster?.immute_domain || String(clusterId);
  };

  const getClusterSnapshot = (clusters?: { cluster_name: string; id: number }[] | null) =>
    (clusters || []).map((item) => ({
      id: item.id,
      name: item.cluster_name || String(item.id),
    }));

  const getAfterStorageClusters = () => {
    const { after_storage_clusters: snapshot, storage_cluster_ids: clusterIds } = props.ticketDetails.details;
    if (snapshot?.length) {
      return getClusterSnapshot(snapshot);
    }
    return (clusterIds || []).map((id) => ({ id, name: getClusterName(id) }));
  };

  const getBeforeStorageClusters = () => getClusterSnapshot(props.ticketDetails.details.before_storage_clusters);
</script>
