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
  <div class="info-title">{{ t('基本信息') }}</div>
  <InfoList>
    <InfoItem :label="t('所属业务')">
      {{ ticketDetails.bk_biz_name || '--' }}
    </InfoItem>
    <InfoItem :label="t('业务代号')">
      {{ ticketDetails.db_app_abbr || '--' }}
    </InfoItem>
  </InfoList>
  <RegionRequirements :details="ticketDetails.details" />
  <div class="info-title mt-20">{{ t('部署配置') }}</div>
  <InfoList>
    <InfoItem :label="t('MongoDB版本')">
      {{ ticketDetails.details.db_version || '--' }}
    </InfoItem>
    <InfoItem :label="t('访问端口')">
      {{ ticketDetails.details.start_port || '--' }}
    </InfoItem>
    <InfoItem :label="t('部署副本集数量')">
      {{ ticketDetails.details.replica_count || '--' }}
    </InfoItem>
    <InfoItem :label="t('每组主机部署副本集数量')">
      {{ ticketDetails.details.node_replica_count || '--' }}
    </InfoItem>
    <InfoItem :label="t('Shard 节点数')">
      {{ ticketDetails.details.node_count || '--' }}
    </InfoItem>
    <InfoItem
      :label="t('域名设置')"
      style="flex: 1 0 100%">
      <TicketInfoTable
        :data="replicaSets"
        row-key="set_id">
        <TicketInfoTableColumn
          col-key="domain"
          :get-copy-value="(row: RowData) => row.domain"
          :title="t('主域名')">
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="set_id"
          :title="t('集群ID')">
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="name"
          :title="t('集群名称')">
          <template #default="{ row }: { row: RowData }">
            {{ row.name || '--' }}
          </template>
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="tags"
          :min-width="160"
          :title="t('集群标签')">
          <template #default="{ row }: { row: RowData }">
            <TagDisplay
              direction="vertical"
              :tags="row.tags" />
          </template>
        </TicketInfoTableColumn>
      </TicketInfoTable>
    </InfoItem>
    <InfoItem :label="t('后端存储规格')">
      <SpecDetailPopover
        v-if="backendSpec"
        :data="backendSpec"
        placement="top">
        <span
          class="pb-2"
          style="cursor: pointer; border-bottom: 1px dashed #979ba5">
          {{ backendSpec.spec_name }}（{{ `${backendSpec.count} ${t('台')}` }}）
        </span>
      </SpecDetailPopover>
      <span v-else>--</span>
    </InfoItem>
    <InfoItem :label="t('后端存储资源标签')">
      <template v-if="backendSpec && backendSpec.label_names?.length">
        <DbTag
          v-for="item in backendSpec.label_names"
          :key="item">
          {{ item }}
        </DbTag>
      </template>
      <DbTag
        v-else
        theme="success">
        {{ t('通用无标签') }}
      </DbTag>
    </InfoItem>
    <InfoItem :label="t('每台主机 oplog 容量占比')">
      {{ ticketDetails.details.oplog_percent ? `${ticketDetails.details.oplog_percent} %` : '--' }}
    </InfoItem>
  </InfoList>
  <div class="info-title mt-20">{{ t('补充信息') }}</div>
  <InfoList>
    <NotifyRelatedPersons :data="ticketDetails.config.send_msg_config" />
  </InfoList>
</template>

<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Mongodb } from '@services/model/ticket/ticket';

  import { TicketTypes } from '@common/const';

  import SpecDetailPopover from '@components/spec-detail-popover/Index.vue';

  import TagDisplay from '@views/db-manage/common/deploy-cluster-tag/Index.vue';

  import InfoList, { Item as InfoItem } from '../components/info-list/Index.vue';
  import NotifyRelatedPersons from '../components/NotifyRelatedPersons.vue';
  import RegionRequirements from '../components/RegionRequirementsMongodb.vue';

  interface Props {
    ticketDetails: TicketModel<Mongodb.ReplicasetApply>;
  }

  type RowData = Props['ticketDetails']['details']['replica_sets'][number];

  defineOptions({
    name: TicketTypes.MONGODB_REPLICASET_APPLY,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const { replica_sets: replicaSets, resource_spec: resourceSpec } = props.ticketDetails.details;
  const backendSpec = resourceSpec.mongo_machine_set;
</script>

<style lang="less" scoped>
  .info-title {
    font-weight: bold;
    color: #313238;
  }
</style>
