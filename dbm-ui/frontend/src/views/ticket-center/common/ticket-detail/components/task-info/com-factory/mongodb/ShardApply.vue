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
    <InfoItem :label="t('集群标识')">
      {{ ticketDetails.details.cluster_name || '--' }}
    </InfoItem>
    <InfoItem :label="t('集群别名')">
      {{ ticketDetails.details.cluster_alias || '--' }}
    </InfoItem>
    <InfoItem :label="t('集群标签')">
      <TagDisplay
        direction="horizontal"
        :tags="ticketDetails.details.tags" />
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
    <InfoItem :label="t('Config Server资源规格')">
      <SpecDetailPopover
        v-if="configServerSpec"
        :data="configServerSpec"
        placement="top">
        <span
          class="pb-2"
          style="cursor: pointer; border-bottom: 1px dashed #979ba5">
          {{ configServerSpec.spec_name }}（{{ `${configServerSpec.count} ${t('台')}` }}）
        </span>
      </SpecDetailPopover>
      <span v-else>--</span>
    </InfoItem>
    <InfoItem :label="t('Config Server 资源标签')">
      <template v-if="configServerSpec && configServerSpec.label_names?.length">
        <DbTag
          v-for="item in configServerSpec.label_names"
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
    <InfoItem :label="t('Mongos资源规格')">
      <SpecDetailPopover
        v-if="mongosSpec"
        :data="mongosSpec"
        placement="top">
        <span
          class="pb-2"
          style="cursor: pointer; border-bottom: 1px dashed #979ba5">
          {{ mongosSpec.spec_name }}（{{ `${mongosSpec.count} ${t('台')}` }}）
        </span>
      </SpecDetailPopover>
      <span v-else>--</span>
    </InfoItem>
    <InfoItem :label="t('Mongos 资源标签')">
      <template v-if="mongosSpec && mongosSpec.label_names?.length">
        <DbTag
          v-for="item in mongosSpec.label_names"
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
    <InfoItem
      :label="t('ShardSvr 部署方案')"
      style="flex: 1 0 100%">
      <TicketInfoTable
        :data="[shardSvrSpec]"
        row-key="spec_id">
        <TicketInfoTableColumn
          col-key="spec_name"
          :title="t('规格')">
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="label_names"
          :min-width="200"
          :title="t('资源标签')">
          <template #default>
            <template v-if="ticketDetails.details.resource_spec.mongodb.label_names?.length">
              <DbTag
                v-for="item in ticketDetails.details.resource_spec.mongodb.label_names"
                :key="item">
                {{ item }}
              </DbTag>
            </template>
            <DbTag
              v-else
              theme="success">
              {{ t('通用无标签') }}
            </DbTag>
          </template>
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="machine_pair"
          :title="t('每个 Shard 节点数')">
          <template #default="{ row }: { row: Props['ticketDetails']['details']['resource_spec']['mongodb'] }">
            {{ row.count / ticketDetails.details.shard_machine_group }}
          </template>
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="cluster_shard_num"
          :title="t('集群 Shard 数')">
          <template #default>
            {{ ticketDetails.details.shard_num }}
          </template>
        </TicketInfoTableColumn>
        <TicketInfoTableColumn
          col-key="cluster_shard_num"
          :title="t('机器组数')">
          <template #default>
            {{ ticketDetails.details.shard_machine_group }}
          </template>
        </TicketInfoTableColumn>
      </TicketInfoTable>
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
    ticketDetails: TicketModel<Mongodb.ShardApply>;
  }

  defineOptions({
    name: TicketTypes.MONGODB_SHARD_APPLY,
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const { t } = useI18n();

  const {
    mongo_config: configServerSpec,
    mongodb: shardSvrSpec,
    mongos: mongosSpec,
  } = props.ticketDetails.details.resource_spec;
</script>

<style lang="less" scoped>
  .info-title {
    font-weight: bold;
    color: #313238;
  }
</style>
