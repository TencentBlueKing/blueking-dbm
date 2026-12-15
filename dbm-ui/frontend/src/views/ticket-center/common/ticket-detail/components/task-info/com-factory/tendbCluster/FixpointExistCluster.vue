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
  <InfoList>
    <InfoItem :label="t('构造类型')">
      {{ t('在已有集群上构造数据') }}
    </InfoItem>
    <InfoItem :label="t('构造方式')">
      {{ ticketDetails.details.infos[0]?.rollback_time ? t('指定时间构造数据') : t('指定备份记录构造数据') }}
    </InfoItem>
  </InfoList>
  <TicketInfoTable
    :data="ticketDetails.details.infos"
    row-key="cluster_id">
    <TicketInfoTableColumn
      col-key="cluster_id"
      fixed="left"
      :get-copy-value="(row: RowData) => ticketDetails.details.clusters[row.cluster_id].immute_domain"
      :min-width="300"
      :title="t('源集群')">
      <template #default="{ row }: { row: RowData }">
        {{ ticketDetails.details.clusters[row.cluster_id].immute_domain }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      v-if="ticketDetails.details.infos[0]?.rollback_time"
      col-key="rollback_time"
      :min-width="300"
      :title="t('指定时间')">
      <template #default="{ row }: { row: RowData }">
        {{ utcDisplayTime(row.rollback_time) }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="backupinfo"
      :min-width="370"
      :title="t('备份记录')">
      <template #default="{ row }: { row: RowData }">
        <div class="content-block">
          <div class="content-label">{{ t('备份记录 ：') }}</div>
          <div class="content-value">
            {{ utcDisplayTime(row.backupinfo.backup_consistent_time) }}
          </div>
          <div class="content-label">{{ t('备份 ID ：') }}</div>
          <div class="content-value">
            {{ row.backupinfo.backup_id || '--' }}
          </div>
          <div class="content-label">{{ t('备份类型 ：') }}</div>
          <div class="content-value">
            <span v-if="row.backupinfo.backup_type_list?.length < 1">--</span>
            <template
              v-for="item in row.backupinfo.backup_type_list"
              v-else
              :key="item">
              <!-- backup_type_list 取自备份报表原值，未知类型兜底为 -- -->
              <DbTag
                v-if="backupTypeMap[item]"
                :theme="backupTypeMap[item].theme">
                {{ backupTypeMap[item].label }}
              </DbTag>
              <span v-else>--</span>
            </template>
          </div>
          <div class="content-label">{{ t('备份范围 ：') }}</div>
          <div class="content-value">
            <span
              :class="{
                [`backup-method-sign-${row.backupinfo.backup_method}`]: backupMethodMap[row.backupinfo.backup_method],
              }">
              {{ backupMethodMap[row.backupinfo.backup_method] || '--' }}
            </span>
          </div>
          <div class="content-label">{{ t('文件大小 ：') }}</div>
          <div class="content-value">{{ bytePretty(row.backupinfo?.total_filesize ?? 0) }}</div>
          <div
            v-if="row.backupinfo.bill_id"
            class="content-label">
            {{ t('关联单据 ：') }}
          </div>
          <div
            v-if="row.backupinfo.bill_id"
            class="content-value">
            <RouterLink
              v-if="row.backupinfo.bill_id"
              target="_blank"
              :to="{
                name: 'ticketDetail',
                params: {
                  ticketId: row.backupinfo.bill_id,
                },
              }">
              {{ row.backupinfo.bill_id }}
            </RouterLink>
            <span v-else>--</span>
          </div>
        </div>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="databases"
      :min-width="120"
      :title="t('源 DB')">
      <template #default="{ row }: { row: RowData }">
        <DbTag
          v-for="item in row.databases"
          :key="item">
          {{ item }}
        </DbTag>
        <span v-if="row.databases.length < 1">--</span>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="tables"
      :min-width="120"
      :title="t('源表')">
      <template #default="{ row }: { row: RowData }">
        <DbTag
          v-for="item in row.tables"
          :key="item">
          {{ item }}
        </DbTag>
        <span v-if="row.tables.length < 1">--</span>
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="target_cluster_id"
      :min-width="180"
      :title="t('目标集群')">
      <template #default="{ row }: { row: RowData }">
        {{ ticketDetails.details.clusters[row.target_cluster_id]?.immute_domain || '--' }}
      </template>
    </TicketInfoTableColumn>
    <TicketInfoTableColumn
      col-key="affect_database_list"
      :min-width="180"
      :title="t('受影响的 DB')">
      <template #default="{ row }: { row: RowData }">
        <span v-if="!row.affect_database_list?.length">--</span>
        <BkButton
          v-else
          text
          theme="primary"
          @click="() => handleClick(row)">
          {{ row.affect_database_list.length }}
        </BkButton>
      </template>
    </TicketInfoTableColumn>
  </TicketInfoTable>
  <DbSideslider
    v-if="rowData"
    v-model:is-show="isShowSlider"
    render-directive="show"
    :show-footer="false"
    :width="900">
    <template #header>
      <span>{{ t('受影响的 DB') }}</span>
      <DbTag class="ml-10">
        {{ t('源集群：') }}{{ ticketDetails.details.clusters[rowData.cluster_id].immute_domain }}
      </DbTag>
      <DbTag
        v-for="item in rowData.databases"
        :key="item"
        class="ml-4">
        {{ t('源 DB：') }}{{ item }}
      </DbTag>
      <DbTag
        v-for="item in rowData.tables"
        :key="item"
        class="ml-4">
        {{ t('源表：') }}{{ item }}
      </DbTag>
    </template>
    <div class="priview-conflict-dbs">
      <BkAlert
        class="mb-16"
        closable
        theme="warning">
        {{
          t('当前备份记录为backup_method、backup_type。注意：tip', {
            backup_method: backupMethodMap[rowData.backupinfo?.backup_method],
            backup_type: rowData.backupinfo?.backup_type === 'logical' ? t('逻辑备份') : t('物理备份'),
            tip: disabled ? t('受影响的DB在执行时将被强制清空，请谨慎操作！') : t('受影响的DB需在执行前手动清档'),
          })
        }}
      </BkAlert>
      <TicketInfoTable
        :data="tableData"
        row-key="dbname">
        <TicketInfoTableColumn
          col-key="dbname"
          :title="t('受影响的 DB')">
          <template #title>
            <span>{{ t('受影响的 DB') }}（{{ tableData.length }}）</span>
          </template>
          <template #default="{ row }">
            <span>{{ row.dbname }}</span>
          </template>
        </TicketInfoTableColumn>
      </TicketInfoTable>
    </div>
  </DbSideslider>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type TendbCluster } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  import { bytePretty, utcDisplayTime } from '@utils';

  import InfoList, { Item as InfoItem } from '../components/info-list/Index.vue';

  interface Props {
    ticketDetails: TicketModel<TendbCluster.RollbackCluster>;
  }

  type RowData = Props['ticketDetails']['details']['infos'][number];

  defineOptions({
    name: TicketTypes.TENDBCLUSTER_FIXPOINT_EXIST,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const backupMethodMap = {
    full_by_regular: t('全库备份（例行）'),
    full_by_ticket: t('全库备份（单据）'),
    non_full_by_regular: t('非全库备份（例行）'), // 过滤掉，不展示
    partial_by_ticket: t('库表备份（单据）'),
  } as Record<string, string>;

  const backupTypeMap = {
    logical: {
      label: t('逻辑备份'),
      theme: 'info',
    },
    physical: {
      label: t('物理备份'),
      theme: 'warning',
    },
  } as Record<
    string,
    {
      label: string;
      theme: 'info' | 'warning';
    }
  >;

  const isShowSlider = ref(false);
  const rowData = ref<RowData>();
  const disabled = ref(false);
  const tableData = ref<
    {
      dbname: string;
    }[]
  >([]);

  const handleClick = (data: RowData) => {
    rowData.value = data;
    tableData.value = (data.affect_database_list || []).map((dbname) => ({ dbname }));
    // 每次打开按当前行重新判定，避免沿用上一行的结果
    disabled.value =
      data.backupinfo?.backup_type === 'physical' || Boolean(props.ticketDetails.details.infos[0]?.rollback_time);
    isShowSlider.value = true;
  };
</script>
<style lang="less" scoped>
  .content-block {
    display: grid;
    grid-template-columns: 0fr 1fr;
    font-family: MicrosoftYaHei, sans-serif;
    line-height: 24px;

    .content-label {
      width: 80px;
      text-align: right;
    }

    .content-value {
      width: 240px;
    }

    // 全库备份（例行）
    .backup-method-sign-full_by_regular::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #3a84ff;
      content: '';
    }
    // 全库备份（单据）
    .backup-method-sign-full_by_ticket::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #2caf5e;
      content: '';
    }
    //库表备份（单据）
    .backup-method-sign-partial_by_ticket::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #f59500;
      content: '';
    }
  }

  .conflict-db-head {
    border-bottom: 1px dashed #979ba5;
  }

  .required-icon::after {
    margin-left: 4px;
    line-height: 20px;
    color: @danger-color;
    content: '*';
  }

  .priview-conflict-dbs {
    margin: 18px 24px;
  }
</style>
