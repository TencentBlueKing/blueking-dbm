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
  <SmartAction :offset-target="getSmartActionOffsetTarget">
    <div class="apply-instance">
      <TicketModifyAlert />
      <DbForm
        ref="formRef"
        auto-label-width
        class="apply-form"
        :model="formData"
        :rules="rules">
        <DbCard :title="t('基本信息')">
          <BusinessItems
            v-model:app-abbr="formData.details.db_app_abbr"
            v-model:biz-id="formData.bk_biz_id"
            perrmision-action-id="mysql_apply"
            @change-biz="handleChangeBiz" />
        </DbCard>
        <RegionRequirements
          ref="regionRequirements"
          v-model="formData.details"
          :type="isSingleType ? 'single' : 'common'"
          @cloud-change="handleCloudChange" />
        <DbCard :title="t('部署配置')">
          <ModuleItem
            v-model="formData.details.db_module_id"
            v-model:module-alias-name="moduleAliasName"
            v-model:module-level-config="moduleLevelConfig"
            :biz-id="formData.bk_biz_id"
            :cluster-type="clusterType" />
          <BkFormItem
            v-if="!isSingleType"
            :label="t('Proxy起始端口')"
            property="details.start_proxy_port"
            required>
            <DbInput
              v-model="formData.details.start_proxy_port"
              class="inline-box"
              :disabled="modifyState.isAdjustApply"
              :max="65535"
              :min="1025"
              type="number" />
            <span class="apply-form-tips ml-10">{{ t('多集群部署时_系统将从起始端口开始自动分配') }}</span>
          </BkFormItem>
          <BkFormItem
            :label="t('MySQL起始端口')"
            property="details.start_mysql_port"
            required>
            <DbInput
              v-model="formData.details.start_mysql_port"
              class="inline-box"
              :disabled="modifyState.isAdjustApply"
              :max="65535"
              :min="1025"
              type="number" />
            <span
              v-if="isSingleType"
              class="apply-form-tips ml-10">
              {{ t('多实例部署时_系统将从起始端口开始自动分配') }}
            </span>
            <span
              v-else
              class="apply-form-tips ml-10">
              {{ t('多集群部署时_系统将从起始端口开始自动分配') }}
            </span>
          </BkFormItem>
          <BkFormItem
            :label="formItemLabels.clusterCount"
            property="details.cluster_count"
            required>
            <DbInput
              v-model="formData.details.cluster_count"
              class="inline-box"
              :disabled="modifyState.isAdjustApply"
              :min="1"
              :placeholder="t('请输入')"
              type="number"
              @blur="handleCalcIps"
              @change="handleChangeClusterCount" />
          </BkFormItem>
          <BkFormItem
            :label="formItemLabels.instNums"
            property="details.inst_num"
            required>
            <DbInput
              v-model="formData.details.inst_num"
              class="inline-box"
              :disabled="modifyState.isAdjustApply"
              :max="formData.details.cluster_count"
              :min="1"
              type="number"
              @blur="handleCalcIps" />
          </BkFormItem>
          <BkFormItem
            class="service"
            :label="t('域名设置')"
            required>
            <DomainTable
              v-model:domains="formData.details.domains"
              :formdata="formData"
              :module-alias-name="moduleAliasName"
              :ticket-type="ticketType" />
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
                v-if="!isSingleType"
                ref="proxyRef"
                label="Proxy"
                property="details.nodes.proxy"
                required>
                <IpSelector
                  :biz-id="formData.bk_biz_id"
                  :cloud-info="cloudInfo"
                  :data="formData.details.nodes.proxy"
                  :disable-dialog-submit-method="disableHostSubmitMethods.proxy"
                  :disable-host-method="proxyDisableHostMethod"
                  :os-types="[OSTypes.Linux]"
                  @change="handleProxyIpChange">
                  <template #desc>
                    {{ t('需n台', { n: hostNums }) }}
                  </template>
                  <template #submitTips="{ hostList }">
                    <I18nT
                      keypath="需n台_已选n台"
                      style="font-size: 14px; color: #63656e"
                      tag="span">
                      <span style="font-weight: bold; color: #2dcb56"> {{ hostNums }} </span>
                      <span style="font-weight: bold; color: #3a84ff"> {{ hostList.length }} </span>
                    </I18nT>
                  </template>
                </IpSelector>
              </DbFormItem>
              <DbFormItem
                ref="backendRef"
                :label="formItemLabels.backend"
                property="details.nodes.backend"
                required>
                <IpSelector
                  :biz-id="formData.bk_biz_id"
                  :cloud-info="cloudInfo"
                  :data="formData.details.nodes.backend"
                  :disable-dialog-submit-method="disableHostSubmitMethods.backend"
                  :disable-host-method="backendDisableHostMethod"
                  :os-types="[OSTypes.Linux]"
                  @change="handleBackendIpChange">
                  <template #desc>
                    {{ t('需n台', { n: hostNums }) }}
                  </template>
                  <template #submitTips="{ hostList }">
                    <I18nT
                      keypath="需n台_已选n台"
                      style="font-size: 14px; color: #63656e"
                      tag="span">
                      <span style="font-weight: bold; color: #2dcb56"> {{ hostNums }} </span>
                      <span style="font-weight: bold; color: #3a84ff"> {{ hostList.length }} </span>
                    </I18nT>
                  </template>
                </IpSelector>
              </DbFormItem>
            </div>
            <div
              v-else
              class="mb-24">
              <BkFormItem
                v-if="isSingleType"
                :label="t('后端存储')"
                required>
                <div class="resource-pool-item">
                  <BkFormItem
                    :label="t('规格')"
                    property="details.resource_spec.single.spec_id"
                    required>
                    <SpecSelector
                      ref="specSingleRef"
                      v-model="formData.details.resource_spec.single.spec_id"
                      :biz-id="formData.bk_biz_id"
                      :cloud-id="formData.details.bk_cloud_id"
                      cluster-type="mysql"
                      :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                      machine-type="backend"
                      :region="formData.details.bk_cloud_region"
                      :zone-list="formData.details.bk_cloud_zone_list" />
                  </BkFormItem>
                  <ResourcePreview
                    v-model:tag-list="formData.details.resource_spec.single.labels"
                    :biz-id="formData.bk_biz_id"
                    :params="{
                      bk_cloud_region: formData.details.bk_cloud_region,
                      bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                      for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                      resource_types: [DBTypes.MYSQL, 'PUBLIC'],
                      spec_id: Number(formData.details.resource_spec.single.spec_id),
                      labels: formData.details.resource_spec.single.labels.map((item) => item.id).join(','),
                    }"
                    property="details.resource_spec.single.labels" />
                </div>
              </BkFormItem>
              <template v-else>
                <BkFormItem
                  label="Proxy"
                  required>
                  <div class="resource-pool-item">
                    <BkFormItem
                      :label="t('规格')"
                      property="details.resource_spec.proxy.spec_id"
                      required>
                      <SpecSelector
                        ref="specProxyRef"
                        v-model="formData.details.resource_spec.proxy.spec_id"
                        :biz-id="formData.bk_biz_id"
                        :cloud-id="formData.details.bk_cloud_id"
                        cluster-type="mysql"
                        :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                        machine-type="proxy"
                        :region="formData.details.bk_cloud_region"
                        :zone-list="formData.details.bk_cloud_zone_list" />
                    </BkFormItem>
                    <ResourcePreview
                      v-model:tag-list="formData.details.resource_spec.proxy.labels"
                      :biz-id="formData.bk_biz_id"
                      :params="{
                        bk_cloud_region: formData.details.bk_cloud_region,
                        bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                        for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                        resource_types: [DBTypes.MYSQL, 'PUBLIC'],
                        spec_id: Number(formData.details.resource_spec.proxy.spec_id),
                        labels: formData.details.resource_spec.proxy.labels.map((item) => item.id).join(','),
                      }"
                      property="details.resource_spec.proxy.labels" />
                    <BkFormItem
                      v-if="isClbShow"
                      class="no-required-mark"
                      :label="t('负载均衡')"
                      :required="false">
                      <BkCheckbox
                        v-model="formData.details.apply_clb"
                        v-db-console="'mysql.clb'"
                        :disabled="modifyState.isAdjustApply">
                        CLB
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
                <BkFormItem
                  :label="t('后端存储')"
                  required>
                  <div class="resource-pool-item">
                    <BkFormItem
                      :label="t('规格')"
                      property="details.resource_spec.backend.spec_id"
                      required>
                      <SpecSelector
                        ref="specBackendRef"
                        v-model="formData.details.resource_spec.backend.spec_id"
                        :biz-id="formData.bk_biz_id"
                        :cloud-id="formData.details.bk_cloud_id"
                        cluster-type="mysql"
                        :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                        machine-type="backend"
                        :region="formData.details.bk_cloud_region"
                        :zone-list="formData.details.bk_cloud_zone_list" />
                    </BkFormItem>
                    <ResourcePreview
                      v-model:tag-list="formData.details.resource_spec.backend.labels"
                      :biz-id="formData.bk_biz_id"
                      :params="{
                        bk_cloud_region: formData.details.bk_cloud_region,
                        bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                        for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                        resource_types: [DBTypes.MYSQL, 'PUBLIC'],
                        spec_id: Number(formData.details.resource_spec.backend.spec_id),
                        labels: formData.details.resource_spec.backend.labels.map((item) => item.id).join(','),
                      }"
                      property="details.resource_spec.backend.labels" />
                  </div>
                </BkFormItem>
              </template>
            </div>
          </Transition>
        </DbCard>
        <DbCard :title="t('补充信息')">
          <EstimatedCost
            :params="{
              db_type: DBTypes.MYSQL,
              resource_spec: resourceSepc,
            }" />
          <NotifyRelatedPersons
            ref="notifyRelatedPersonsRef"
            v-model="formData.config.send_msg_config"
            :biz-id="formData.bk_biz_id"
            :db-type="DBTypes.MYSQL" />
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
    </div>
    <template #action>
      <div>
        <BkButton
          class="w-88"
          :loading="baseState.isSubmitting"
          theme="primary"
          @click="handleSubmit">
          {{ modifyState.submitText || t('提交') }}
        </BkButton>
        <BkButton
          class="ml-8 w-88"
          @click="handleShowPreview">
          {{ t('预览') }}
        </BkButton>
        <DbResetButton
          class="ml-8"
          :confirm-handler="handleResetFormdata"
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
  <!-- 预览功能 -->
  <DbDialog
    v-model:is-show="isShowPreview"
    header-align="left"
    :width="1180">
    <template #header>
      {{ t('实例预览') }}
      <span class="apply-dialog-quantity">{{ t('共n条', { n: formData.details.cluster_count }) }}</span>
    </template>
    <PreviewTable
      :data="previewData"
      :is-show-nodes="formData.details.ip_source === 'manual_input'"
      :is-single-type="isSingleType"
      :nodes="previewNodes" />
    <template #footer>
      <BkButton @click="() => (isShowPreview = false)">
        {{ t('关闭') }}
      </BkButton>
    </template>
  </DbDialog>
</template>

<script setup lang="tsx">
  import _ from 'lodash';
  import type { ComputedRef } from 'vue';
  import { type ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRoute } from 'vue-router';

  import TicketModel, { type Mysql } from '@services/model/ticket/ticket';
  import { getInfrasHostSpecs } from '@services/source/infras';
  import type { BizItem, HostInfo } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, clusterTypeInfos, ClusterTypes, DBTypes, MessageTypes, OSTypes, TicketTypes } from '@common/const';
  import { clusterNameSymbolRegx } from '@common/regex';

  import IpSelector from '@components/ip-selector/IpSelector.vue';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import ModuleItem from '@views/db-manage/common/apply-items/ModuleItem.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements/Index.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import { getDomainStrategy } from '@views/db-manage/utils/getDomainPreview.ts';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import { checkCommunityController, checkDbConsole } from '@utils';

  import DomainTable from './components/MySQLDomainTable.vue';
  import PreviewTable from './components/PreviewTable.vue';

  const route = useRoute();
  const { t } = useI18n();

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const ticketType = route.name as string;
  const isSingleType = ticketType === TicketTypes.MYSQL_SINGLE_APPLY;
  const clusterType = isSingleType ? ClusterTypes.TENDBSINGLE : ClusterTypes.TENDBHA;

  const getFormData = () => ({
    bk_biz_id: '' as '' | number,
    config: {
      send_msg_config: {
        is_send: true,
        msg_type: [MessageTypes.MAIL, MessageTypes.RTX],
        receiver__username: [] as string[],
      },
    },
    details: {
      apply_clb: false,
      bk_cloud_id: 0,
      bk_cloud_region: '',
      bk_cloud_zone_list: [] as string[],
      charset: '',
      cluster_count: 1,
      db_app_abbr: '',
      db_module_id: null as null | number,
      disaster_tolerance_level: ticketType === TicketTypes.MYSQL_SINGLE_APPLY ? Affinity.NONE : Affinity.CROS_SUBZONE, // 同 affinity
      domains: [{ key: '' }] as Array<{ key: string; tags?: Record<string, string>[] }>,
      inst_num: 1,
      ip_source: 'resource_pool',
      nodes: {
        backend: [] as HostInfo[],
        proxy: [] as HostInfo[],
      },
      resource_spec: {
        backend: {
          affinity: '',
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '' as string | number,
        },
        proxy: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '' as string | number,
        },
        single: {
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '' as string | number,
        },
      },
      spec: '',
      start_mysql_port: 20000,
      start_proxy_port: 10000,
    },
    remark: '',
    ticket_type: ticketType,
  });

  // 基础设置
  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();

  /**
   * 单节点部署单据回填
   */
  const fillSingleTicket = (ticketDetail: TicketModel<Mysql.SingleApply>) => {
    const { config, details } = ticketDetail;
    const { send_msg_config: sendMsgConfig } = config;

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
      bk_cloud_region: details.bk_cloud_region || 'default',
      cluster_count: details.domains.length,
      db_version: details.db_version,
      disaster_tolerance_level: details.disaster_tolerance_level,
      domains: details.domains,
      ip_source: details.ip_source,
      start_mysql_port: details.start_mysql_port,
    });

    if (details.ip_source === 'resource_pool') {
      const { backend } = details.resource_spec!;
      // 新协议读 bk_cloud_zone_list；存量单据（sub_zone_ids 园区数字 id）降级为随机
      const subzoneIds = backend.location_spec.bk_cloud_zone_list || [];
      const labels = (backend.labels || []).map((labelItem, labelIndex) => ({
        id: Number(labelItem),
        value: backend.label_names[labelIndex],
      }));
      const resourceSpec = {
        single: {
          count: backend.count,
          labels,
          spec_id: backend.spec_id,
        },
      };
      Object.assign(formData.details, {
        bk_cloud_zone_list: subzoneIds,
        // 后端保存了 inst_num；按集群数反推在除不尽时会得到小数，改单会因此多出一项变更
        inst_num: details.inst_num || details.domains.length / backend.count,
        resource_spec: resourceSpec,
      });
      nextTick(() => {
        regionRequirementsRef.value!.setInitZoneList(subzoneIds);
      });
    }

    nextTick(() => {
      Object.assign(formData.details, {
        db_module_id: details.db_module_id,
      });
    });
  };

  /**
   * 主从部署单据回填
   */
  const fillHaTicket = (ticketDetail: TicketModel<Mysql.HaApply>) => {
    const { config, details } = ticketDetail;
    const { send_msg_config: sendMsgConfig } = config;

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
      apply_clb: checkCommunityController('mysql.clb') && details.apply_clb,
      bk_cloud_id: details.bk_cloud_id,
      bk_cloud_region: details.bk_cloud_region || 'default',
      cluster_count: details.domains.length,
      db_version: details.db_version,
      disaster_tolerance_level: details.disaster_tolerance_level,
      domains: details.domains,
      ip_source: details.ip_source,
      start_mysql_port: details.start_mysql_port,
      start_proxy_port: details.start_proxy_port,
    });

    if (details.ip_source === 'resource_pool') {
      const backendGroup = details.resource_spec.backend_group!;
      const proxy = details.resource_spec.proxy!;
      // 新协议读 bk_cloud_zone_list；存量单据（sub_zone_ids 园区数字 id）降级为随机
      const subzoneIds = backendGroup.location_spec.bk_cloud_zone_list || [];
      const backendLabels = (backendGroup.labels || []).map((labelItem, labelIndex) => ({
        id: Number(labelItem),
        value: backendGroup.label_names[labelIndex],
      }));
      const proxyLabels = (proxy.labels || []).map((labelItem, labelIndex) => ({
        id: Number(labelItem),
        value: proxy.label_names[labelIndex],
      }));
      const resourceSpec = {
        backend: {
          count: backendGroup.count,
          labels: backendLabels,
          spec_id: backendGroup.spec_id,
        },
        proxy: {
          count: proxy.count,
          labels: proxyLabels,
          spec_id: proxy.spec_id,
        },
      };
      Object.assign(formData.details, {
        bk_cloud_zone_list: subzoneIds,
        // 后端保存了 inst_num；按集群数反推在除不尽时会得到小数，改单会因此多出一项变更
        inst_num: details.inst_num || details.domains.length / backendGroup.count,
        resource_spec: resourceSpec,
      });
      nextTick(() => {
        regionRequirementsRef.value!.setInitZoneList(subzoneIds);
      });
    }

    nextTick(() => {
      Object.assign(formData.details, {
        db_module_id: details.db_module_id,
      });
    });
  };

  // 单节点与主从部署共用本页，只注册当前页面单据类型的回填；两种都注册时，类型不符的那个会提示「单据类型与当前页面不符」
  const ticketDetailRequest = isSingleType
    ? useTicketDetail<Mysql.SingleApply>(TicketTypes.MYSQL_SINGLE_APPLY, { onSuccess: fillSingleTicket })
    : useTicketDetail<Mysql.HaApply>(TicketTypes.MYSQL_HA_APPLY, { onSuccess: fillHaTicket });

  const serviceApply = inject(serviceApplyKey);

  const isClbShow = checkDbConsole('mysql.clb');

  const regionRequirementsRef = useTemplateRef('regionRequirements');
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');

  const specProxyRef = ref();
  const specBackendRef = ref();
  const specSingleRef = ref();
  const backendRef = ref();
  const proxyRef = ref();
  const moduleRef = ref();
  const moduleAliasName = ref('');
  const moduleLevelConfig = ref({
    charset: '',
    dbVersion: '',
    systemVersionList: [] as string[],
  });

  const hostSpecs = shallowRef<ServiceReturnType<typeof getInfrasHostSpecs>>([]);
  const formData = reactive(getFormData());
  const cloudInfo = reactive({
    id: '' as number | string,
    name: '',
  });
  const rules = computed(() => ({
    'details.db_app_abbr': [
      {
        message: t('以小写英文字母开头_且只能包含英文字母_数字_连字符'),
        trigger: 'blur',
        validator: (val: string) => clusterNameSymbolRegx.test(val),
      },
    ],
    'details.nodes.backend': [
      {
        message: t('请添加服务器'),
        trigger: 'change',
        validator: () => {
          const counts = formData.details.nodes.backend.length;
          return counts !== 0;
        },
      },
    ],
    'details.nodes.proxy': [
      {
        message: t('请添加服务器'),
        trigger: 'change',
        validator: () => {
          const counts = formData.details.nodes.proxy.length;
          return counts !== 0;
        },
      },
    ],
  }));
  const formItemLabels = computed(() => {
    const labels = {
      backend: 'Master / Slave',
      clusterCount: t('集群数量'),
      instNums: t('每组主机部署集群数量'),
    };
    if (isSingleType) {
      labels.clusterCount = t('实例数量');
      labels.backend = t('服务器');
      labels.instNums = t('每台主机部署实例数量');
    }
    return labels;
  });
  const hostSpecInfo = computed(() => hostSpecs.value.find((info) => info.spec === formData.details.spec));
  const tableData = computed(() => {
    if (moduleAliasName.value && formData.details.db_app_abbr) {
      return formData.details.domains;
    }
    return [];
  });
  const hostNums = computed(() => {
    const { cluster_count: clusterCount, inst_num: instCount } = formData.details;

    if (clusterCount <= 0 || instCount <= 0) {
      return 0;
    }
    const nums = Math.ceil(clusterCount / instCount);
    return isSingleType ? nums : nums * 2;
  });

  const resourceSepc = computed(() => {
    if (isSingleType) {
      return {
        backend: {
          count: hostNums.value,
          spec_id: formData.details.resource_spec.single.spec_id,
        },
      } as ComponentProps<typeof EstimatedCost>['params']['resource_spec'];
    }
    return {
      backend_group: {
        count: Math.floor(hostNums.value / 2),
        spec_id: formData.details.resource_spec.backend.spec_id,
      },
      proxy: {
        count: hostNums.value,
        spec_id: formData.details.resource_spec.proxy.spec_id,
      },
    } as ComponentProps<typeof EstimatedCost>['params']['resource_spec'];
  });

  /**
   * 设置 domain 数量
   */
  watch(
    () => formData.details.cluster_count,
    (count: number) => {
      if (count > 0 && count <= 200) {
        const len = formData.details.domains.length;
        if (count > len) {
          const appends = Array.from({ length: count - len }, () => ({ key: '' }));
          formData.details.domains.push(...appends);
          return;
        }
        if (count < len) {
          formData.details.domains.splice(count);
          return;
        }
      }
    },
  );

  /**
   * 获取服务器规格列表
   */
  watch(
    () => formData.details.bk_cloud_region,
    (value: string) => {
      if (value) {
        formData.details.spec = '';
        fetchInfrasHostSpecs();
      }
    },
  );

  const fetchInfrasHostSpecs = () => {
    getInfrasHostSpecs().then((res) => {
      hostSpecs.value = res || [];
    });
  };

  const handleChangeClusterCount = (value: number) => {
    if (value && formData.details.inst_num > value) {
      formData.details.inst_num = value;
    }
  };

  /**
   * 变更业务选择
   */
  const handleChangeBiz = (info: BizItem) => {
    const bizChanged = applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
    if (!bizChanged) {
      return;
    }
    formData.details.db_module_id = null;
    formData.details.nodes.backend = [];
    formData.details.nodes.proxy = [];
    moduleRef.value?.clearValidate();
  };

  /**
   * 变更所属管控区域
   */
  const handleCloudChange = (info: { id: number | string; name: string }) => {
    cloudInfo.id = info.id;
    cloudInfo.name = info.name;

    formData.details.nodes.backend = [];
    formData.details.nodes.proxy = [];
  };

  const handleCalcIps = () => {
    nextTick(() => {
      const { backend, proxy } = formData.details.nodes;
      if (hostNums.value < backend.length) {
        formData.details.nodes.backend.splice(hostNums.value);
      }
      if (hostNums.value < proxy.length) {
        formData.details.nodes.proxy.splice(hostNums.value);
      }
    });
  };

  const disableHostSubmitMethods = {
    backend: (hostList: Array<any>) =>
      hostList.length !== hostNums.value
        ? t('xx共需n台', {
            n: hostNums.value,
            title: 'Master / Slave',
          })
        : false,
    proxy: (hostList: Array<any>) =>
      hostList.length !== hostNums.value
        ? t('xx共需n台', {
            n: hostNums.value,
            title: 'Proxy',
          })
        : false,
  };
  const makeMapByHostId = (hostList: HostInfo[]) =>
    hostList.reduce(
      (result, item) => ({
        ...result,
        [item.host_id]: true,
      }),
      {} as Record<number, boolean>,
    );

  // proxy、backend 节点互斥
  const proxyDisableHostMethod = (data: any, list: any[]) => {
    const masterHostMap = makeMapByHostId(formData.details.nodes.backend);
    if (masterHostMap[data.host_id]) {
      return t('主机已被Master_Slave使用');
    }

    if (list.length >= hostNums.value && !list.find((item) => item.host_id === data.host_id)) {
      return t('需n台_已选n台', [hostNums.value, list.length]);
    }

    return false;
  };

  const backendDisableHostMethod = (data: any, list: any[]) => {
    const masterHostMap = makeMapByHostId(formData.details.nodes.proxy);
    if (masterHostMap[data.host_id]) {
      return t('主机已被Proxy使用');
    }

    if (list.length >= hostNums.value && !list.find((item) => item.host_id === data.host_id)) {
      return t('需n台_已选n台', [hostNums.value, list.length]);
    }

    return false;
  };

  /**
   * 更新 Proxy IP
   */
  const handleProxyIpChange = (data: HostInfo[]) => {
    formData.details.nodes.proxy = [...data];
    if (formData.details.nodes.proxy.length > 0) {
      proxyRef.value.clearValidate();
    }
  };

  /**
   * 更新 Backend
   */
  const handleBackendIpChange = (data: HostInfo[]) => {
    formData.details.nodes.backend = [...data];
    if (formData.details.nodes.backend.length > 0) {
      backendRef.value.clearValidate();
    }
  };

  /** 获取版本、字符集信息 */
  // watch(
  //   () => fetchState.levelConfigList,
  //   (value) => {
  //     value.forEach((item) => {
  //       Object.keys(leveConfig).forEach((key) => {
  //         if (key === item.conf_name) {
  //           if (item.conf_value !== undefined) {
  //             leveConfig[key as keyof typeof leveConfig] = item.conf_value;
  //           }
  //         }
  //       });
  //     });
  //   },
  // );

  /**
   * 预览功能
   */
  const previewNodes = computed(() => ({
    backend: formatNodes(formData.details.nodes.backend),
    proxy: formatNodes(formData.details.nodes.proxy),
  }));
  const previewData = computed(() => {
    const { charset, dbVersion } = moduleLevelConfig.value;
    return tableData.value.map(({ key }: { key: string }) => {
      const strategy = getDomainStrategy(clusterType);
      const domainInfo = strategy({
        clusterName: key,
        clusterType,
        dbAppAbbr: formData.details.db_app_abbr,
        moduleName: moduleAliasName.value,
      });
      return {
        charset,
        deployStructure: clusterTypeInfos[clusterType].name,
        disasterDefence: t('同城跨可用区'),
        domain: `${domainInfo.masterDomain.prefix}${key || '{' + t('集群标识') + '}'}${domainInfo.masterDomain.suffix}`,
        slaveDomain: `${domainInfo.slaveDomain?.prefix}${key || '{' + t('集群标识') + '}'}${domainInfo.slaveDomain?.suffix}`,
        spec: hostSpecInfo.value ? `${hostSpecInfo.value.cpu}/${hostSpecInfo.value.mem}` : '',
        version: dbVersion,
      };
    });
  });
  const isShowPreview = ref(false);
  const handleShowPreview = () => {
    isShowPreview.value = true;
  };

  /**
   * 格式化 IP 提交格式
   */
  const formatNodes = (hosts: HostInfo[]) => {
    return hosts.map((host) => ({
      bk_biz_id: host.biz.id,
      bk_cloud_id: host.cloud_id,
      bk_host_id: host.host_id,
      ip: host.ip,
    }));
  };

  /**
   * 组装提交的 details；「重置」置灰的计算属性也会调用，须保持无副作用
   */
  const getDetails = () => {
    const details: Record<string, any> = _.cloneDeep(formData.details);
    details.apply_clb = checkCommunityController('mysql.clb') && details.apply_clb;
    // 模块名只用于变更对比展示，后端按 db_module_id 重新取，提交时忽略该字段
    details.db_module_name = moduleAliasName.value;
    const regionAndDisasterParams = regionRequirementsRef.value!.getValue();

    // 单机架构无 Proxy，不上送负载均衡字段
    if (isSingleType) {
      delete details.apply_clb;
    }

    if (formData.details.ip_source === 'resource_pool') {
      delete details.nodes;
      if (isSingleType) {
        return {
          ...details,
          resource_spec: {
            backend: {
              ...details.resource_spec.single,
              ...specSingleRef.value.getData(),
              ...regionAndDisasterParams,
              count: hostNums.value,
              label_names: details.resource_spec.single.labels.map((item: { value: string }) => item.value),
              labels: details.resource_spec.single.labels.map((item: { id: number }) => String(item.id)),
            },
          },
        };
      }

      return {
        ...details,
        // disaster_tolerance_level: affinity,
        resource_spec: {
          backend_group: {
            ...details.resource_spec.backend,
            ...specBackendRef.value.getData(),
            ...regionAndDisasterParams,
            count: Math.floor(hostNums.value / 2),
            label_names: details.resource_spec.backend.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.backend.labels.map((item: { id: number }) => String(item.id)),
          },
          proxy: {
            ...details.resource_spec.proxy,
            ...specProxyRef.value.getData(),
            ...regionAndDisasterParams,
            count: hostNums.value,
            label_names: details.resource_spec.proxy.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec.proxy.labels.map((item: { id: number }) => String(item.id)),
          },
        },
      };
    }

    delete details.resource_spec;
    return {
      ...details,
      // disaster_tolerance_level: affinity,
      nodes: {
        backend: formatNodes(formData.details.nodes.backend),
        proxy: formatNodes(formData.details.nodes.proxy),
      },
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value || !regionRequirementsRef.value) {
      return false;
    }
    if (formData.details.ip_source === 'resource_pool') {
      const specRefList = isSingleType ? [specSingleRef.value] : [specBackendRef.value, specProxyRef.value];
      if (!specRefList.every(Boolean)) {
        return false;
      }
    }
    return modifyState.getDiffList(getDetails()).length < 1;
  });

  /**
   * 提交申请
   */
  const formRef = ref();
  const handleSubmit = async () => {
    const validate = await formRef.value
      ?.validate()
      .then(() => true)
      .catch(() => false);
    if (validate) {
      baseState.isSubmitting = true;

      const params = {
        ...formData,
        config: {
          send_msg_config: notifyRelatedPersonsRef.value!.getValue(),
        },
        details: getDetails(),
      };

      // 如果英文名为空新增业务英文名称接口，创建单据
      if (bizState.hasEnglishName) {
        handleCreateTicket(params);
      } else {
        handleCreateAppAbbr(params);
      }
    }
  };

  const handleResetFormdata = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      ticketDetailRequest?.refresh();
      return;
    }
    _.merge(formData, getFormData());
    nextTick(() => {
      window.changeConfirm = false;
    });
  };
</script>

<style lang="less" scoped>
  .no-required-mark :deep(.bk-form-label::after) {
    display: none !important;
  }

  .load-balance-tips {
    margin-top: 4px;
    font-size: 12px;
    line-height: 20px;
    color: #979ba5;
  }

  :deep(.item-input) {
    width: 435px;
  }

  .service-table {
    max-width: 932px !important;
  }

  .apply-form {
    .apply-form-tips {
      font-size: @font-size-mini;
      color: @gray-color;

      :deep(.bk-button-text) {
        margin-left: 4px;
        font-size: @font-size-mini;
      }
    }

    .db-card {
      margin-bottom: 16px;

      &:last-child {
        margin-bottom: 0;
      }

      .bk-form-item:last-child {
        margin-bottom: 0;
      }
    }

    .inline-box {
      display: inline-flex;
      width: 220px;
    }

    :deep(.bk-radio-group) {
      width: 435px;

      .bk-radio-button {
        flex: auto;
      }

      .bk-radio-button-label {
        width: 100%;
      }
    }

    .apply-form-database {
      width: 398px;
      padding: 8px 12px;
      margin-top: 16px;
      font-size: @font-size-mini;
      line-height: 20px;
      background-color: @bg-gray;
      border-radius: 2px;

      .no-items {
        text-align: center;

        .bind-module {
          color: @primary-color;
          cursor: pointer;
        }
      }

      &-label {
        display: inline-block;
        min-width: 100px;
        padding-right: 8px;
        text-align: right;
      }

      &-value {
        color: @title-color;
      }
    }
  }

  .deploy-group {
    .bk-popover {
      display: inline-block;
    }

    :deep(.bk-radio-text) {
      border-bottom: 1px dashed #979ba5;
    }
  }

  .create-module {
    display: block;
    width: 100%;
    padding: 0 8px;
    text-align: left;

    .db-icon-plus-circle {
      margin-right: 4px;
    }

    &:hover:not(.is-disabled) {
      color: @primary-color;
    }
  }

  .refresh-module {
    margin-left: 8px;
    font-size: @font-size-normal;
    color: @primary-color;
    vertical-align: middle;
    cursor: pointer;
  }

  .apply-dialog {
    .apply-form-quantity {
      margin-left: 15px;
      font-size: @font-size-normal;
      color: @default-color;
    }
  }

  .resource-pool-item {
    width: 700px;
    padding: 24px 0;
    background-color: #f5f7fa;
    border-radius: 2px;

    :deep(.bk-form-item) {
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
</style>
