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
    <div class="shared-cluster-apply">
      <TicketModifyAlert />
      <DbForm
        ref="formRef"
        auto-label-width
        class="apply-form mb-32"
        :model="formData"
        :rules="rules">
        <DbCard :title="t('基本信息')">
          <BusinessItems
            v-model:app-abbr="formData.details.db_app_abbr"
            v-model:biz-id="formData.bk_biz_id"
            perrmision-action-id="mongodb_apply"
            @change-biz="handleChangeBiz" />
          <ClusterName
            v-model="formData.details.cluster_name"
            :biz-id="formData.bk_biz_id"
            :cluster-type="ClusterTypes.MONGO_SHARED_CLUSTER"
            :db-app-abbr="formData.details.db_app_abbr" />
          <ClusterAlias
            v-model="formData.details.cluster_alias"
            :biz-id="formData.bk_biz_id"
            :cluster-type="ClusterTypes.MONGO_SHARED_CLUSTER" />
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
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            label="Config Server"
            required>
            <div class="resource-pool-item">
              <BkFormItem
                :label="t('规格')"
                property="details.resource_spec.mongo_config.spec_id"
                required>
                <SpecSelector
                  ref="mongoCofigSpecRef"
                  v-model="formData.details.resource_spec.mongo_config.spec_id"
                  :biz-id="formData.bk_biz_id"
                  :cloud-id="formData.details.bk_cloud_id"
                  :cluster-type="DBTypes.MONGODB"
                  :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                  :machine-type="MachineTypes.MONGO_CONFIG"
                  :region="formData.details.bk_cloud_region"
                  :zone-list="formData.details.bk_cloud_zone_list" />
              </BkFormItem>
              <ResourcePreview
                v-model:tag-list="formData.details.resource_spec.mongo_config.labels"
                :biz-id="formData.bk_biz_id"
                :params="{
                  bk_cloud_region: formData.details.bk_cloud_region,
                  bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                  for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                  resource_types: [DBTypes.MONGODB, 'PUBLIC'],
                  spec_id: Number(formData.details.resource_spec.mongo_config.spec_id),
                  labels: formData.details.resource_spec.mongo_config.labels.map((item) => item.id).join(','),
                }"
                property="details.resource_spec.mongo_config.labels" />
              <BkFormItem
                :label="t('数量')"
                property="details.resource_spec.mongo_config.count"
                required>
                <DbInput
                  v-model="formData.details.resource_spec.mongo_config.count"
                  disabled
                  type="number" />
                <span class="input-desc">{{ t('需要n台', { n: 3 }) }}</span>
              </BkFormItem>
            </div>
          </BkFormItem>
          <BkFormItem
            label="Mongos"
            required>
            <div class="resource-pool-item">
              <BkFormItem
                :label="t('规格')"
                property="details.resource_spec.mongos.spec_id"
                required>
                <SpecSelector
                  ref="mongosSpecRef"
                  v-model="formData.details.resource_spec.mongos.spec_id"
                  :biz-id="formData.bk_biz_id"
                  :cloud-id="formData.details.bk_cloud_id"
                  :cluster-type="DBTypes.MONGODB"
                  :disaster-tolerance-level="formData.details.disaster_tolerance_level"
                  :machine-type="MachineTypes.MONGOS"
                  :region="formData.details.bk_cloud_region"
                  :zone-list="formData.details.bk_cloud_zone_list" />
              </BkFormItem>
              <ResourcePreview
                v-model:tag-list="formData.details.resource_spec.mongos.labels"
                :biz-id="formData.bk_biz_id"
                :params="{
                  bk_cloud_region: formData.details.bk_cloud_region,
                  bk_cloud_zone_list: formData.details.bk_cloud_zone_list || undefined,
                  for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
                  resource_types: [DBTypes.MONGODB, 'PUBLIC'],
                  spec_id: Number(formData.details.resource_spec.mongos.spec_id),
                  labels: formData.details.resource_spec.mongos.labels.map((item) => item.id).join(','),
                }"
                property="details.resource_spec.mongos.labels" />
              <BkFormItem
                :label="t('数量')"
                property="details.resource_spec.mongos.count"
                required>
                <DbInput
                  v-model="formData.details.resource_spec.mongos.count"
                  :disabled="modifyState.isAdjustApply"
                  :min="2"
                  type="number" />
                <span class="input-desc">{{ t('至少n台', { n: 2 }) }}</span>
              </BkFormItem>
            </div>
          </BkFormItem>
          <BkFormItem
            label="ShardSvr"
            required>
            <MongoConfigSpec
              v-model="formData.details.resource_spec.mongodb"
              v-model:apply-schema="applySchema"
              v-model:spec-data="mongoConfigSpecData"
              :params="{
                region: formData.details.bk_cloud_region,
                bk_biz_id: formData.bk_biz_id,
                zone_list: formData.details.bk_cloud_zone_list,
                disaster_tolerance_level: formData.details.disaster_tolerance_level,
                bk_cloud_id: formData.details.bk_cloud_id,
              }" />
          </BkFormItem>
          <BkFormItem
            :label="t('每台主机 oplog 容量占比')"
            property="details.oplog_percent"
            required>
            <DbInput
              v-model="formData.details.oplog_percent"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="100"
              :min="0"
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
        :confirm-handler="handleResetformData"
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
  import type { ComputedRef, UnwrapRef } from 'vue';
  import { inject } from 'vue';
  import { type ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import type { Mongodb } from '@services/model/ticket/ticket';
  import { getVersions } from '@services/source/version';
  import type { BizItem } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MachineTypes, MessageTypes, TicketTypes } from '@common/const';
  import { clusterNameSymbolRegx } from '@common/regex';

  import DbForm from '@components/db-form/index.vue';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import ClusterAlias from '@views/db-manage/common/apply-items/ClusterAlias.vue';
  import ClusterName from '@views/db-manage/common/apply-items/ClusterName.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements-mongodb/Index.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import { APPLY_SCHEME } from '@views/db-manage/common/apply-schema/Index.vue';
  import TagOperation from '@views/db-manage/common/cluster-batch-add-tag/components/tag-operation/Index.vue';
  import { useDeployClusterTags } from '@views/db-manage/common/deploy-cluster-tag/hooks/useDeployClusterTags';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import MongoConfigSpec from './components/MongoConfigSpec.vue';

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
      cluster_alias: '',
      cluster_name: '',
      cluster_type: ClusterTypes.MONGO_SHARED_CLUSTER,
      db_app_abbr: '',
      db_version: '',
      disaster_tolerance_level: Affinity.CROSS_SUBZONE_WEAK,
      ip_source: 'resource_pool',
      oplog_percent: 10,
      resource_spec: {
        mongo_config: {
          count: 3,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
        mongodb: {
          capacity: 0,
          count: 0,
          labels: [] as {
            id: number;
            value: string;
          }[],
          machine_group_shard_num: 0,
          shard_machine_group: 0,
          shard_node_count: 3,
          shards_num: 0,
          spec_id: 0,
        },
        mongos: {
          count: 2,
          labels: [] as {
            id: number;
            value: string;
          }[],
          spec_id: '',
        },
      },
      start_port: 27021,
    },
    remark: '',
    ticket_type: TicketTypes.MONGODB_SHARD_APPLY,
  });

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();
  const serviceApply = inject(serviceApplyKey);

  const shardTicketDetail = useTicketDetail<Mongodb.ShardApply>(TicketTypes.MONGODB_SHARD_APPLY, {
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
        bk_cloud_region: details.bk_cloud_region || 'default',
        cluster_alias: details.cluster_alias,
        cluster_name: details.cluster_name,
        cluster_type: details.cluster_type,
        db_version: details.db_version,
        disaster_tolerance_level: details.disaster_tolerance_level,
        ip_source: details.ip_source,
        oplog_percent: details.oplog_percent,
        start_port: details.start_port,
      });

      if (details.ip_source === 'resource_pool') {
        const resourceSpec = Object.entries(details.resource_spec!).reduce((prev, [specType, specInfo]) => {
          const labels = (specInfo.labels || []).map((labelItem, labelIndex) => ({
            id: Number(labelItem),
            // MCP / API 建的单据可能没有 label_names、location_spec，标签名由标签选择器按 id 补齐
            value: specInfo.label_names?.[labelIndex],
          }));
          return Object.assign(prev, {
            [specType]: {
              ...formData.details.resource_spec[
                specType as keyof UnwrapRef<typeof formData>['details']['resource_spec']
              ],
              count: specInfo.count,
              labels,
              spec_id: specInfo.spec_id,
            },
          });
        }, {});
        const subzoneIds = details.resource_spec!.mongo_config.location_spec?.bk_cloud_zone_list || [];
        Object.assign(formData.details, {
          bk_cloud_zone_list: subzoneIds,
          resource_spec: resourceSpec,
        });
        // ShardSvr 的机器组数、集群 Shard 数存在 details 顶层；每个 Shard 节点数未单独保存，按总机器数 / 机器组数反推（后端校验整除）
        // details 类型未声明 capacity，后端按提交原样保存 resource_spec，带用户填写的集群容量需求
        const mongodbSpec = details.resource_spec!.mongodb as {
          capacity: number;
        } & Mongodb.ShardApply['resource_spec']['mongodb'];
        Object.assign(formData.details.resource_spec.mongodb, {
          capacity: mongodbSpec.capacity || 0,
          shard_machine_group: details.shard_machine_group,
          shard_node_count: mongodbSpec.count / details.shard_machine_group,
          shards_num: details.shard_num,
        });
        // 自动推荐方案的容量必填，自定义方案提交的容量为 0
        // 调整申请只放开规格与机器组数，自动推荐方案选规格会连带改 Shard 数，按自定义方案回填（容量原样提交）
        applySchema.value =
          mongodbSpec.capacity && !modifyState.isAdjustApply ? APPLY_SCHEME.AUTO : APPLY_SCHEME.CUSTOM;
        // 提交时 ShardSvr 的规格详情取自 specData，原本只在选择部署方案时写入
        mongoConfigSpecData.value = mongodbSpec;
        nextTick(() => {
          regionRequirementsRef.value!.setInitZoneList(subzoneIds);
        });
      }
    },
  });

  const regionRequirementsRef = useTemplateRef('regionRequirements');

  const formRef = ref<InstanceType<typeof DbForm>>();
  const mongoCofigSpecRef = ref<InstanceType<typeof SpecSelector>>();
  const mongosSpecRef = ref<InstanceType<typeof SpecSelector>>();
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');

  const applySchema = ref<APPLY_SCHEME>(APPLY_SCHEME.AUTO);
  const mongoConfigSpecData = ref<ComponentProps<typeof MongoConfigSpec>['specData']>();
  const cloudInfo = ref({
    id: '' as number | string,
    name: '',
  });

  const formData = reactive(initData());

  const { getSubmitTags, initEditorTags, resetEditorTags, tagEditorData, tagEditorKey, tagOperationRef } =
    useDeployClusterTags();

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const rules = {
    'details.cluster_name': [
      {
        message: t('以小写英文字母开头_且只能包含英文字母_数字_连字符'),
        trigger: 'blur',
        validator: (val: string) => clusterNameSymbolRegx.test(val),
      },
    ],
    'details.resource_spec.mongodb.capacity': [
      {
        message: t('集群容量需求不能为空'),
        trigger: 'change',
        validator: (value: number) => !!value,
      },
    ],
    'details.resource_spec.mongodb.machine_group_shard_num': [
      {
        message: t('集群 Shard 数 / 机器组数，需要整除'),
        trigger: 'change',
        validator: () => {
          const { shard_machine_group: shardMachineGroup, shards_num: shardsNum } =
            formData.details.resource_spec.mongodb;
          if (shardMachineGroup && shardsNum) {
            return shardsNum % shardMachineGroup === 0;
          }
          return true;
        },
      },
    ],
    'details.resource_spec.mongodb.shard_machine_group': [
      {
        message: t('机器组数不能为空'),
        trigger: 'change',
        validator: (value: number) => !!value,
      },
    ],
    'details.resource_spec.mongodb.shard_node_count': [
      {
        message: t('每个 Shard 节点数不能为空'),
        trigger: 'change',
        validator: (value: number) => !!value,
      },
    ],
    'details.resource_spec.mongodb.shards_num': [
      {
        message: t('集群 Shard 数不能为空'),
        trigger: 'change',
        validator: (value: number) => !!value,
      },
    ],
    'details.resource_spec.mongodb.spec_id': [
      {
        message: t('规格不能为空'),
        trigger: 'change',
        validator: (value: number) => !!value,
      },
    ],
    'details.resource_spec.mongos.count': [
      {
        message: t('至少n台', { n: 2 }),
        trigger: 'change',
        validator: (value: number) => value >= 2,
      },
    ],
  };

  const estimatedCapacity = computed(() => {
    const capacityPercentage = formData.details.oplog_percent;
    const capacity = formData.details.resource_spec.mongodb.capacity || 0;

    return Math.round(capacity * (capacityPercentage / 100));
  });

  const resourceSepc = computed(
    () =>
      ({
        mongo_config: {
          count: formData.details.resource_spec.mongo_config.count,
          spec_id: formData.details.resource_spec.mongo_config.spec_id,
        },
        mongodb: {
          count: formData.details.resource_spec.mongodb.count,
          spec_id: formData.details.resource_spec.mongodb.spec_id,
        },
        mongos: {
          count: formData.details.resource_spec.mongos.count,
          spec_id: formData.details.resource_spec.mongos.spec_id,
        },
      }) as ComponentProps<typeof EstimatedCost>['params']['resource_spec'],
  );

  watch(
    () => [
      formData.details.resource_spec.mongodb.shards_num,
      formData.details.resource_spec.mongodb.shard_machine_group,
    ],
    () => {
      formRef.value!.validate('details.resource_spec.mongodb.machine_group_shard_num');
    },
  );

  const { data: versionList, loading: getVersionsLoading } = useRequest(getVersions, {
    defaultParams: [{ query_key: DBTypes.MONGODB }],
  });

  const handleChangeBiz = (info: BizItem) => {
    applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
  };

  const handleCloudChange = (info: { id: number | string; name: string }) => {
    cloudInfo.value = info;
  };

  const handleResetformData = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      shardTicketDetail?.refresh();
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
    const { details } = formData;
    const { resource_spec: resourceSpec } = details;
    const { mongo_config: mongoConfig, mongodb, mongos } = resourceSpec;
    const mongodbSpecData = mongoConfigSpecData.value as NonNullable<UnwrapRef<typeof mongoConfigSpecData>>;
    const regionAndDisasterParams = regionRequirementsRef.value!.getValue();

    return {
      ...details,
      resource_spec: {
        mongo_config: {
          count: mongoConfig.count,
          // spec_id: mongoConfig.spec_id,
          ...mongoCofigSpecRef.value!.getData(),
          ...regionAndDisasterParams,
          label_names: mongoConfig.labels.map((item: { value: string }) => item.value),
          labels: mongoConfig.labels.map((item: { id: number }) => String(item.id)),
        },
        mongodb: {
          // ...mongodb,
          ...regionAndDisasterParams,
          capacity: mongodb.capacity,
          count: mongodb.count,
          cpu: mongodbSpecData.cpu,
          instance_num: mongodbSpecData.instance_num,
          label_names: mongodb.labels.map((item: { value: string }) => item.value),
          labels: mongodb.labels.map((item: { id: number }) => String(item.id)),
          mem: mongodbSpecData.mem,
          spec_id: mongodb.spec_id,
          spec_name: mongodbSpecData.spec_name,
          storage_spec: mongodbSpecData.storage_spec,
        },
        mongos: {
          ...mongos,
          ...mongosSpecRef.value!.getData(),
          ...regionAndDisasterParams,
          label_names: mongos.labels.map((item: { value: string }) => item.value),
          labels: mongos.labels.map((item: { id: number }) => String(item.id)),
        },
      },
      shard_machine_group: mongodb.shard_machine_group,
      shard_num: mongodb.shards_num,
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前、ShardSvr 规格详情就绪前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value) {
      return false;
    }
    if (
      !mongoCofigSpecRef.value ||
      !mongosSpecRef.value ||
      !regionRequirementsRef.value ||
      !mongoConfigSpecData.value
    ) {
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

  .shared-cluster-apply {
    .input-desc {
      margin-left: 12px;
      font-size: 12px;
      color: #63656e;
    }

    .item-input {
      width: 435px;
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
