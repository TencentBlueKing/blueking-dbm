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
    row-key="row_key">
    <TicketInfoTableColumn
      col-key="domain"
      :min-width="220"
      :title="t('集群域名')">
      <template #default="{ row }: { row: RowData }">
        {{ row.domain || '--' }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="ip"
      :get-copy-value="(row: RowData) => row.ip"
      :min-width="180"
      :title="t('下架主机 IP')">
      <template #default="{ row }: { row: RowData }">
        {{ row.ip || '--' }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="role"
      :min-width="150"
      :title="t('角色')">
      <template #default="{ row }: { row: RowData }">
        {{ row.role || '--' }}
      </template>
    </TicketInfoTableColumn>
  </TicketInfoTable>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Redis } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  interface Props {
    ticketDetails: TicketModel<Redis.ClusterInstanceShutdown>;
  }

  interface RowData {
    domain: string;
    ip: string;
    role: string;
    row_key: string;
  }

  defineOptions({
    name: TicketTypes.REDIS_CLUSTER_INSTANCE_SHUTDOWN,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  // 域名取集群快照，主机只取角色 IP 数组，避免与 old_nodes / recycle_hosts 重复入表
  const tableData = computed<RowData[]>(() => {
    const { clusters, infos } = props.ticketDetails.details;
    return infos.flatMap((info, infoIndex) =>
      (['redis_slave', 'redis_master', 'proxy'] as const).flatMap((role) =>
        (info[role] ?? []).map((ip, ipIndex) => ({
          domain: clusters?.[info.cluster_id]?.immute_domain ?? '',
          ip,
          role,
          row_key: `${infoIndex}-${role}-${ip}-${ipIndex}`,
        })),
      ),
    );
  });
</script>
