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
    row-key="id">
    <TicketInfoTableColumn
      col-key="id"
      :get-copy-value="(row: RowData) => ticketDetails.details.clusters?.[row.id]?.immute_domain || '--'"
      :title="t('集群')">
      <template #default="{ row }: { row: RowData }">
        {{ ticketDetails.details.clusters?.[row.id]?.immute_domain || '--' }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="current_replicas"
      :title="t('当前节点数')" />
    <TicketInfoTableColumn
      col-key="target_replicas"
      :title="t('目标节点数')" />
    <TicketInfoTableColumn
      col-key="scale_out_replicas"
      :title="t('扩容节点数')" />
  </TicketInfoTable>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type VictoriaMetrics } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  interface Props {
    ticketDetails: TicketModel<VictoriaMetrics.VmstorageScaleOut>;
  }

  type RowData = (typeof tableData)[number];

  defineOptions({
    name: TicketTypes.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const {
    cluster_id: clusterId,
    current_replicas: currentReplicas,
    target_replicas: targetReplicas,
  } = props.ticketDetails.details;

  const tableData = [
    {
      current_replicas: currentReplicas,
      id: clusterId,
      scale_out_replicas: targetReplicas - currentReplicas,
      target_replicas: targetReplicas,
    },
  ];
</script>
