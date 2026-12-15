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
    class="apply-es-page"
    :offset-target="getSmartActionOffsetTarget">
    <TicketModifyAlert />
    <DbForm
      ref="formRef"
      auto-label-width
      :model="formData"
      :rules="rules"
      style="margin-bottom: 16px">
      <DbCard :title="t('基本信息')">
        <BusinessItems
          v-model:app-abbr="formData.details.db_app_abbr"
          v-model:biz-id="formData.bk_biz_id"
          perrmision-action-id="es_apply"
          @change-biz="handleChangeBiz" />
        <ClusterName
          v-model="formData.details.cluster_name"
          :biz-id="formData.bk_biz_id"
          :cluster-type="ClusterTypes.ES"
          :db-app-abbr="formData.details.db_app_abbr" />
        <ClusterAlias
          v-model="formData.details.cluster_alias"
          :biz-id="formData.bk_biz_id"
          cluster-type="es" />
        <BkFormItem :label="t('集群标签')">
          <div class="tag-setting-panel">
            <TagOperation
              :key="tagEditorKey"
              ref="tagOperationRef"
              :allow-key-value-empty="false"
              :biz-id="formData.bk_biz_id"
              :data="tagEditorData" />
          </div>
          <p class="tag-helper">{{ t('部署完成后，标签将自动绑定到该集群。') }}</p>
        </BkFormItem>
      </DbCard>
      <RegionRequirements
        ref="regionRequirements"
        v-model="formData.details"
        @cloud-change="handleCloudChange" />
      <DbCard :title="t('部署需求')">
        <BkFormItem
          :label="t('ES版本')"
          property="details.db_version"
          required>
          <DeployVersion
            v-model="formData.details.db_version"
            :db-type="DBTypes.ES"
            query-key="es" />
        </BkFormItem>
        <BkFormItem
          :label="t('访问端口')"
          property="details.http_port"
          required>
          <DbInput
            v-model="formData.details.http_port"
            clearable
            :disabled="modifyState.isAdjustApply"
            :min="1"
            show-clear-only-hover
            style="width: 185px"
            type="number" />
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
              :label="t('Master节点')"
              property="details.nodes.master"
              required>
              <div>
                <IpSelector
                  :biz-id="formData.bk_biz_id"
                  :cloud-info="cloudInfo"
                  :data="formData.details.nodes.master"
                  :disable-dialog-submit-method="masterDisableDialogSubmitMethod"
                  :disable-host-method="masterDisableHostMethod"
                  :os-types="[OSTypes.Linux]"
                  required
                  :show-view="false"
                  style="display: inline-block"
                  @change="handleMasterIpListChange">
                  <template #submitTips="{ hostList }">
                    <I18nT
                      keypath="至少n台_已选n台"
                      style="font-size: 14px; color: #63656e"
                      tag="span">
                      <span style="font-weight: bold; color: #2dcb56"> 3 </span>
                      <span style="font-weight: bold; color: #3a84ff"> {{ hostList.length }} </span>
                    </I18nT>
                  </template>
                  <template #desc>
                    {{ t('至少3台_且为奇数_建议规格至少2核4G') }}
                  </template>
                </IpSelector>
              </div>
              <RenderHostTable
                v-model:data="formData.details.nodes.master"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <DbFormItem
              :label="t('Client节点')"
              property="details.nodes.client">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.client"
                :disable-host-method="clientDisableHostMethod"
                :os-types="[OSTypes.Linux]"
                :show-view="false"
                @change="handleClientIpListChange" />
              <RenderHostTable
                v-model:data="formData.details.nodes.client"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <BkFormItem label=" ">
              <BkAlert
                style="width: 655px"
                :theme="tipTheme"
                :title="t('请确保冷节点和热节点的总数至少为一台')" />
            </BkFormItem>
            <DbFormItem
              :label="t('热节点')"
              property="details.nodes.hot">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.hot"
                :disable-host-method="hotDisableHostMethod"
                :os-types="[OSTypes.Linux]"
                :show-view="false"
                @change="handleHotIpListChange" />
              <WithInstanceHostTable
                v-model:data="formData.details.nodes.hot"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
            <DbFormItem
              :label="t('冷节点')"
              property="details.nodes.cold">
              <IpSelector
                :biz-id="formData.bk_biz_id"
                :cloud-info="cloudInfo"
                :data="formData.details.nodes.cold"
                :disable-host-method="coldDisableHostMethod"
                :os-types="[OSTypes.Linux]"
                :show-view="false"
                @change="handleColdIpListChange" />
              <WithInstanceHostTable
                v-model:data="formData.details.nodes.cold"
                :biz-id="formData.bk_biz_id" />
            </DbFormItem>
          </div>
          <div
            v-else
            class="mb-24">
            <BkFormItem
              :label="t('Master节点')"
              required>
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.master.spec_id"
                  required>
                  <SpecSelector
                    ref="specMasterRef"
                    v-model="formData.details.resource_spec.master.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="es"
                    machine-type="es_master"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.master.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.ES, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.master.spec_id),
                    labels: formData.details.resource_spec.master.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.master.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.master.count"
                  required>
                  <DbInput
                    v-model="formData.details.resource_spec.master.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="3"
                    type="number" />
                  <span class="input-desc">{{ t('至少3台_且为奇数') }}</span>
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem :label="t('Client节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.client.spec_id">
                  <SpecSelector
                    ref="specClientRef"
                    v-model="formData.details.resource_spec.client.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="es"
                    machine-type="es_client"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.client.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.ES, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.client.spec_id),
                    labels: formData.details.resource_spec.client.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.client.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.client.count">
                  <div style="display: flex; align-items: center">
                    <span style="flex-shrink: 0">
                      <DbInput
                        v-model="formData.details.resource_spec.client.count"
                        :disabled="modifyState.isAdjustApply"
                        :min="0"
                        type="number" />
                    </span>
                  </div>
                </BkFormItem>
                <BkFormItem
                  v-if="isLoadBalanceShow && Number(formData.details.resource_spec.client.count) > 0"
                  class="no-required-mark"
                  :label="t('负载均衡')"
                  :required="false">
                  <BkCheckbox
                    v-model="formData.details.apply_clb"
                    v-db-console="'common.clb'"
                    :disabled="modifyState.isAdjustApply">
                    CLB
                  </BkCheckbox>
                  <BkCheckbox
                    v-model="formData.details.apply_polaris"
                    v-db-console="'common.polaris'"
                    :disabled="modifyState.isAdjustApply">
                    {{ t('北极星') }}
                  </BkCheckbox>
                  <div class="load-balance-tips">
                    {{
                      t(
                        '集群默认通过域名访问。如需流量分发更均衡，可启用 CLB、北极星；未启用的，之后也可在集群列表启用。',
                      )
                    }}
                  </div>
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem label=" ">
              <BkAlert
                style="width: 655px"
                :theme="tipTheme"
                :title="t('请确保冷节点和热节点的总数至少为一台')" />
            </BkFormItem>
            <BkFormItem :label="t('热节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.hot.spec_id"
                  required>
                  <SpecSelector
                    ref="specHotRef"
                    v-model="formData.details.resource_spec.hot.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="es"
                    machine-type="es_datanode"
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
                    resource_types: [DBTypes.ES, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.hot.spec_id),
                    labels: formData.details.resource_spec.hot.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.hot.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.hot.count"
                  required>
                  <DbInput
                    v-model="formData.details.resource_spec.hot.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="0"
                    type="number" />
                </BkFormItem>
              </div>
            </BkFormItem>
            <BkFormItem :label="t('冷节点')">
              <div class="resource-pool-item">
                <BkFormItem
                  :label="t('规格')"
                  property="details.resource_spec.cold.spec_id">
                  <SpecSelector
                    ref="specColdRef"
                    v-model="formData.details.resource_spec.cold.spec_id"
                    :biz-id="formData.bk_biz_id"
                    :city="formData.details.city_code"
                    :cloud-id="formData.details.bk_cloud_id"
                    cluster-type="es"
                    machine-type="es_datanode"
                    :subzone-ids="formData.details.sub_zone_ids" />
                </BkFormItem>
                <ResourcePreview
                  v-model:tag-list="formData.details.resource_spec.cold.labels"
                  :biz-id="formData.bk_biz_id"
                  :params="{
                    city: formData.details.city_name,
                    subzones: formData.details.sub_zone_names.join('，'),
                    subzone_ids: formData.details.sub_zone_ids.join(','),
                    for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                    resource_types: [DBTypes.ES, 'PUBLIC'],
                    spec_id: Number(formData.details.resource_spec.cold.spec_id),
                    labels: formData.details.resource_spec.cold.labels.map((item) => item.id).join(','),
                  }"
                  property="details.resource_spec.cold.labels" />
                <BkFormItem
                  :label="t('数量')"
                  property="details.resource_spec.cold.count">
                  <DbInput
                    v-model="formData.details.resource_spec.cold.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="0"
                    type="number" />
                </BkFormItem>
              </div>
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
            db_type: DBTypes.ES,
            resource_spec: formData.details.resource_spec,
          }" />
        <NotifyRelatedPersons
          ref="notifyRelatedPersonsRef"
          v-model="formData.config.send_msg_config"
          :biz-id="formData.bk_biz_id"
          :db-type="DBTypes.ES" />
        <BkFormItem :label="t('备注')">
          <DbInput
            v-model="formData.remark"
            :disabled="modifyState.isAdjustApply"
            :maxlength="500"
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
          :loading="baseState.isSubmitting"
          style="width: 88px"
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
  import { useRoute, useRouter } from 'vue-router';

  import type { Es } from '@services/model/ticket/ticket';
  import type { BizItem, HostInfo } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MessageTypes, OSTypes, TicketTypes } from '@common/const';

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
  import WithInstanceHostTable, {
    type IHostTableDataWithInstance,
  } from '@views/db-manage/common/big-data-host-table/es-host-table/index.vue';
  import RenderHostTable from '@views/db-manage/common/big-data-host-table/RenderHostTable.vue';
  import TagOperation from '@views/db-manage/common/cluster-batch-add-tag/components/tag-operation/Index.vue';
  import { useDeployClusterTags } from '@views/db-manage/common/deploy-cluster-tag/hooks/useDeployClusterTags';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import { checkDbConsole } from '@utils';

  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();

  const esTicketDetail = useTicketDetail<Es.Apply>(TicketTypes.ES_APPLY, {
    onSuccess(ticketDetail) {
      const { config, details } = ticketDetail;
      const { send_msg_config: sendMsgConfig } = config;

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
        apply_clb: details.apply_clb,
        apply_polaris: details.apply_polaris,
        bk_cloud_id: details.bk_cloud_id,
        city_code: details.city_code,
        cluster_alias: details.cluster_alias,
        cluster_name: details.cluster_name,
        db_version: details.db_version,
        disaster_tolerance_level: details.disaster_tolerance_level,
        http_port: details.http_port,
        ip_source: details.ip_source,
      });

      if (details.ip_source === 'resource_pool') {
        const resourceSpec = Object.entries(details.resource_spec!).reduce((prev, [specType, specInfo]) => {
          const labels = (specInfo.labels || []).map((labelItem, labelIndex) => ({
            id: Number(labelItem),
            value: specInfo.label_names[labelIndex],
          }));
          return Object.assign(prev, {
            [specType]: {
              count: specInfo.count,
              labels,
              spec_id: specInfo.spec_id,
            },
          });
        }, {});
        const subzoneIds = details.resource_spec!.master.location_spec.sub_zone_ids || [];
        // 后端会把容灾级别统一改写为尽量分散，而页面只在「无容灾要求」时提交园区；带园区的单据按无容灾回填，否则园区会丢
        if (subzoneIds.length > 0) {
          formData.details.disaster_tolerance_level = Affinity.NONE;
        }
        Object.assign(formData.details, {
          // 改单「重置」也走这段回填；数量为 0 的角色不提交，单据里没有的角色要回到默认值，否则会留着改过的规格与数量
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
      apply_clb: false,
      apply_polaris: false,
      bk_cloud_id: 0,
      city_code: '',
      city_name: '',
      cluster_alias: '',
      cluster_name: '',
      db_app_abbr: '',
      db_version: '',
      disaster_tolerance_level: Affinity.MAX_EACH_ZONE_EQUAL, // 同 affinity
      http_port: 9200,
      ip_source: 'resource_pool',
      nodes: {
        client: [] as Array<HostInfo>,
        cold: [] as Array<IHostTableDataWithInstance>,
        hot: [] as Array<IHostTableDataWithInstance>,
        master: [] as Array<HostInfo>,
      },
      resource_spec: {
        client: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
        cold: {
          count: 0,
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
        master: {
          count: 3,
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
    ticket_type: TicketTypes.ES_APPLY,
  });

  const formatIpDataWidthInstance = (data: HostInfo[]) =>
    data.map((item) => ({
      instance_num: 1,
      ...item,
    }));

  const regionRequirementsRef = useTemplateRef('regionRequirements');
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');

  const formRef = ref();
  const specMasterRef = ref();
  const specClientRef = ref();
  const specHotRef = ref();
  const specColdRef = ref();

  const formData = reactive(genDefaultFormData());

  const { getSubmitTags, initEditorTags, resetEditorTags, tagEditorData, tagEditorKey, tagOperationRef } =
    useDeployClusterTags();

  const totalCapacity = ref(0);

  const cloudInfo = reactive({
    id: '' as number | string,
    name: '',
  });
  const isClickSubmit = ref(false);

  const tipTheme = computed(() => {
    if (isClickSubmit.value === false) {
      return 'info';
    }

    const { cold, hot } = formData.details.resource_spec;

    const { cold: coldNodes, hot: hotNodes } = formData.details.nodes;
    const isPass =
      Boolean(hot.spec_id && hot.count) ||
      Boolean(cold.spec_id && cold.count) ||
      hotNodes.length > 0 ||
      coldNodes.length > 0;
    return isPass ? 'info' : 'danger';
  });

  // const isDefaultCity = computed(() => formData.details.city_code === 'default');

  const rules = {
    'details.nodes.cold': [
      {
        message: t('请保证冷/热节点至少存在一台'),
        trigger: 'change',
        validator: () => formData.details.nodes.hot.length > 0 || formData.details.nodes.cold.length > 0,
      },
    ],
    'details.nodes.hot': [
      {
        message: t('请保证冷/热节点至少存在一台'),
        trigger: 'change',
        validator: () => formData.details.nodes.hot.length > 0 || formData.details.nodes.cold.length > 0,
      },
    ],
    'details.nodes.master': [
      {
        message: t('Master节点数至少为3台_且为奇数'),
        trigger: 'change',
        validator: (value: Array<any>) => value.length >= 3 && value.length % 2 === 1,
      },
    ],
    'details.resource_spec.master.count': [
      {
        message: t('至少3台_且为奇数'),
        trigger: 'change',
        validator: (value: number) => value >= 3 && value % 2 === 1,
      },
    ],
  };

  watch(
    [() => formData.details.resource_spec.hot, () => formData.details.resource_spec.cold],
    () => {
      const hotCount = Number(formData.details.resource_spec.hot.count);
      const coldCount = Number(formData.details.resource_spec.cold.count);
      if (specHotRef.value && specColdRef.value) {
        const { storage_spec: hotStorageSpec = [] } = specHotRef.value.getData();
        const { storage_spec: coldStorageSpec = [] } = specColdRef.value.getData();
        const hotDisk = hotStorageSpec.reduce(
          (total: number, item: { min: number }) => total + Number(item.min || 0),
          0,
        );
        const coldDisk = coldStorageSpec.reduce(
          (total: number, item: { min: number }) => total + Number(item.min || 0),
          0,
        );
        totalCapacity.value = hotDisk * hotCount + coldCount * coldDisk;
      }
    },
    { deep: true, flush: 'post' },
  );

  // Client 数量归零时重置负载均衡选项，避免隐藏行携带残留 true 值提交
  watch(
    () => formData.details.resource_spec.client.count,
    (count) => {
      if (Number(count) === 0) {
        formData.details.apply_clb = false;
        formData.details.apply_polaris = false;
      }
    },
  );

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();
  const serviceApply = inject(serviceApplyKey);

  const isLoadBalanceShow = checkDbConsole('common.clb') || checkDbConsole('common.polaris');

  // 切换业务，需要重置 IP 相关的选择
  function handleChangeBiz(info: BizItem) {
    const bizChanged = applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
    if (!bizChanged) {
      return;
    }
    formData.details.nodes.hot = [];
    formData.details.nodes.cold = [];
    formData.details.nodes.client = [];
    formData.details.nodes.master = [];
  }

  /**
   * 变更所属管控区域
   */
  function handleCloudChange(info: { id: number | string; name: string }) {
    cloudInfo.id = info.id;
    cloudInfo.name = info.name;

    formData.details.nodes.hot = [];
    formData.details.nodes.cold = [];
    formData.details.nodes.client = [];
    formData.details.nodes.master = [];
  }

  // master、client、热节点、冷节点互斥
  const masterDisableHostMethod = (data: any) => {
    const clientHostMap = makeMapByHostId(formData.details.nodes.client);
    if (clientHostMap[data.host_id]) {
      return t('主机已被client节点使用');
    }
    const hotHostMap = makeMapByHostId(formData.details.nodes.hot);
    if (hotHostMap[data.host_id]) {
      return t('主机已被热节点使用');
    }
    const coldHostMap = makeMapByHostId(formData.details.nodes.cold);
    if (coldHostMap[data.host_id]) {
      return t('主机已被冷节点使用');
    }

    return false;
  };

  // master、client、热节点、冷节点互斥
  const clientDisableHostMethod = (data: any) => {
    const masterHostMap = makeMapByHostId(formData.details.nodes.master);
    if (masterHostMap[data.host_id]) {
      return t('主机已被Master节点使用');
    }
    const hotHostMap = makeMapByHostId(formData.details.nodes.hot);
    if (hotHostMap[data.host_id]) {
      return t('主机已被热节点使用');
    }
    const coldHostMap = makeMapByHostId(formData.details.nodes.cold);
    if (coldHostMap[data.host_id]) {
      return t('主机已被冷节点使用');
    }

    return false;
  };

  // master、client、热节点、冷节点互斥
  const hotDisableHostMethod = (data: any) => {
    const masterHostMap = makeMapByHostId(formData.details.nodes.master);
    if (masterHostMap[data.host_id]) {
      return t('主机已被Master节点使用');
    }
    const clientHostMap = makeMapByHostId(formData.details.nodes.client);
    if (clientHostMap[data.host_id]) {
      return t('主机已被client节点使用');
    }
    const coldHostMap = makeMapByHostId(formData.details.nodes.cold);
    if (coldHostMap[data.host_id]) {
      return t('主机已被冷节点使用');
    }

    return false;
  };

  // master、client、热节点、冷节点互斥
  const coldDisableHostMethod = (data: any) => {
    const masterHostMap = makeMapByHostId(formData.details.nodes.master);
    if (masterHostMap[data.host_id]) {
      return t('主机已被Master节点使用');
    }
    const clientHostMap = makeMapByHostId(formData.details.nodes.client);
    if (clientHostMap[data.host_id]) {
      return t('主机已被client节点使用');
    }
    const hotHostMap = makeMapByHostId(formData.details.nodes.hot);
    if (hotHostMap[data.host_id]) {
      return t('主机已被热节点使用');
    }
    return false;
  };

  // master 节点 IP 选择器提交
  const masterDisableDialogSubmitMethod = (hostList: Array<any>) =>
    hostList.length >= 3 ? false : t('至少n台', { n: 3 });
  // 更新 master 节点
  const handleMasterIpListChange = (data: HostInfo[]) => {
    formData.details.nodes.master = data;
  };
  // 更新 client 节点IP
  const handleClientIpListChange = (data: HostInfo[]) => {
    formData.details.nodes.client = data;
  };
  // 更新热节点IP
  const handleHotIpListChange = (data: HostInfo[]) => {
    formData.details.nodes.hot = formatIpDataWidthInstance(data);
  };
  // 更新冷节点IP
  const handleColdIpListChange = (data: HostInfo[]) => {
    formData.details.nodes.cold = formatIpDataWidthInstance(data);
  };

  const mapIpField = (ipList: Array<HostInfo>) =>
    ipList.map((item) => ({
      bk_biz_id: item.biz.id,
      bk_cloud_id: item.cloud_area.id,
      bk_host_id: item.host_id,
      ip: item.ip,
    }));
  const mapIpFieldWithInstance = (ipList: Array<IHostTableDataWithInstance>) =>
    ipList.map((item) => ({
      bk_biz_id: item.biz.id,
      bk_cloud_id: item.cloud_area.id,
      bk_host_id: item.host_id,
      instance_num: item.instance_num,
      ip: item.ip,
    }));

  /**
   * 组装提交的 details；「重置」置灰的计算属性也会调用，须保持无副作用
   */
  const getDetails = () => {
    const details: Record<string, any> = _.cloneDeep(formData.details);

    if (formData.details.ip_source === 'resource_pool') {
      delete details.nodes;

      const regionAndDisasterParams = regionRequirementsRef.value!.getValue();

      const result: Record<string, any> = {
        ...details,
        resource_spec: {
          master: {
            ...details.resource_spec.master,
            ...specMasterRef.value.getData(),
            ...regionAndDisasterParams,
            count: Number(details.resource_spec.master.count),
            label_names: details.resource_spec.master.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.master.labels.map((item: { id: number }) => String(item.id)),
          },
        },
      };

      const clientCount = Number(details.resource_spec.client.count);
      const hotCount = Number(details.resource_spec.hot.count);
      const coldCount = Number(details.resource_spec.cold.count);
      if (clientCount > 0) {
        result.resource_spec.client = {
          ...details.resource_spec.client,
          ...specClientRef.value.getData(),
          ...regionAndDisasterParams,
          count: clientCount,
          label_names: details.resource_spec.client.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.client.labels.map((item: { id: number }) => String(item.id)),
        };
      }
      if (hotCount > 0) {
        result.resource_spec.hot = {
          ...details.resource_spec.hot,
          ...specHotRef.value.getData(),
          ...regionAndDisasterParams,
          count: hotCount,
          label_names: details.resource_spec.hot.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.hot.labels.map((item: { id: number }) => String(item.id)),
        };
      }
      if (coldCount > 0) {
        result.resource_spec.cold = {
          ...details.resource_spec.cold,
          ...specColdRef.value.getData(),
          ...regionAndDisasterParams,
          count: coldCount,
          label_names: details.resource_spec.cold.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.cold.labels.map((item: { id: number }) => String(item.id)),
        };
      }
      return result;
    }

    delete details.resource_spec;
    return {
      ...details,
      nodes: {
        client: mapIpField(formData.details.nodes.client),
        cold: mapIpFieldWithInstance(formData.details.nodes.cold),
        hot: mapIpFieldWithInstance(formData.details.nodes.hot),
        master: mapIpField(formData.details.nodes.master),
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
      const specRefList = [specMasterRef.value, specClientRef.value, specHotRef.value, specColdRef.value];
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
    Promise.all([formRef.value.validate(), getSubmitTags()]).then(([, tags]) => {
      if (tipTheme.value === 'danger' && formData.details.ip_source === 'resource_pool') {
        return Promise.reject(t('请确保冷节点和热节点的总数至少为一台'));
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
      esTicketDetail?.refresh();
      return;
    }
    isClickSubmit.value = false;
    Object.assign(formData, genDefaultFormData());
    // 标签编辑器随重建回到默认空白行
    resetEditorTags();
    formRef.value.clearValidate();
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
  .bk-form-item.no-required-mark .bk-form-label::after {
    display: none !important;
  }

  .load-balance-tips {
    margin-top: 4px;
    font-size: 12px;
    line-height: 20px;
    color: #979ba5;
  }

  .apply-es-page {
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
      width: 700px;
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
