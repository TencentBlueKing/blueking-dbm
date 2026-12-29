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
        class="apply-form mb-16"
        :model="formData"
        :rules="rules">
        <DbCard :title="t('基本信息')">
          <BusinessItems
            v-model:app-abbr="formData.details.db_app_abbr"
            v-model:biz-id="formData.bk_biz_id"
            perrmision-action-id="mongodb_apply"
            @change-biz="handleChangeBiz" />
        </DbCard>
        <RegionRequirements
          ref="regionRequirements"
          v-model="formData.details"
          @cloud-change="handleCloudChange" />
        <DbCard :title="t('部署配置')">
          <BkFormItem
            :label="t('MongoDB版本')"
            property="details.db_version"
            required>
            <DbSelect
              v-model="formData.details.db_version"
              class="item-input"
              :disabled="modifyState.isAdjustApply"
              filterable
              :loading="getVersionsLoading">
              <DbOption
                v-for="versionItem in versionList || []"
                :key="versionItem"
                :label="versionItem"
                :value="versionItem" />
            </DbSelect>
          </BkFormItem>
          <BkFormItem
            :label="t('访问端口')"
            property="details.start_port"
            required>
            <DbInput
              v-model="formData.details.start_port"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="28999"
              :min="27000"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
            <span class="input-desc">{{ t('默认从n开始分配', [formData.details.start_port]) }}</span>
          </BkFormItem>
          <BkFormItem
            :label="t('部署副本集数量')"
            property="details.replica_count"
            required>
            <DbInput
              v-model="formData.details.replica_count"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="200"
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            :label="t('每组主机部署副本集数量')"
            property="details.node_replica_count"
            required>
            <DbInput
              v-model="formData.details.node_replica_count"
              clearable
              :disabled="modifyState.isAdjustApply"
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            :label="t('Shard 节点数')"
            property="details.node_count"
            required>
            <DbInput
              v-model="formData.details.node_count"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="11"
              :min="1"
              show-clear-only-hover
              :step="2"
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            class="service"
            :label="t('域名设置')"
            required>
            <DomainTable
              v-model:domains="formData.details.replica_sets"
              :app-abbr="formData.details.db_app_abbr"
              :biz-id="formData.bk_biz_id" />
          </BkFormItem>
          <BkFormItem
            :label="t('后端存储规格')"
            property="details.resource_spec.mongo_machine_set.spec_id"
            required>
            <SpecSelector
              ref="specRef"
              v-model="formData.details.resource_spec.mongo_machine_set.spec_id"
              :biz-id="formData.bk_biz_id"
              :cloud-id="formData.details.bk_cloud_id"
              :cluster-type="DBTypes.MONGODB"
              :disaster-tolerance-level="formData.details.disaster_tolerance_level"
              :machine-type="MachineTypes.MONGODB"
              :region="formData.details.bk_cloud_region"
              style="width: 435px"
              :zone-list="formData.details.bk_cloud_zone_list" />
            <span class="input-desc ml-32">
              {{ t('共需n台', [hostNumber]) }} ,
              <BkPopover
                allow-html
                content="#calculate_rule_content"
                theme="light">
                <BkButton
                  text
                  theme="primary">
                  {{ t('计算规则') }}
                </BkButton>
              </BkPopover>
            </span>
            <div style="display: none">
              <div id="calculate_rule_content">
                <span style="font-weight: bolder">{{ t('所需主机数量') }}</span>
                = ( {{ t('部署副本集数量') }} / {{ t('每组主机部署副本集数量') }} ) * {{ t('Shard 节点数') }}
              </div>
            </div>
          </BkFormItem>
          <ResourcePreview
            v-model:tag-list="formData.details.resource_spec.mongo_machine_set.labels"
            :biz-id="formData.bk_biz_id"
            :params="{
              bk_cloud_region: formData.details.bk_cloud_region,
              bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
              for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
              resource_types: [DBTypes.MONGODB, 'PUBLIC'],
              spec_id: Number(formData.details.resource_spec.mongo_machine_set.spec_id),
              labels: formData.details.resource_spec.mongo_machine_set.labels.map((item) => item.id).join(','),
            }"
            property="details.resource_spec.mongo_machine_set.labels" />
          <BkFormItem
            :label="t('每台主机 oplog 容量占比')"
            property="details.oplog_percent"
            required>
            <DbInput
              v-model="formData.details.oplog_percent"
              clearable
              :disabled="modifyState.isAdjustApply"
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              suffix="%"
              type="number">
            </DbInput>
            <span class="input-desc">{{ t('预计容量nG', [estimatedCapacity]) }}</span>
          </BkFormItem>
        </DbCard>
        <DbCard :title="t('补充信息')">
          <EstimatedCost
            :params="{
              db_type: DBTypes.MONGODB,
              resource_spec: resourceSepc,
            }" />
          <NotifyRelatedPersons
            ref="notifyRelatedPersonsRef"
            v-model="formData.config.send_msg_config"
            :biz-id="formData.bk_biz_id"
            :db-type="DBTypes.MONGODB" />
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
  import { type ComputedRef, inject } from 'vue';
  import { type ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import type { Mongodb } from '@services/model/ticket/ticket';
  import { getVersions } from '@services/source/version';
  import type { BizItem } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MachineTypes, MessageTypes, TicketTypes } from '@common/const';

  import DbForm from '@components/db-form/index.vue';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements-mongodb/Index.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import DomainTable from './components/DomainTable.vue';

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
      bk_cloud_id: 0,
      bk_cloud_region: '',
      bk_cloud_zone_list: [] as string[],
      cluster_type: ClusterTypes.MONGO_REPLICA_SET,
      db_app_abbr: '',
      db_version: '',
      disaster_tolerance_level: Affinity.CROSS_SUBZONE_WEAK,
      ip_source: 'resource_pool',
      node_count: 3,
      node_replica_count: 1,
      oplog_percent: 10,
      replica_count: 1,
      replica_sets: [] as Array<{
        domain: string;
        name: string;
        set_id: string;
        tags?: Record<string, string>[];
      }>,
      resource_spec: {
        mongo_machine_set: {
          count: 2,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
      },
      start_port: 27001,
    },
    remark: '',
    ticket_type: TicketTypes.MONGODB_REPLICASET_APPLY,
  });

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();
  const serviceApply = inject(serviceApplyKey);

  const replicasetTicketDetail = useTicketDetail<Mongodb.ReplicasetApply>(TicketTypes.MONGODB_REPLICASET_APPLY, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const { send_msg_config: sendMsgConfig } = ticketDetail.config;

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
        cluster_type: details.cluster_type,
        db_version: details.db_version,
        disaster_tolerance_level: details.disaster_tolerance_level,
        ip_source: details.ip_source,
        node_count: details.node_count,
        node_replica_count: details.node_replica_count,
        oplog_percent: details.oplog_percent,
        replica_count: details.replica_count,
        replica_sets: details.replica_sets,
        start_port: details.start_port,
      });

      if (details.ip_source === 'resource_pool') {
        const { mongo_machine_set: mongoMachineSet } = details.resource_spec;
        const labels = (mongoMachineSet.labels || []).map((labelItem, labelIndex) => ({
          id: Number(labelItem),
          // MCP / API 建的单据可能没有 label_names、location_spec，标签名由标签选择器按 id 补齐
          value: mongoMachineSet.label_names?.[labelIndex],
        }));
        const resourceSpec = {
          mongo_machine_set: {
            count: mongoMachineSet.count,
            labels,
            spec_id: mongoMachineSet.spec_id,
          },
        };
        const subzoneIds = mongoMachineSet.location_spec?.bk_cloud_zone_list || [];
        Object.assign(formData.details, {
          bk_cloud_zone_list: subzoneIds,
          resource_spec: resourceSpec,
        });
        nextTick(() => {
          regionRequirementsRef.value!.setInitZoneList(subzoneIds);
        });
      }
    },
  });

  const regionRequirementsRef = useTemplateRef('regionRequirements');

  const formRef = ref<InstanceType<typeof DbForm>>();
  const specRef = ref<InstanceType<typeof SpecSelector>>();
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');
  const cloudInfo = ref({
    id: '' as number | string,
    name: '',
  });
  const formData = reactive(initData());

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  // 后端 validate 要求 replica_count % node_replica_count === 0，前端先拦下，避免提交后才报错
  const validateReplicaCountDivisible = () => {
    const { node_replica_count: nodeReplicaCount, replica_count: replicaCount } = formData.details;
    if (replicaCount && nodeReplicaCount) {
      return replicaCount % nodeReplicaCount === 0;
    }
    return true;
  };

  const rules = {
    'details.node_count': [
      {
        message: t('节点数目前只支持xxx', ['1, 3, 5, 7, 9, 11']),
        trigger: 'change',
        validator: (val: number) => [1, 11, 3, 5, 7, 9].includes(val),
      },
    ],
    // 两个字段都挂同一条规则：改任意一个都能立刻看到「不整除」提示，不依赖另一个字段的触发时机
    'details.node_replica_count': [
      {
        message: t('部署副本集数量需能被每组主机部署副本集数量整除'),
        trigger: 'change',
        validator: validateReplicaCountDivisible,
      },
    ],
    'details.replica_count': [
      {
        message: t('部署副本集数量需能被每组主机部署副本集数量整除'),
        trigger: 'change',
        validator: validateReplicaCountDivisible,
      },
    ],
  };

  const hostNumber = computed(() => {
    const {
      node_count: nodesNumber,
      node_replica_count: setNumberPerHost,
      replica_count: setNumber,
    } = formData.details;

    return Math.ceil((setNumber / setNumberPerHost) * nodesNumber);
  });

  const estimatedCapacity = computed(() => {
    const clusterCapacity = specRef.value?.getData().storage_spec?.[0].min || 0;
    const capacityPercentage = formData.details.oplog_percent;

    return Math.round(clusterCapacity * (capacityPercentage / 100));
  });

  const resourceSepc = computed(
    () =>
      ({
        mongo_machine_set: {
          count: formData.details.node_count,
          spec_id: formData.details.resource_spec.mongo_machine_set.spec_id,
        },
      }) as ComponentProps<typeof EstimatedCost>['params']['resource_spec'],
  );

  const { data: versionList, loading: getVersionsLoading } = useRequest(getVersions, {
    defaultParams: [{ query_key: DBTypes.MONGODB }],
  });

  // 设置 domain 数量
  watch(
    () => formData.details.replica_count,
    (count: number) => {
      if (count > 0 && count <= 200) {
        const len = formData.details.replica_sets.length;
        if (count > len) {
          const appends = Array.from({ length: count - len }, () => ({
            domain: '',
            name: '',
            set_id: '',
          }));
          formData.details.replica_sets.push(...appends);
          return;
        }
        if (count < len) {
          formData.details.replica_sets.splice(count, len - count);
          return;
        }
      }
    },
    {
      immediate: true,
    },
  );

  const handleChangeBiz = (info: BizItem) => {
    applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
  };

  const handleCloudChange = (info: { id: number | string; name: string }) => {
    cloudInfo.value = info;
  };

  const handleResetFormdata = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      replicasetTicketDetail?.refresh();
      return;
    }
    Object.assign(formData, initData());
    nextTick(() => {
      window.changeConfirm = false;
    });
  };

  /**
   * 组装提交的 details；「重置」置灰的计算属性也会调用，须保持无副作用
   */
  const getDetails = () => {
    const { details } = formData;
    return {
      ...details,
      resource_spec: {
        mongo_machine_set: {
          // spec_id: details.resource_spec.spec_id,
          ...specRef.value!.getData(),
          ...regionRequirementsRef.value!.getValue(),
          count: details.node_count,
          label_names: details.resource_spec.mongo_machine_set.labels.map((item: { value: string }) => item.value),
          labels: details.resource_spec.mongo_machine_set.labels.map((item: { id: number }) => String(item.id)),
        },
      },
      spec_id: details.resource_spec.mongo_machine_set.spec_id,
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value || !specRef.value || !regionRequirementsRef.value) {
      return false;
    }
    return modifyState.getDiffList(getDetails()).length < 1;
  });

  const handleSubmit = async () => {
    await formRef.value!.validate();

    baseState.isSubmitting = true;

    const params = {
      ...formData,
      config: {
        send_msg_config: notifyRelatedPersonsRef.value!.getValue(),
      },
      details: getDetails(),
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

<style lang="less" scoped>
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
  }

  .apply-instance {
    :deep(.item-input) {
      width: 435px;
    }

    .input-desc {
      margin-left: 12px;
      font-size: 12px;
      color: #63656e;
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
            width: 314px;
          }
        }
      }
    }
  }
</style>
