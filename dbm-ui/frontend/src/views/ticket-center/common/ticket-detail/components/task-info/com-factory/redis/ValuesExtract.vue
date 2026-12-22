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
  <TicketInfoTable
    :data="ticketDetails.details.rules"
    row-key="cluster_id">
    <TicketInfoTableColumn
      col-key="cluster_id"
      :get-copy-value="(row: IRowData) => ticketDetails.details.clusters[row.cluster_id].immute_domain"
      :min-width="220"
      :title="t('集群')">
      <template #default="{ row }: { row: IRowData }">
        {{ ticketDetails.details.clusters[row.cluster_id]?.immute_domain }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="cluster_type_name"
      :min-width="200"
      :title="t('架构版本')">
      <template #default="{ row }: { row: IRowData }">
        {{ ticketDetails.details.clusters[row.cluster_id]?.cluster_type_name }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="keys"
      :min-width="180"
      :title="t('精确 Key')">
      <template #default="{ row }: { row: IRowData }">
        <span v-if="!row.keys?.length">--</span>
        <template v-else>
          <p
            v-for="item in row.keys"
            :key="item">
            <DbTag>{{ item }}</DbTag>
          </p>
        </template>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="white_regex"
      :min-width="180"
      :title="t('包含Key')">
      <template #default="{ row }: { row: IRowData }">
        <span v-if="!row.white_regex">--</span>
        <template v-else>
          <p
            v-for="item in row.white_regex.split('\n')"
            :key="item">
            <DbTag>{{ item }}</DbTag>
          </p>
        </template>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="black_regex"
      :min-width="180"
      :title="t('排除Key')">
      <template #default="{ row }: { row: IRowData }">
        <span v-if="!row.black_regex">--</span>
        <template v-else>
          <p
            v-for="item in row.black_regex.split('\n')"
            :key="item">
            <DbTag>{{ item }}</DbTag>
          </p>
        </template>
      </template>
    </TicketInfoTableColumn>
  </TicketInfoTable>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Redis } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  interface Props {
    ticketDetails: TicketModel<Redis.ValuesExtract>;
  }

  defineOptions({
    name: TicketTypes.REDIS_VALUES_EXTRACT,
    inheritAttrs: false,
  });

  defineProps<Props>();

  type IRowData = Props['ticketDetails']['details']['rules'][number];

  const { t } = useI18n();
</script>
