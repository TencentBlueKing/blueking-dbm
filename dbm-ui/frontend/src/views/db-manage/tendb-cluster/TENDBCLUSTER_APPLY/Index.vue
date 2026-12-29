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
    <div class="spider-apply-instance-page">
      <TicketModifyAlert />
      <DbForm
        ref="formRef"
        auto-label-width
        :model="formData"
        :rules="rules">
        <DbCard :title="t('基本信息')">
          <BusinessItems
            v-model:app-abbr="formData.details.db_app_abbr"
            v-model:biz-id="formData.bk_biz_id"
            perrmision-action-id="tendbcluster_apply"
            @change-biz="handleChangeBiz" />
          <ClusterName
            v-model="formData.details.cluster_name"
            :biz-id="formData.bk_biz_id"
            :cluster-type="ClusterTypes.TENDBCLUSTER"
            :db-app-abbr="formData.details.db_app_abbr" />
          <ClusterAlias
            v-model="formData.details.cluster_alias"
            :biz-id="formData.bk_biz_id"
            :cluster-type="ClusterTypes.TENDBCLUSTER" />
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
          v-model="formData.details" />
        <DbCard :title="t('部署配置')">
          <ModuleItem
            v-model="formData.details.db_module_id"
            v-model:module-alias-name="moduleAliasName"
            :biz-id="formData.bk_biz_id"
            :cluster-type="ClusterTypes.TENDBCLUSTER" />
          <BkFormItem
            :label="t('访问端口')"
            property="details.spider_port"
            required>
            <DbInput
              v-model="formData.details.spider_port"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="65535"
              :min="3306"
              style="width: 185px"
              type="number" />
            <span class="input-desc">
              {{ t('范围n_min_max', { n: 3306, min: 25000, max: 65535 }) }}
            </span>
          </BkFormItem>
          <BkFormItem
            label="Spider Master"
            required>
            <div class="resource-pool-item">
              <BkFormItem
                :label="t('规格')"
                property="details.resource_spec.spider.spec_id"
                required>
                <SpecSelector
                  ref="specProxyRef"
                  v-model="formData.details.resource_spec.spider.spec_id"
                  :biz-id="formData.bk_biz_id"
                  :cloud-id="formData.details.bk_cloud_id"
                  cluster-type="tendbcluster"
                  :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                  machine-type="proxy"
                  :region="formData.details.bk_cloud_region"
                  :zone-list="formData.details.bk_cloud_zone_list" />
              </BkFormItem>
              <ResourcePreview
                v-model:tag-list="formData.details.resource_spec.spider.labels"
                :biz-id="formData.bk_biz_id"
                :params="{
                  bk_cloud_region: formData.details.bk_cloud_region,
                  bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                  for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                  resource_types: [DBTypes.TENDBCLUSTER, 'PUBLIC'],
                  spec_id: Number(formData.details.resource_spec.spider.spec_id),
                  labels: formData.details.resource_spec.spider.labels.map((item) => item.id).join(','),
                }"
                property="details.resource_spec.spider.labels" />
              <BkFormItem
                :label="t('数量')"
                property="details.resource_spec.spider.count"
                required>
                <div>
                  <DbInput
                    v-model="formData.details.resource_spec.spider.count"
                    :disabled="modifyState.isAdjustApply"
                    :min="2"
                    type="number" />
                  <span class="input-desc">{{ t('至少n台', { n: 2 }) }}</span>
                </div>
              </BkFormItem>
              <BkFormItem
                v-if="isClbShow"
                class="no-required-mark"
                :label="t('负载均衡')"
                :required="false">
                <BkCheckbox
                  v-model="formData.details.apply_clb"
                  v-db-console="'common.clb'"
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
            <BackendQPSSpec
              ref="specBackendRef"
              v-model="formData.details.resource_spec.backend_group"
              :biz-id="formData.bk_biz_id"
              :cloud-id="formData.details.bk_cloud_id"
              db-type="tendbcluster"
              :disaster-tolerance-level="formData.details.disaster_tolerance_level"
              machine-type="backend"
              :region="formData.details.bk_cloud_region"
              :zone-list="formData.details.bk_cloud_zone_list" />
          </BkFormItem>
        </DbCard>
        <DbCard :title="t('补充信息')">
          <EstimatedCost
            :params="{
              db_type: DBTypes.TENDBCLUSTER,
              resource_spec: resourceSepc,
            }" />
          <NotifyRelatedPersons
            ref="notifyRelatedPersonsRef"
            v-model="formData.config.send_msg_config"
            :biz-id="formData.bk_biz_id"
            :db-type="DBTypes.TENDBCLUSTER" />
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
      <BkButton
        class="w-88"
        :loading="baseState.isSubmitting"
        theme="primary"
        @click="handleSubmit">
        {{ modifyState.submitText || t('提交') }}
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
    </template>
  </SmartAction>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import { type ComputedRef, inject } from 'vue';
  import { type ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRoute, useRouter } from 'vue-router';

  import type { TendbCluster } from '@services/model/ticket/ticket';
  import type { BizItem } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MessageTypes, TicketTypes } from '@common/const';
  import { clusterNameSymbolRegx } from '@common/regex';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import ClusterAlias from '@views/db-manage/common/apply-items/ClusterAlias.vue';
  import ClusterName from '@views/db-manage/common/apply-items/ClusterName.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import ModuleItem from '@views/db-manage/common/apply-items/ModuleItem.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements/Index.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import TagOperation from '@views/db-manage/common/cluster-batch-add-tag/components/tag-operation/Index.vue';
  import { useDeployClusterTags } from '@views/db-manage/common/deploy-cluster-tag/hooks/useDeployClusterTags';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import { checkDbConsole } from '@utils';

  import BackendQPSSpec from './components/BackendQPSSpec.vue';

  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const isClbShow = checkDbConsole('common.clb');

  const initData = () => ({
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
      bk_cloud_id: 0,
      bk_cloud_region: '',
      bk_cloud_zone_list: [] as string[],
      cluster_alias: '',
      cluster_name: '',
      cluster_shard_num: 0,
      db_app_abbr: '',
      db_module_id: null as null | number,
      disaster_tolerance_level: Affinity.CROS_SUBZONE,
      remote_shard_num: 0,
      resource_spec: {
        backend_group: {
          affinity: '',
          capacity: '',
          count: 0,
          future_capacity: '',
          labels: [] as {
            id: number;
            value: string;
          }[],
          location_spec: {
            bk_cloud_region: '',
            bk_cloud_zone_list: [] as string[],
          },
          spec_id: '' as number | '',
        },
        spider: {
          count: 2,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '' as number | '',
        },
      },
      spider_port: 25000,
    },
    remark: '',
    ticket_type: TicketTypes.TENDBCLUSTER_APPLY,
  });

  // 基础设置
  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();
  const serviceApply = inject(serviceApplyKey);

  const applyTicketDetail = useTicketDetail<TendbCluster.Apply>(TicketTypes.TENDBCLUSTER_APPLY, {
    onSuccess(ticketDetail) {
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
        apply_clb: details.apply_clb,
        bk_cloud_id: details.bk_cloud_id,
        bk_cloud_region: details.bk_cloud_region || 'default',
        cluster_alias: details.cluster_alias,
        cluster_name: details.cluster_name,
        cluster_shard_num: details.cluster_shard_num,
        disaster_tolerance_level: details.disaster_tolerance_level,
        ip_source: details.ip_source,
        remote_shard_num: details.remote_shard_num,
        spider_port: details.spider_port,
      });
      // 集群标签按单键对象数组存储，转 key/value 行回显
      initEditorTags(details.tags);

      if (details.ip_source === 'resource_pool') {
        const { backend_group: backendGroup, spider } = details.resource_spec!;
        const backendGroupLabels = (backendGroup.labels || []).map((labelItem, labelIndex) => ({
          id: Number(labelItem),
          value: backendGroup.label_names[labelIndex],
        }));
        const spiderLabels = (spider.labels || []).map((labelItem, labelIndex) => ({
          id: Number(labelItem),
          value: spider.label_names[labelIndex],
        }));
        const resourceSpec = {
          backend_group: {
            ...formData.details.resource_spec.backend_group,
            capacity: backendGroup.capacity,
            count: backendGroup.count,
            future_capacity: backendGroup.future_capacity,
            labels: backendGroupLabels,
            spec_id: backendGroup.spec_id,
          },
          spider: {
            count: spider.count,
            labels: spiderLabels,
            spec_id: spider.spec_id,
          },
        };
        const subzoneIds = details.resource_spec!.backend_group.location_spec.bk_cloud_zone_list || [];
        Object.assign(formData.details, {
          bk_cloud_zone_list: subzoneIds,
          resource_spec: resourceSpec,
        });
        specBackendRef.value?.setInitCustom(details.remote_shard_num);
        nextTick(() => {
          regionRequirementsRef.value!.setInitZoneList(subzoneIds);
        });
      }

      nextTick(() => {
        Object.assign(formData.details, {
          db_module_id: details.db_module_id,
        });
      });
    },
  });

  const regionRequirementsRef = useTemplateRef('regionRequirements');
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');

  const formRef = ref();
  const specProxyRef = ref();
  const specBackendRef = ref<InstanceType<typeof BackendQPSSpec>>();
  // 模块名，提交时带上供变更对比展示
  const moduleAliasName = ref('');

  const formData = reactive(initData());

  const { getSubmitTags, initEditorTags, resetEditorTags, tagEditorData, tagEditorKey, tagOperationRef } =
    useDeployClusterTags();

  const rules = {
    'details.cluster_name': [
      {
        message: t('以小写英文字母开头_且只能包含英文字母_数字_连字符'),
        trigger: 'blur',
        validator: (value: string) => clusterNameSymbolRegx.test(value),
      },
    ],
    'details.resource_spec.backend_group.count': [
      {
        message: t('数量不能为空'),
        validator: (value: number) => value > 0,
      },
    ],
    'details.spider_port': [
      {
        message: t('范围n_min_max', { max: 65535, min: 25000, n: 3306 }),
        trigger: 'change',
        validator: (value: number) => value === 3306 || (value >= 25000 && value <= 65535),
      },
    ],
  };

  const resourceSepc = computed(() => {
    const specInfo = specBackendRef.value?.getData();
    return {
      backend_group: {
        count: specInfo?.machine_pair || 0,
        spec_id: formData.details.resource_spec.backend_group.spec_id,
      },
      spider: {
        count: formData.details.resource_spec.spider.count,
        spec_id: formData.details.resource_spec.spider.spec_id,
      },
    } as ComponentProps<typeof EstimatedCost>['params']['resource_spec'];
  });

  /**
   * 变更业务
   */
  const handleChangeBiz = (info: BizItem) => {
    const bizChanged = applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
    if (!bizChanged) {
      return;
    }
    formData.details.db_module_id = null;
  };

  /** 重置表单 */
  const handleResetFormdata = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      applyTicketDetail?.refresh();
      return;
    }
    Object.assign(formData, initData());
    // 标签编辑器随重建回到默认空白行
    resetEditorTags();
    nextTick(() => {
      window.changeConfirm = false;
    });
  };

  /**
   * 组装提交的 details；「重置」置灰的计算属性也会调用，须保持无副作用
   */
  const getDetails = () => {
    const details: Record<string, any> = _.cloneDeep(formData.details);
    // 集群容量需求不需要提交
    // delete details.resource_spec.backend_group.capacity;
    // delete details.resource_spec.backend_group.future_capacity;

    const regionAndDisasterParams = regionRequirementsRef.value!.getValue();
    const specBackendInfo = specBackendRef.value!.getData();

    return {
      ...details,
      cluster_shard_num: Number(specBackendInfo.cluster_shard_num),
      // 模块名只用于变更对比展示，后端按 db_module_id 重新取，提交时忽略该字段
      db_module_name: moduleAliasName.value,
      // disaster_tolerance_level: details.resource_spec.backend_group.affinity,
      remote_shard_num: Number(specBackendInfo.cluster_shard_num) / specBackendInfo.machine_pair!,
      resource_spec: {
        backend_group: {
          ...details.resource_spec.backend_group,
          ...regionAndDisasterParams,
          count: specBackendInfo.machine_pair,
          label_names: details.resource_spec.backend_group.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.backend_group.labels.map((item: { id: number }) => String(item.id)),
          spec_info: specBackendInfo,
        },
        spider: {
          ...details.resource_spec.spider,
          ...specProxyRef.value.getData(),
          ...regionAndDisasterParams,
          count: Number(details.resource_spec.spider.count),
          label_names: details.resource_spec.spider.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.spider.labels.map((item: { id: number }) => String(item.id)),
        },
      },
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value) {
      return false;
    }
    if (!regionRequirementsRef.value || !specBackendRef.value || !specProxyRef.value) {
      return false;
    }
    return modifyState.getDiffList(getDetails()).length < 1;
  });

  const handleSubmit = async () => {
    // 表单校验与标签校验并行，错误同时展示；标签半填返回 null 阻断提交
    const [, tags] = await Promise.all([formRef.value?.validate(), getSubmitTags()]);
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

    // 若业务没有英文名称则先创建业务英文名称再创建单据，反正直接创建单据
    if (bizState.hasEnglishName) {
      handleCreateTicket(params);
    } else {
      handleCreateAppAbbr(params);
    }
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

  .spider-apply-instance-page {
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

    .db-card {
      & ~ .db-card {
        margin-top: 20px;
      }
    }
  }
</style>
