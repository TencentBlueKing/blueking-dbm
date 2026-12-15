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
  <SmartAction
    class="apply-doris-page"
    :offset-target="getSmartActionOffsetTarget">
    <TicketModifyAlert />
    <DbForm
      ref="formRef"
      auto-label-width
      class="mb-16"
      :model="formData"
      :rules="rules">
      <DbCard :title="t('基本信息')">
        <BusinessItems
          v-model:app-abbr="formData.details.db_app_abbr"
          v-model:biz-id="formData.bk_biz_id"
          perrmision-action-id="doris_apply"
          @change-biz="handleChangeBiz" />
        <ClusterName
          v-model="formData.details.cluster_name"
          :biz-id="formData.bk_biz_id"
          :cluster-type="ClusterTypes.DORIS"
          :db-app-abbr="formData.details.db_app_abbr" />
        <ClusterAlias
          v-model="formData.details.cluster_alias"
          :biz-id="formData.bk_biz_id"
          cluster-type="doris" />
        <DbFormItem :label="t('集群标签')">
          <div class="tag-setting-panel">
            <TagOperation
              :key="tagEditorKey"
              ref="tagOperationRef"
              :allow-key-value-empty="false"
              :biz-id="formData.bk_biz_id"
              :data="tagEditorData" />
          </div>
          <p class="tag-helper">{{ t('部署完成后，标签将自动绑定到该集群。') }}</p>
        </DbFormItem>
      </DbCard>
      <RegionRequirements
        ref="regionRequirements"
        v-model="formData.details"
        @cloud-change="handleCloudChange" />
      <DbCard :title="t('部署配置')">
        <BkFormItem
          :label="t('Doris版本')"
          property="details.db_version"
          required>
          <DeployVersion
            v-model="formData.details.db_version"
            :db-type="DBTypes.DORIS"
            query-key="doris" />
        </BkFormItem>
        <BkFormItem
          :label="t('查询端口')"
          property="details.query_port"
          required>
          <DbInput
            v-model="formData.details.query_port"
            clearable
            :disabled="modifyState.isAdjustApply"
            :max="65535"
            :min="1024"
            show-clear-only-hover
            style="width: 185px"
            type="number" />
          <span class="input-desc">{{ t('范围min_max', { min: 1024, max: 65535 }) }}</span>
        </BkFormItem>
        <BkFormItem
          :label="t('http端口')"
          property="details.http_port"
          required>
          <DbInput
            v-model="formData.details.http_port"
            clearable
            :disabled="modifyState.isAdjustApply"
            :max="65535"
            :min="1024"
            show-clear-only-hover
            style="width: 185px"
            type="number" />
          <span class="input-desc">{{ t('范围min_max', { min: 1024, max: 65535 }) }}</span>
        </BkFormItem>
        <!-- <BkFormItem
          :label="t('服务器选择')"
          property="details.ip_source"
          required>
          <BkRadioGroup
            v-model="formData.details.ip_source"
            :disabled="modifyState.isAdjustApply">
            <BkRadioButton label="resource_pool">
              {{ t('自动从资源池匹配') }}
            </BkRadioButton>
            <BkRadioButton label="manual_input">
              {{ t('业务空闲机') }}
            </BkRadioButton>
          </BkRadioGroup>
        </BkFormItem> -->
        <Transition
          mode="out-in"
          name="dbm-fade">
          <div
            v-if="formData.details.ip_source === 'manual_input'"
            class="mb-24">
            <DbFormItem
              :label="t('Follower节点')"
              property="details.nodes.follower"
              required>
              <div>
                <IpSelector
                  :biz-id="formData.bk_biz_id"
                  :cloud-info="cloudInfo"
                  :data="formData.details.nodes.follower"
                  :disable-dialog-submit-method="followerDisableDialogSubmitMethod"
                  :disable-host-method="(data: HostInfo) => disableHostMethod(data, ['observer', 'hot', 'warm'])"
                  required
                  :show-view="false"
                  style="display: inline-block"
                  @change="(data: HostInfo[]) => handleIpListChange(data, 'follower')">
                  <template #submitTips="{ hostList }">
                    <I18nT
                      keypath="需n台_已选n台"
                      style="font-size: 14px; color: #63656e"
                      tag="span">
                      <span style="font-weight: bold; color: #2dcb56">3</span>
                      <span style="font-weight: bold; color: #3a84ff">{{ hostList.length }}</span>
                    </I18nT>
                  </template>
                  <template #desc>
                    {{ t('需n台', { n: 3 }) }}
                  </template>
                </IpSelector>
              </div>
              <RenderHostTable
                v-model:data="formData.details.nodes.follower"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <DbFormItem
              :label="t('Observer节点')"
              property="details.nodes.observer">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.observer"
                :disable-dialog-submit-method="optionalNodeDisableDialogSubmitMethod"
                :disable-host-method="(data: HostInfo) => disableHostMethod(data, ['follower', 'hot', 'warm'])"
                :show-view="false"
                @change="(data: HostInfo[]) => handleIpListChange(data, 'observer')">
                <template #submitTips="{ hostList }">
                  <I18nT
                    keypath="若选择至少需要n台，已选m台"
                    style="font-size: 14px; color: #63656e"
                    tag="span">
                    <span style="font-weight: bold; color: #2dcb56">2</span>
                    <span style="font-weight: bold; color: #3a84ff">{{ hostList.length }}</span>
                  </I18nT>
                </template>
                <template #desc>
                  {{ t('若选择至少需要n台', [2]) }}
                </template>
              </IpSelector>
              <RenderHostTable
                v-model:data="formData.details.nodes.observer"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <BkFormItem label=" ">
              <BkAlert
                style="width: 655px"
                :theme="tipTheme"
                :title="t('请保证温/热节点至少存在一种')" />
            </BkFormItem>
            <DbFormItem
              :label="t('热节点')"
              property="details.nodes.hot">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.hot"
                :disable-dialog-submit-method="optionalNodeDisableDialogSubmitMethod"
                :disable-host-method="(data: HostInfo) => disableHostMethod(data, ['observer', 'follower', 'warm'])"
                :show-view="false"
                @change="(data: HostInfo[]) => handleIpListChange(data, 'hot')">
                <template #submitTips="{ hostList }">
                  <I18nT
                    keypath="若选择至少需要n台，已选m台"
                    style="font-size: 14px; color: #63656e"
                    tag="span">
                    <span style="font-weight: bold; color: #2dcb56">2</span>
                    <span style="font-weight: bold; color: #3a84ff">{{ hostList.length }}</span>
                  </I18nT>
                </template>
                <template #desc>
                  {{ t('若选择至少需要n台', [2]) }}
                </template>
              </IpSelector>
              <RenderHostTable
                v-model:data="formData.details.nodes.hot"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <DbFormItem
              :label="t('温节点')"
              property="details.nodes.warm">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.warm"
                :disable-dialog-submit-method="optionalNodeDisableDialogSubmitMethod"
                :disable-host-method="(data: HostInfo) => disableHostMethod(data, ['follower', 'observer', 'hot'])"
                :show-view="false"
                @change="(data: HostInfo[]) => handleIpListChange(data, 'warm')">
                <template #submitTips="{ hostList }">
                  <I18nT
                    keypath="若选择至少需要n台，已选m台"
                    style="font-size: 14px; color: #63656e"
                    tag="span">
                    <span style="font-weight: bold; color: #2dcb56">2</span>
                    <span style="font-weight: bold; color: #3a84ff">{{ hostList.length }}</span>
                  </I18nT>
                </template>
                <template #desc>
                  {{ t('若选择至少需要n台', [2]) }}
                </template>
              </IpSelector>
              <RenderHostTable
                v-model:data="formData.details.nodes.warm"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
          </div>
          <div
            v-else
            class="mb-24">
            <BkFormItem
              :label="t('Follower节点')"
              required>
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.follower.spec_id"
                  required>
                  <SpecSelector
                    ref="specFollowerRef"
                    v-model="formData.details.resource_spec.follower.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="doris"
                    machine-type="doris_follower"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.follower.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.DORIS, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.follower.spec_id),
                    labels: formData.details.resource_spec.follower.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.follower.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.follower.count"
                  required>
                  <DbInput
                    v-model="formData.details.resource_spec.follower.count"
                    disabled
                    type="number" />
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem :label="t('Observer节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.observer.spec_id">
                  <SpecSelector
                    ref="specObserverRef"
                    v-model="formData.details.resource_spec.observer.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="doris"
                    machine-type="doris_observer"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.observer.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.DORIS, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.observer.spec_id),
                    labels: formData.details.resource_spec.observer.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.observer.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.observer.count">
                  <DbInput
                    v-model="formData.details.resource_spec.observer.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="0"
                    type="number" />
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem label=" ">
              <BkAlert
                style="width: 655px"
                :theme="tipTheme"
                :title="t('请保证温/热节点至少存在一种')" />
            </BkFormItem>
            <BkFormItem :label="t('热节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.hot.spec_id">
                  <SpecSelector
                    ref="specHotRef"
                    v-model="formData.details.resource_spec.hot.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="doris"
                    machine-type="doris_backend"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.hot.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.DORIS, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.hot.spec_id),
                    labels: formData.details.resource_spec.hot.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.hot.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.hot.count">
                  <DbInput
                    v-model="formData.details.resource_spec.hot.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="0"
                    type="number" />
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem :label="t('温节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.warm.spec_id">
                  <SpecSelector
                    ref="specWarmRef"
                    v-model="formData.details.resource_spec.warm.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="doris"
                    machine-type="doris_backend"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.warm.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.DORIS, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.warm.spec_id),
                    labels: formData.details.resource_spec.warm.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.warm.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.warm.count">
                  <DbInput
                    v-model="formData.details.resource_spec.warm.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="0"
                    type="number" />
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem
              v-db-console="'common.dorisColdResource'"
              :label="t('启用低频存储')"
              required>
              <BkSwitcher
                v-model="formData.details.enable_cold_storage"
                :disabled="modifyState.isAdjustApply" />
            </BkFormItem>
            <BkFormItem :label="t('总容量')">
              <DbInput
                disabled
                :model-value="totalCapacity"
                style="width: 184px" />
              <span class="input-desc">G</span>
            </BkFormItem>
          </div>
        </Transition>
      </DbCard>
      <DbCard :title="t('补充信息')">
        <EstimatedCost
          :params="{
            db_type: DBTypes.DORIS,
            resource_spec: formData.details.resource_spec,
          }" />
        <NotifyRelatedPersons
          ref="notifyRelatedPersonsRef"
          v-model="formData.config.send_msg_config"
          :biz-id="formData.bk_biz_id"
          :db-type="DBTypes.DORIS" />
        <BkFormItem :label="t('备注')">
          <DbInput
            v-model="formData.remark"
            :disabled="modifyState.isAdjustApply"
            :maxlength="100"
            :placeholder="t('请提供更多有用信息申请信息_以获得更快审批')"
            style="width: 655px"
            type="textarea" />
        </BkFormItem>
      </DbCard>
    </DbForm>
    <TicketModifyRemark />
    <template #action>
      <div>
        <BkButton
          class="w-88"
          :loading="baseState.isSubmitting"
          theme="primary"
          @click="handleSubmit">
          {{ modifyState.submitText || t('提交') }}
        </BkButton>
        <DbResetButton
          class="ml-8"
          :confirm-handler="handleReset"
          :content="modifyState.resetContent"
          :disabled="baseState.isSubmitting || isModifyUnchanged" />
        <BkButton
          class="ml-8 w-88"
          :disabled="baseState.isSubmitting"
          @click="handleCancel">
          {{ t('取消') }}
        </BkButton>
      </div>
    </template>
  </SmartAction>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import { type ComputedRef, inject } from 'vue';
  import { useI18n } from 'vue-i18n';

  import type { Doris } from '@services/model/ticket/ticket';
  import type { BizItem, HostInfo } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MessageTypes, TicketTypes } from '@common/const';

  import DbForm from '@components/db-form/index.vue';
  import IpSelector from '@components/ip-selector/IpSelector.vue';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import ClusterAlias from '@views/db-manage/common/apply-items/ClusterAlias.vue';
  import ClusterName from '@views/db-manage/common/apply-items/ClusterName.vue';
  import DeployVersion from '@views/db-manage/common/apply-items/DeployVersion.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements/BigData.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import RenderHostTable from '@views/db-manage/common/big-data-host-table/RenderHostTable.vue';
  import TagOperation from '@views/db-manage/common/cluster-batch-add-tag/components/tag-operation/Index.vue';
  import { useDeployClusterTags } from '@views/db-manage/common/deploy-cluster-tag/hooks/useDeployClusterTags';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import { checkDbConsole } from '@utils';

  type NodeType = 'follower' | 'observer' | 'hot' | 'warm';

  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();

  const dorisTicketDetail = useTicketDetail<Doris.Apply>(TicketTypes.DORIS_APPLY, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const { send_msg_config: sendMsgConfig } = ticketDetail.config;

      // 集群标签按单键对象数组存储，转 key/value 行回显
      initEditorTags(details.tags);

      Object.assign(formData, {
        bk_biz_id: ticketDetail.bk_biz_id,
        config: {
          send_msg_config: {
            is_send: sendMsgConfig?.is_send ?? true,
            msg_type: sendMsgConfig?.msg_type ?? [MessageTypes.MAIL, MessageTypes.RTX],
            receiver__username: sendMsgConfig?.is_send ? (sendMsgConfig.receiver__username?.split(',') ?? []) : [],
          },
        },
        remark: ticketDetail.remark,
      });
      Object.assign(formData.details, {
        bk_cloud_id: details.bk_cloud_id,
        city_code: details.city_code,
        cluster_alias: details.cluster_alias,
        cluster_name: details.cluster_name,
        db_version: details.db_version,
        disaster_tolerance_level: details.disaster_tolerance_level,
        enable_cold_storage: details.enable_cold_storage,
        http_port: details.http_port,
        ip_source: details.ip_source,
        query_port: details.query_port,
      });

      if (details.ip_source === 'resource_pool') {
        const resourceSpec = Object.entries(details.resource_spec!).reduce((prev, [specType, specInfo]) => {
          const labels = (specInfo.labels || []).map((labelItem, labelIndex) => ({
            id: Number(labelItem),
            value: specInfo.label_names[labelIndex],
          }));
          // 兼容历史数据
          if (specType === 'cold') {
            return Object.assign(prev, {
              warm: {
                count: specInfo.count,
                labels,
                spec_id: specInfo.spec_id,
              },
            });
          }
          return Object.assign(prev, {
            [specType]: {
              count: specInfo.count,
              labels,
              spec_id: specInfo.spec_id,
            },
          });
        }, {});
        const subzoneIds = details.resource_spec!.follower.location_spec.sub_zone_ids || [];
        // 后端会把容灾级别统一改写为尽量分散，而页面只在「无容灾要求」时提交园区；带园区的单据按无容灾回填，否则园区会丢
        if (subzoneIds.length > 0) {
          formData.details.disaster_tolerance_level = Affinity.NONE;
        }
        Object.assign(formData.details, {
          // 单据只保存数量大于 0 的角色，以默认值为底，改单「重置」时才能清掉用户新填的角色
          resource_spec: Object.assign(genDefaultFormData().details.resource_spec, resourceSpec),
          sub_zone_ids: subzoneIds,
        });
        nextTick(() => {
          regionRequirementsRef.value!.setInitSubzone(subzoneIds);
        });
      }
    },
  });

  const makeMapByHostId = (hostList: HostInfo[]) =>
    hostList.reduce(
      (result, item) => ({
        ...result,
        [item.host_id]: true,
      }),
      {} as Record<number, boolean>,
    );

  const genDefaultFormData = () => ({
    bk_biz_id: '' as number | '',
    config: {
      send_msg_config: {
        is_send: true,
        msg_type: [MessageTypes.MAIL, MessageTypes.RTX],
        receiver__username: [] as string[],
      },
    },
    details: {
      bk_cloud_id: 0,
      city_code: '',
      city_name: '',
      cluster_alias: '',
      cluster_name: '',
      db_app_abbr: '',
      db_version: '',
      disaster_tolerance_level: Affinity.MAX_EACH_ZONE_EQUAL, // 同 affinity
      enable_cold_storage: false,
      http_port: 8030,
      ip_source: 'resource_pool',
      nodes: {
        follower: [] as Array<HostInfo>,
        hot: [] as Array<HostInfo>,
        observer: [] as Array<HostInfo>,
        warm: [] as Array<HostInfo>,
      },
      query_port: 9030,
      resource_spec: {
        follower: {
          count: 3,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
        hot: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
        observer: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
        warm: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
      },
      sub_zone_ids: [] as number[],
      sub_zone_names: [] as string[],
    },
    remark: '',
    ticket_type: TicketTypes.DORIS_APPLY,
  });

  const regionRequirementsRef = useTemplateRef('regionRequirements');

  const formRef = ref<InstanceType<typeof DbForm>>();
  const specFollowerRef = ref<InstanceType<typeof SpecSelector>>();
  const specObserverRef = ref<InstanceType<typeof SpecSelector>>();
  const specHotRef = ref<InstanceType<typeof SpecSelector>>();
  const specWarmRef = ref<InstanceType<typeof SpecSelector>>();
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');
  const totalCapacity = ref(0);
  const isClickSubmit = ref(false);
  const cloudInfo = ref({
    id: '' as number | string,
    name: '',
  });

  const formData = reactive(genDefaultFormData());

  const { getSubmitTags, initEditorTags, resetEditorTags, tagEditorData, tagEditorKey, tagOperationRef } =
    useDeployClusterTags();

  const tipTheme = computed(() => {
    if (isClickSubmit.value === false) {
      return 'info';
    }

    let isPass = false;
    if (formData.details.ip_source === 'resource_pool') {
      const { hot, warm } = formData.details.resource_spec;
      isPass = Boolean(hot.spec_id && hot.count) || Boolean(warm.spec_id && warm.count);
    } else {
      const { hot, warm } = formData.details.nodes;
      isPass = hot.length > 0 || warm.length > 0;
    }

    return isPass ? 'info' : 'danger';
  });

  const rules = {
    'details.http_port': [
      {
        message: t('9010 和 9020 为服务内部占用端口'),
        trigger: 'change',
        validator: (value: number) => value !== 9010 && value !== 9020,
      },
      {
        message: t('与查询端口互斥'),
        trigger: 'change',
        validator: (value: number) => value !== formData.details.query_port,
      },
    ],
    'details.nodes.follower': [
      {
        message: t('固定为n台', [3]),
        trigger: 'change',
        validator: (value: Array<HostInfo>) => value.length === 3,
      },
    ],
    'details.nodes.hot': [
      {
        message: t('请保证温/热节点至少存在一种'),
        trigger: 'change',
        validator: () => formData.details.nodes.hot.length > 0 || formData.details.nodes.warm.length > 0,
      },
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: Array<HostInfo>) => {
          if (value.length === 0) {
            return true;
          }
          return value.length >= 2;
        },
      },
    ],
    'details.nodes.observer': [
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: Array<HostInfo>) => {
          if (value.length === 0) {
            return true;
          }
          return value.length >= 2;
        },
      },
    ],
    'details.nodes.warm': [
      {
        message: t('请保证温/热节点至少存在一种'),
        trigger: 'change',
        validator: () => formData.details.nodes.hot.length > 0 || formData.details.nodes.warm.length > 0,
      },
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: Array<HostInfo>) => {
          if (value.length === 0) {
            return true;
          }
          return value.length >= 2;
        },
      },
    ],
    'details.query_port': [
      {
        message: t('9010 和 9020 为服务内部占用端口'),
        trigger: 'change',
        validator: (value: number) => value !== 9010 && value !== 9020,
      },
      {
        message: t('与http端口互斥'),
        trigger: 'change',
        validator: (value: number) => value !== formData.details.http_port,
      },
    ],
    'details.resource_spec.follower.count': [
      {
        message: t('固定为n台', [3]),
        trigger: 'change',
        validator: (value: number) => value === 3,
      },
    ],
    'details.resource_spec.hot.count': [
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: number) => {
          if (value === 0) {
            return true;
          }
          return value >= 2;
        },
      },
    ],
    'details.resource_spec.hot.spec_id': [
      {
        message: t('规格不能为空'),
        trigger: 'change',
        validator: (value: number | string) => {
          if (formData.details.resource_spec.hot.count > 0) {
            return !!value;
          }
          return true;
        },
      },
    ],
    'details.resource_spec.observer.count': [
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: number) => {
          if (value === 0) {
            return true;
          }
          return value >= 2;
        },
      },
    ],
    'details.resource_spec.observer.spec_id': [
      {
        message: t('规格不能为空'),
        trigger: 'change',
        validator: (value: number | string) => {
          if (formData.details.resource_spec.observer.count > 0) {
            return !!value;
          }
          return true;
        },
      },
    ],
    'details.resource_spec.warm.count': [
      {
        message: t('若选择至少需要n台', [2]),
        trigger: 'change',
        validator: (value: number) => {
          if (value === 0) {
            return true;
          }
          return value >= 2;
        },
      },
    ],
    'details.resource_spec.warm.spec_id': [
      {
        message: t('规格不能为空'),
        trigger: 'change',
        validator: (value: number | string) => {
          if (formData.details.resource_spec.warm.count > 0) {
            return !!value;
          }
          return true;
        },
      },
    ],
  };

  watch(
    [() => formData.details.resource_spec.hot, () => formData.details.resource_spec.warm],
    ([newHotSpec, newWarmSpec]) => {
      const hotCount = Number(newHotSpec.count);
      const warmCount = Number(newWarmSpec.count);
      if (specHotRef.value && specWarmRef.value) {
        const { storage_spec: hotStorageSpec = [] } = specHotRef.value.getData();
        const { storage_spec: warmStorageSpec = [] } = specWarmRef.value.getData();
        const hotDisk = hotStorageSpec.reduce((total, item) => total + Number(item.min || 0), 0);
        const warmDisk = warmStorageSpec.reduce((total, item) => total + Number(item.min || 0), 0);
        totalCapacity.value = hotDisk * hotCount + warmCount * warmDisk;
      }
    },
    { deep: true, flush: 'post' },
  );

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();
  const serviceApply = inject(serviceApplyKey);

  // 切换业务，需要重置 IP 相关的选择
  const handleChangeBiz = (info: BizItem) => {
    const bizChanged = applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
    if (!bizChanged) {
      return;
    }
    formData.details.nodes.hot = [];
    formData.details.nodes.warm = [];
    formData.details.nodes.observer = [];
    formData.details.nodes.follower = [];
  };

  /**
   * 变更所属管控区域
   */
  const handleCloudChange = (info: { id: number | string; name: string }) => {
    cloudInfo.value = info;

    formData.details.nodes.hot = [];
    formData.details.nodes.warm = [];
    formData.details.nodes.follower = [];
    formData.details.nodes.observer = [];
  };

  // 主机节点互斥
  const disableHostMethod = (data: HostInfo, mutexNodeTypes: NodeType[]) => {
    const tipMap = {
      follower: t('主机已被Follower节点使用'),
      hot: t('主机已被热节点使用'),
      observer: t('主机已被Observer节点使用'),
      warm: t('主机已被温节点使用'),
    };

    for (const mutexNodeType of mutexNodeTypes) {
      const hostMap = makeMapByHostId(formData.details.nodes[mutexNodeType]);
      if (hostMap[data.host_id]) {
        return tipMap[mutexNodeType];
      }
    }
    return false;
  };

  // follower 节点 IP 选择器提交
  const followerDisableDialogSubmitMethod = (hostList: HostInfo[]) =>
    hostList.length === 3 ? false : t('需要n台', { n: 3 });
  // observer、hot、warm 节点 IP 选择器提交
  const optionalNodeDisableDialogSubmitMethod = (hostList: HostInfo[]) => {
    if (hostList.length === 0) {
      return false;
    }
    return hostList.length >= 2 ? false : t('若选择至少需要n台', [2]);
  };

  // 更新节点IP
  const handleIpListChange = (data: HostInfo[], nodeType: NodeType) => {
    formData.details.nodes[nodeType] = data;
  };

  const getNodeList = (ipList: Array<HostInfo>) =>
    ipList.map((item) => ({
      bk_biz_id: item.biz.id,
      bk_cloud_id: item.cloud_area.id,
      bk_host_id: item.host_id,
      ip: item.ip,
    }));

  /**
   * 组装提交的 details；「重置」置灰的计算属性也会调用，须保持无副作用
   */
  const getDetails = () => {
    const { details }: { details: Record<string, any> } = _.cloneDeep(formData);

    if (!checkDbConsole('common.dorisColdResource')) {
      delete details.enable_cold_storage;
    }

    if (formData.details.ip_source === 'resource_pool') {
      delete details.nodes;

      const regionAndDisasterParams = regionRequirementsRef.value!.getValue();

      const result = {
        ...details,
        resource_spec: {
          follower: {
            ...details.resource_spec.follower,
            ...specFollowerRef.value!.getData(),
            ...regionAndDisasterParams,
            count: Number(details.resource_spec.follower.count),
            label_names: details.resource_spec.follower.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.follower.labels.map((item: { id: number }) => String(item.id)),
          },
        },
      };

      const observerCount = Number(details.resource_spec.observer.count);
      const hotCount = Number(details.resource_spec.hot.count);
      const warmCount = Number(details.resource_spec.warm.count);
      if (observerCount > 0) {
        Object.assign(result.resource_spec, {
          observer: {
            ...details.resource_spec.observer,
            ...specObserverRef.value!.getData(),
            ...regionAndDisasterParams,
            count: observerCount,
            label_names: details.resource_spec.observer.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.observer.labels.map((item: { id: number }) => String(item.id)),
          },
        });
      }
      if (hotCount > 0) {
        Object.assign(result.resource_spec, {
          hot: {
            ...details.resource_spec.hot,
            ...specHotRef.value!.getData(),
            ...regionAndDisasterParams,
            count: hotCount,
            label_names: details.resource_spec.hot.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.hot.labels.map((item: { id: number }) => String(item.id)),
          },
        });
      }
      if (warmCount > 0) {
        Object.assign(result.resource_spec, {
          warm: {
            ...details.resource_spec.warm,
            ...specWarmRef.value!.getData(),
            ...regionAndDisasterParams,
            count: warmCount,
            label_names: details.resource_spec.warm.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.warm.labels.map((item: { id: number }) => String(item.id)),
          },
        });
      }
      return result;
    }

    delete details.resource_spec;

    return {
      ...details,
      nodes: {
        follower: getNodeList(formData.details.nodes.follower),
        hot: getNodeList(formData.details.nodes.hot),
        observer: getNodeList(formData.details.nodes.observer),
        warm: getNodeList(formData.details.nodes.warm),
      },
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value) {
      return false;
    }
    if (formData.details.ip_source === 'resource_pool') {
      const specRefList = [specFollowerRef.value, specObserverRef.value, specHotRef.value, specWarmRef.value];
      if (!regionRequirementsRef.value || !specRefList.every(Boolean)) {
        return false;
      }
    }
    return modifyState.getDiffList(getDetails()).length < 1;
  });

  // 提交
  const handleSubmit = () => {
    isClickSubmit.value = true;
    // 表单校验与标签校验并行，错误同时展示；标签半填返回 null 阻断提交
    Promise.all([formRef.value!.validate(), getSubmitTags()]).then(([, tags]) => {
      if (tipTheme.value === 'danger' && formData.details.ip_source === 'resource_pool') {
        return Promise.reject(t('请保证温/热节点至少存在一种'));
      }

      if (tags === null) {
        return;
      }

      baseState.isSubmitting = true;

      const params = {
        ...formData,
        config: {
          send_msg_config: notifyRelatedPersonsRef.value!.getValue(),
        },
        details: {
          ...getDetails(),
          tags,
        },
      };
      // 若业务没有英文名称则先创建业务英文名称再创建单据，否则直接创建单据
      if (bizState.hasEnglishName) {
        handleCreateTicket(params);
      } else {
        handleCreateAppAbbr(params);
      }
    });
  };

  // 重置表单
  const handleReset = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      dorisTicketDetail?.refresh();
      return;
    }
    isClickSubmit.value = false;
    Object.assign(formData, genDefaultFormData());
    // 标签编辑器随重建回到默认空白行
    resetEditorTags();
    formRef.value!.clearValidate();
    nextTick(() => {
      window.changeConfirm = false;
    });
  };

  defineExpose({
    routerBack() {
      if (!route.query.from) {
        router.back();
        return;
      }
      router.push({
        name: route.query.from as string,
      });
    },
  });
</script>
<style lang="less">
  .apply-doris-page {
    display: block;

    .db-card {
      & ~ .db-card {
        margin-top: 20px;
      }
    }

    .bk-radio-group {
      width: 435px;

      .bk-radio-button {
        flex: auto;
      }
    }

    .item-input {
      width: 435px;
    }

    .input-desc {
      padding-left: 12px;
      font-size: 12px;
      line-height: 20px;
      color: #63656e;
    }

    .tag-setting-panel {
      max-width: 1000px;
      padding: 16px;
      background-color: #f5f7fa;
      border-radius: 2px;
    }

    .tag-helper {
      margin-top: 8px;
      font-size: 12px;
      line-height: 20px;
      color: #979ba5;
    }

    .resource-pool-item {
      width: 655px;
      padding: 24px 0;
      background-color: #f5f7fa;
      border-radius: 2px;

      .bk-form-item {
        .bk-form-label {
          width: 120px !important;
        }

        .bk-form-content {
          margin-left: 120px !important;

          .dbm-select,
          .dbm-input {
            width: 314px !important;
          }
        }
      }
    }
  }
</style>
