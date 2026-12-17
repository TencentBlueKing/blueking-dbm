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
  <div
    v-for="target in targets"
    :key="target.key"
    class="redis-cluster-autofix-target">
    <InfoList>
      <InfoItem :label="t('集群域名')">
        {{ target.domain }}
      </InfoItem>
    </InfoList>
    <TicketInfoTable
      class="redis-cluster-autofix-table"
      :data="target.hosts"
      row-key="row_key">
      <TicketInfoTableColumn
        col-key="ip"
        :get-copy-value="(row: RowData) => row.ip"
        :min-width="180"
        :title="t('故障主机 IP')">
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
      <TicketInfoTableColumn
        col-key="originalSpec"
        :min-width="180"
        :title="t('故障主机规格')">
        <template #default="{ row }: { row: RowData }">
          {{ row.originalSpec || '--' }}
        </template>
      </TicketInfoTableColumn>
      <TicketInfoTableColumn
        col-key="requestedSpec"
        :min-width="180"
        :title="t('申请规格')">
        <template #default="{ row }: { row: RowData }">
          {{ row.requestedSpec || '--' }}
        </template>
      </TicketInfoTableColumn>
    </TicketInfoTable>
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Redis } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  import InfoList, { Item as InfoItem } from '../components/info-list/Index.vue';

  interface Props {
    ticketDetails: TicketModel<Redis.ClusterAutofix>;
  }

  interface HostRow {
    ip: string;
    originalSpec: string;
    requestedSpec: string;
    role: string;
    row_key: string;
  }

  interface Target {
    domain: string;
    hosts: HostRow[];
    key: string;
  }

  type RowData = HostRow;

  defineOptions({
    name: TicketTypes.REDIS_CLUSTER_AUTOFIX,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const hostRoleKeys = ['redis_slave', 'redis_master', 'proxy'] as const;

  // 主机规格取 host.spec_id，申请规格取「角色_IP」对应的 resource_spec.spec_id
  const targets = computed<Target[]>(() => {
    const { infos, specs } = props.ticketDetails.details;
    return infos.map((info, index) => {
      const hosts = hostRoleKeys.flatMap((role) =>
        (info[role] ?? []).map((host, hostIndex) => {
          const resourceSpec = info.resource_spec[`${role}_${host.ip}`];
          return {
            ip: host.ip,
            originalSpec: specs?.[host.spec_id]?.name ?? '',
            requestedSpec: resourceSpec ? specs?.[resourceSpec.spec_id]?.name ?? '' : '',
            role,
            row_key: `${index}-${role}-${host.bk_host_id}-${hostIndex}`,
          };
        }),
      );
      return {
        domain: info.immute_domain,
        hosts,
        key: `${index}-${info.cluster_ids.join('-')}`,
      };
    });
  });
</script>
<style lang="less">
  .redis-cluster-autofix-target {
    padding-top: 0;
  }

  .redis-cluster-autofix-target + .redis-cluster-autofix-target {
    padding-top: 16px;
    margin-top: 16px;
    border-top: 1px solid #eaebf0;
  }

  .redis-cluster-autofix-table {
    margin-top: 12px;
  }
</style>
