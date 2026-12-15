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
    <InfoItem :label="t('Pulsar 版本')">
      {{ ticketDetails.details.db_version || '--' }}
    </InfoItem>
    <InfoItem :label="t('访问端口')">
      {{ ticketDetails.details.port || '--' }}
    </InfoItem>
    <template v-if="isFromResourcePool">
      <InfoItem :label="t('Bookkeeper节点规格')">
        <SpecDetailPopover
          v-if="bookkeeperSpec"
          :data="bookkeeperSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ bookkeeperSpec.spec_name }}（{{ `${bookkeeperSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Bookkeeper 节点资源标签')">
        <template v-if="bookkeeperSpec && bookkeeperSpec.label_names?.length">
          <DbTag
            v-for="item in bookkeeperSpec.label_names"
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
      <InfoItem :label="t('Zookeeper节点规格')">
        <SpecDetailPopover
          v-if="zookeeperSpec"
          :data="zookeeperSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ zookeeperSpec.spec_name }}（{{ `${zookeeperSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Zookeeper 节点资源标签')">
        <template v-if="zookeeperSpec && zookeeperSpec.label_names?.length">
          <DbTag
            v-for="item in zookeeperSpec.label_names"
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
      <InfoItem :label="t('Broker节点规格')">
        <SpecDetailPopover
          v-if="brokerSpec"
          :data="brokerSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ brokerSpec.spec_name }}（{{ `${brokerSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Broker 节点资源标签')">
        <template v-if="brokerSpec && brokerSpec.label_names?.length">
          <DbTag
            v-for="item in brokerSpec.label_names"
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
    </template>
    <template v-else>
      <InfoItem :label="t('Bookkeeper节点')">
        <BkButton
          v-if="getServiceNums('bookkeeper') > 0"
          text
          theme="primary"
          @click="handleShowPreview('bookkeeper')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Zookeeper节点')">
        <BkButton
          v-if="getServiceNums('zookeeper') > 0"
          text
          theme="primary"
          @click="handleShowPreview('zookeeper')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Broker节点')">
        <BkButton
          v-if="getServiceNums('broker') > 0"
          text
          theme="primary"
          @click="handleShowPreview('broker')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
    </template>
    <InfoItem :label="t('Partition数量')">
      {{ ticketDetails.details.partition_num || '--' }}
    </InfoItem>
    <InfoItem :label="t('消息保留')">
      {{ ticketDetails.details.retention_hours || '--' }}
    </InfoItem>
    <InfoItem :label="t('副本数量')">
      {{ ticketDetails.details.replication_num || '--' }}
    </InfoItem>
    <InfoItem :label="t('至少写入成功副本数量')">
      {{ ticketDetails.details.ack_quorum || '--' }}
    </InfoItem>
  </InfoList>
  <div class="info-title mt-20">{{ t('补充信息') }}</div>
  <InfoList>
    <NotifyRelatedPersons :data="ticketDetails.config.send_msg_config" />
  </InfoList>
  <HostPreview
    v-model:is-show="previewState.isShow"
    :fetch-nodes="getTicketHostNodes"
    :fetch-params="fetchNodesParams"
    :title="previewState.title" />
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Pulsar } from '@services/model/ticket/ticket';
  import { getTicketHostNodes } from '@services/source/ticket';

  import { TicketTypes } from '@common/const';

  import HostPreview from '@components/host-preview/HostPreview.vue';
  import SpecDetailPopover from '@components/spec-detail-popover/Index.vue';

  import TagDisplay from '@views/db-manage/common/deploy-cluster-tag/Index.vue';

  import InfoList, { Item as InfoItem } from '../components/info-list/Index.vue';
  import NotifyRelatedPersons from '../components/NotifyRelatedPersons.vue';
  import RegionRequirements from '../components/RegionRequirements.vue';

  type ServiceKeys = 'bookkeeper' | 'zookeeper' | 'broker';

  interface Props {
    ticketDetails: TicketModel<Pulsar.Apply>;
  }

  defineOptions({
    name: TicketTypes.PULSAR_APPLY,
    inheritAttrs: false,
  });
  const props = defineProps<Props>();
  const { t } = useI18n();

  const isFromResourcePool = props.ticketDetails.details.ip_source === 'resource_pool';
  const {
    bookkeeper: bookkeeperSpec,
    broker: brokerSpec,
    zookeeper: zookeeperSpec,
  } = props.ticketDetails.details.resource_spec || {};

  /**
   * 获取服务器数量
   */
  function getServiceNums(key: ServiceKeys) {
    const nodes = props.ticketDetails?.details?.nodes;
    return nodes?.[key]?.length ?? 0;
  }

  /**
   * 服务器详情预览功能
   */
  const previewState = reactive({
    isShow: false,
    role: '',
    title: t('主机预览'),
  });
  const fetchNodesParams = computed(() => ({
    bk_biz_id: props.ticketDetails.bk_biz_id,
    id: props.ticketDetails.id,
    role: previewState.role,
  }));

  function handleShowPreview(role: ServiceKeys) {
    previewState.isShow = true;
    previewState.role = role;
    const title = role.slice(0, 1).toUpperCase() + role.slice(1);
    previewState.title = `【${title}】${t('主机预览')}`;
  }
</script>

<style lang="less" scoped>
  .info-title {
    font-weight: bold;
    color: #313238;
  }
</style>
