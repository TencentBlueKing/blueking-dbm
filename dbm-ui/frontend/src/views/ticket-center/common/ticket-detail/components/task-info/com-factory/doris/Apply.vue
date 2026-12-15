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
    <InfoItem :label="t('Doris版本')">
      {{ ticketDetails.details.db_version || '--' }}
    </InfoItem>
    <!-- <InfoItem :label="t('服务器选择方式')">
      {{ isFromResourcePool ? t('从资源池匹配') : t('手动选择') }}
    </InfoItem> -->
    <InfoItem :label="t('查询端口')">
      {{ ticketDetails.details.query_port || '--' }}
    </InfoItem>
    <InfoItem :label="t('http端口')">
      {{ ticketDetails.details.http_port || '--' }}
    </InfoItem>
    <template v-if="isFromResourcePool">
      <InfoItem :label="t('Follower节点规格')">
        <SpecDetailPopover
          v-if="followerSpec"
          :data="followerSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ followerSpec.spec_name }}（{{ `${followerSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Follower 节点资源标签')">
        <template v-if="followerSpec && followerSpec.label_names?.length">
          <DbTag
            v-for="item in followerSpec.label_names"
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
      <InfoItem :label="t('Observer 节点标签')">
        <SpecDetailPopover
          v-if="observerSpec"
          :data="observerSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ observerSpec.spec_name }}（{{ `${observerSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Observer节点资源标签')">
        <template v-if="observerSpec && observerSpec.label_names?.length">
          <DbTag
            v-for="item in observerSpec.label_names"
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
      <InfoItem :label="t('热节点规格')">
        <SpecDetailPopover
          v-if="hotSpec"
          :data="hotSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ hotSpec.spec_name }}（{{ `${hotSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('热节点资源标签')">
        <template v-if="hotSpec && hotSpec.label_names?.length">
          <DbTag
            v-for="item in hotSpec.label_names"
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
      <InfoItem :label="t('温节点规格')">
        <SpecDetailPopover
          v-if="warmSpec"
          :data="warmSpec"
          placement="top">
          <span
            class="pb-2"
            style="cursor: pointer; border-bottom: 1px dashed #979ba5">
            {{ warmSpec.spec_name }}（{{ `${warmSpec.count} ${t('台')}` }}）
          </span>
        </SpecDetailPopover>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('温节点资源标签')">
        <template v-if="warmSpec && warmSpec.label_names?.length">
          <DbTag
            v-for="item in warmSpec.label_names"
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
        v-db-console="'common.dorisColdResource'"
        :label="t('启用低频存储')">
        {{ ticketDetails.details.enable_cold_storage ? t('是') : t('否') }}
      </InfoItem>
    </template>
    <template v-else>
      <InfoItem :label="t('Follower节点IP')">
        <BkButton
          v-if="getServiceNums('follower') > 0"
          text
          theme="primary"
          @click="handleShowPreview('follower')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('Observer节点IP')">
        <BkButton
          v-if="getServiceNums('observer') > 0"
          text
          theme="primary"
          @click="handleShowPreview('observer')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('热节点IP')">
        <BkButton
          v-if="getServiceNums('hot') > 0"
          text
          theme="primary"
          @click="handleShowPreview('hot')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
      <InfoItem :label="t('冷节点IP')">
        <BkButton
          v-if="getServiceNums('cold') > 0"
          text
          theme="primary"
          @click="handleShowPreview('cold')">
          {{ t('台') }}
        </BkButton>
        <span v-else>--</span>
      </InfoItem>
    </template>
  </InfoList>
  <div class="info-title mt-20">{{ t('补充信息') }}</div>
  <InfoList>
    <NotifyRelatedPersons :data="ticketDetails.config.send_msg_config" />
  </InfoList>
  <HostPreview
    v-model:is-show="isPreviewShow"
    :fetch-nodes="getTicketHostNodes"
    :fetch-params="fetchNodesParams"
    :title="previewTitle" />
</template>

<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Doris } from '@services/model/ticket/ticket';
  import { getTicketHostNodes } from '@services/source/ticket';

  import { TicketTypes } from '@common/const';

  import HostPreview from '@components/host-preview/HostPreview.vue';
  import SpecDetailPopover from '@components/spec-detail-popover/Index.vue';

  import TagDisplay from '@views/db-manage/common/deploy-cluster-tag/Index.vue';

  import { firstLetterToUpper } from '@utils';

  import InfoList, { Item as InfoItem } from '../components/info-list/Index.vue';
  import NotifyRelatedPersons from '../components/NotifyRelatedPersons.vue';
  import RegionRequirements from '../components/RegionRequirements.vue';

  interface Props {
    ticketDetails: TicketModel<Doris.Apply>;
  }

  defineOptions({
    name: TicketTypes.DORIS_APPLY,
  });

  const props = defineProps<Props>();
  const { t } = useI18n();

  const isFromResourcePool = props.ticketDetails.details.ip_source === 'resource_pool';

  const { resource_spec: resourceSpec } = props.ticketDetails.details;
  const followerSpec = resourceSpec?.follower;
  const observerSpec = resourceSpec?.observer;
  const hotSpec = resourceSpec?.hot;
  const warmSpec = resourceSpec?.warm || resourceSpec?.cold;

  const isPreviewShow = ref(false);
  const previewRole = ref('');
  const previewTitle = ref('');

  const fetchNodesParams = computed(() => ({
    bk_biz_id: props.ticketDetails.bk_biz_id,
    id: props.ticketDetails.id,
    role: previewRole.value,
  }));

  // 历史数据中，手动选择IP可以不兼容温节点
  const getServiceNums = (key: 'follower' | 'observer' | 'hot' | 'cold') => {
    const nodes = props.ticketDetails.details?.nodes;
    // 手动录入单据不提交 cold 等键，nodes[key] 可能缺失
    return nodes?.[key]?.length ?? 0;
  };

  // 历史数据中，手动选择IP可以不兼容温节点
  const handleShowPreview = (role: 'follower' | 'observer' | 'hot' | 'cold') => {
    isPreviewShow.value = true;
    previewRole.value = role;
    previewTitle.value = `【${firstLetterToUpper(role)}】${t('主机预览')}`;
  };
</script>

<style lang="less" scoped>
  .info-title {
    font-weight: bold;
    color: #313238;
  }
</style>
