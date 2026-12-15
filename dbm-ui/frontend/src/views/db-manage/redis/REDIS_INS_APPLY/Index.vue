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
            perrmision-action-id="redis_cluster_apply"
            @change-biz="handleChangeBiz" />
        </DbCard>
        <RegionRequirementsRedisHaAppend
          v-if="isAppend"
          v-model="formData.details"
          @cloud-change="handleCloudChange" />
        <RegionRequirements
          v-else
          ref="regionRequirements"
          v-model="formData.details"
          @cloud-change="handleCloudChange" />
        <DbCard :title="t('部署配置')">
          <BkFormItem
            :label="t('部署方式')"
            property="details.apply_mode"
            required>
            <BkRadioGroup
              v-model="formData.details.apply_mode"
              :disabled="modifyState.isAdjustApply">
              <BkRadio
                key="new"
                label="new">
                {{ t('全新主机部署') }}
              </BkRadio>
              <BkRadio
                key="append"
                label="append">
                {{ t('已有主从所在主机追加部署') }}
              </BkRadio>
            </BkRadioGroup>
          </BkFormItem>
          <BkFormItem
            v-if="!isAppend"
            :label="t('Redis 版本')"
            property="details.db_version"
            required>
            <DeployVersion
              v-model="formData.details.db_version"
              :db-type="DBTypes.REDIS"
              query-key="redis" />
          </BkFormItem>
          <BkFormItem
            ref="clusterCountRef"
            :label="t('集群数量')"
            property="details.cluster_count"
            required>
            <DbInput
              v-model="formData.details.cluster_count"
              clearable
              :disabled="modifyState.isAdjustApply"
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            v-if="!isAppend"
            ref="groupCountRef"
            :label="t('每组主机部署集群')"
            property="details.group_count"
            required>
            <DbInput
              v-model="formData.details.group_count"
              clearable
              :disabled="modifyState.isAdjustApply"
              :max="formData.details.cluster_count"
              :min="1"
              show-clear-only-hover
              style="width: 185px"
              type="number" />
          </BkFormItem>
          <BkFormItem
            v-if="!isAppend"
            :label="t('Redis 起始端口')"
            property="details.port"
            required>
            <DbInput
              v-model="formData.details.port"
              :disabled="modifyState.isAdjustApply"
              :max="65535"
              :min="1025"
              style="width: 185px"
              type="number" />
            <span class="apply-form-tips ml-10">{{ t('按主机分配（集群实例），系统将从“起始端口”开始自动分配') }}</span>
          </BkFormItem>
          <BkFormItem
            :label="t('访问密码')"
            property="details.redis_pwd"
            required>
            <PasswordInput
              ref="passwordRef"
              v-model="formData.details.redis_pwd"
              :db-type="DBTypes.REDIS"
              @verify-result="verifyResult" />
          </BkFormItem>
          <!-- <BkFormItem
            v-if="!isAppend"
            :label="t('服务器选择')"
            property="details.ip_source"
            required>
            <BkRadioGroup
              v-model="formData.details.ip_source"
              :disabled="modifyState.isAdjustApply"
              class="item-input">
              <BkRadioButton
                key="resource_pool"
                label="resource_pool">
                {{ t('自动从资源池匹配') }}
              </BkRadioButton>
              <BkRadioButton
                v-for="item of Object.values(redisIpSources)"
                :key="item.id"
                :label="item.id">
                {{ item.text }}
              </BkRadioButton>
            </BkRadioGroup>
          </BkFormItem> -->
          <BkFormItem
            class="service"
            :label="t('域名设置')"
            required>
            <DomainTable
              v-model:domains="formData.details.infos"
              :app-abbr="formData.details.db_app_abbr"
              :biz-id="formData.bk_biz_id"
              :city-info="formData.details"
              :cloud-id="cloudInfo.id"
              :is-append="isAppend"
              :max-memory="maxMemory"
              :port="formData.details.port"
              :port-type="portType"
              @host-change="handleHostChange" />
          </BkFormItem>
          <BkFormItem
            v-if="!isAppend"
            :label="t('后端存储规格')"
            property="details.resource_spec.backend_group.spec_id"
            required>
            <SpecSelector
              ref="specRef"
              v-model="formData.details.resource_spec.backend_group.spec_id"
              :biz-id="formData.bk_biz_id"
              :city="formData.details.city_code"
              :cloud-id="formData.details.bk_cloud_id"
              :cluster-type="DBTypes.REDIS"
              :machine-type="MachineTypes.REDIS_TENDIS_CACHE"
              style="width: 435px"
              :subzone-ids="formData.details.sub_zone_ids" />
          </BkFormItem>
          <ResourcePreview
            v-if="!isAppend"
            v-model:tag-list="formData.details.resource_spec.backend_group.labels"
            :biz-id="formData.bk_biz_id"
            :params="{
              city: formData.details.city_name,
              subzones: formData.details.sub_zone_names.join('，'),
              subzone_ids: formData.details.sub_zone_ids.join(','),
              for_bizs: formData.bk_biz_id ? [formData.bk_biz_id, 0] : [0],
              resource_types: [DBTypes.REDIS, 'PUBLIC'],
              spec_id: Number(formData.details.resource_spec.backend_group.spec_id),
              labels: formData.details.resource_spec.backend_group.labels.map((item) => item.id).join(','),
            }"
            property="details.resource_spec.backend_group.labels" />
        </DbCard>
        <DbCard :title="t('补充信息')">
          <EstimatedCost
            :params="{
              db_type: DBTypes.REDIS,
              resource_spec: resourceSepc,
            }" />
          <NotifyRelatedPersons
            ref="notifyRelatedPersonsRef"
            v-model="formData.config.send_msg_config"
            :biz-id="formData.bk_biz_id"
            :db-type="DBTypes.REDIS" />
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
        v-bk-tooltips="{
          content: t('密码不符合要求'),
          disabled: !Boolean(formData.details.redis_pwd) || passwordIsPass,
        }"
        class="w-88"
        :disabled="!passwordIsPass"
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
  import { Form } from 'bkui-vue';
  import _ from 'lodash';
  import type { ComputedRef, UnwrapRef } from 'vue';
  import { type ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import type { Redis } from '@services/model/ticket/ticket';
  import { getRedisMachineList } from '@services/source/redis';
  import { queryMachineInstancePair } from '@services/source/redisToolbox';
  import type { BizItem } from '@services/types';

  import { useApplyBase, useTicketDetail } from '@hooks';

  import { Affinity, ClusterTypes, DBTypes, MachineTypes, MessageTypes, TicketTypes } from '@common/const';

  import DbForm from '@components/db-form/index.vue';

  import BusinessItems from '@views/db-manage/common/apply-items/BusinessItems.vue';
  import DeployVersion from '@views/db-manage/common/apply-items/DeployVersion.vue';
  import EstimatedCost from '@views/db-manage/common/apply-items/EstimatedCost.vue';
  import NotifyRelatedPersons from '@views/db-manage/common/apply-items/NotifyRelatedPersons.vue';
  import RegionRequirements from '@views/db-manage/common/apply-items/region-requirements/Index.vue';
  import RegionRequirementsRedisHaAppend from '@views/db-manage/common/apply-items/region-requirements/RedisHaAppend.vue';
  import ResourcePreview from '@views/db-manage/common/apply-items/ResourcePreview.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import TicketModifyAlert from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyAlert.vue';
  import TicketModifyRemark from '@views/db-manage/common/apply-items/ticket-modify/TicketModifyRemark.vue';
  import PasswordInput from '@views/db-manage/common/password-input/Index.vue';
  import { serviceApplyKey } from '@views/service-apply/const.ts';

  import DomainTable, { type Domain } from './components/domain-table/Index.vue';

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
      apply_mode: 'new', // 是否是追加部署
      bk_cloud_id: 0,
      city_code: '', // 追加就非必填
      city_name: '', // 非协议
      cluster_count: 1,
      cluster_type: ClusterTypes.REDIS_INSTANCE,
      db_app_abbr: '',
      db_version: '', // 追加就非必填
      disaster_tolerance_level: Affinity.CROS_SUBZONE,
      group_count: 1,
      infos: [] as Domain[],
      ip_source: 'resource_pool',
      port: 30000, // 追加就非必填
      redis_pwd: '',
      resource_spec: {
        backend_group: {
          count: 2,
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
    ticket_type: TicketTypes.REDIS_INS_APPLY,
  });

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const { applyBizInfo, baseState, bizState, handleCancel, handleCreateAppAbbr, handleCreateTicket, modifyState } =
    useApplyBase();

  const serviceApply = inject(serviceApplyKey);

  const insTicketDetail = useTicketDetail<Redis.InsApply>(TicketTypes.REDIS_INS_APPLY, {
    onSuccess(ticketDetail) {
      const { config, details } = ticketDetail;
      const { send_msg_config: sendMsgConfig } = config;
      const applyMode = details.ip_source === 'resource_pool' ? 'new' : 'append';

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
        cluster_count: details.infos.length,
        cluster_type: details.cluster_type,
        db_version: details.db_version,
        disaster_tolerance_level: details.disaster_tolerance_level,
        infos: details.infos,
        port: details.port,
        // 后端保存了访问密码；不回填时改单要重新输入，还会多出一项变更
        redis_pwd: details.redis_pwd,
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
        const subzoneIds = details.resource_spec!.backend_group.location_spec.sub_zone_ids || [];
        Object.assign(formData.details, {
          apply_mode: applyMode,
          bk_cloud_id: details.bk_cloud_id,
          city_code: details.city_code,
          cluster_count: details.infos.length,
          cluster_type: details.cluster_type,
          db_version: details.db_version,
          disaster_tolerance_level: details.disaster_tolerance_level,
          group_count: details.infos.length / details.resource_spec!.backend_group.count,
          infos: details.infos,
          port: details.port,
          resource_spec: resourceSpec,
          sub_zone_ids: subzoneIds,
        });
        nextTick(() => {
          regionRequirementsRef.value!.setInitSubzone(subzoneIds);
        });
      } else {
        Object.assign(formData.details, {
          apply_mode: applyMode,
          bk_cloud_id: details.bk_cloud_id,
          city_code: details.city_code,
          cluster_count: details.infos.length,
          cluster_type: details.cluster_type,
          db_version: details.db_version,
          infos: details.infos.map((infoItem) => ({
            cluster_name: infoItem.cluster_name,
            databases: infoItem.databases,
            masterHost: infoItem.backend_group?.master,
            slaveHost: infoItem.backend_group?.slave,
            tags: infoItem.tags,
          })),
        });
      }
    },
  });

  const regionRequirementsRef = useTemplateRef('regionRequirements');
  const notifyRelatedPersonsRef = useTemplateRef('notifyRelatedPersonsRef');

  const formRef = ref<InstanceType<typeof DbForm>>();
  const specRef = ref<InstanceType<typeof SpecSelector>>();
  const clusterCountRef = ref<InstanceType<typeof Form.FormItem>>();
  const groupCountRef = ref<InstanceType<typeof Form.FormItem>>();
  const passwordRef = ref<InstanceType<typeof PasswordInput>>();
  const cloudInfo = ref({
    id: '' as number | string,
    name: '',
  });
  const maxMemory = ref('0G');
  const passwordIsPass = ref(false);

  const formData = reactive(initData());

  const rules = {
    'details.cluster_count': [
      {
        message: t('集群数量 / 每组主机部署集群需为整数'),
        trigger: 'change',
        validator: (value: number) => {
          if (isAppend.value) {
            return true;
          }
          groupCountRef.value!.clearValidate();
          return value % formData.details.group_count === 0;
        },
      },
    ],
    'details.group_count': [
      {
        message: t('集群数量 / 每组主机部署集群需为整数'),
        trigger: 'change',
        validator: (value: number) => {
          clusterCountRef.value!.clearValidate();
          return formData.details.cluster_count % value === 0;
        },
      },
    ],
    'details.redis_pwd': [
      {
        message: t('密码不能为空'),
        trigger: 'blur',
        validator: (value: string) => !!value,
      },
      {
        message: t('密码不满足要求'),
        trigger: 'blur',
        validator: () => passwordRef.value!.validate(),
      },
    ],
  };

  const isAppend = computed(() => formData.details.apply_mode === 'append');
  const machineCount = computed(() => formData.details.cluster_count / formData.details.group_count);
  // 集群数不能被每组集群数整除时 machineCount 是小数，但提交时按向上取整申请机器数，成本预估也用同一个整数保持口径一致
  const appliedMachineCount = computed(() => Math.ceil(machineCount.value));
  const portType = computed(() => {
    if (formData.details.cluster_count % formData.details.group_count !== 0) {
      return '';
    }
    if (formData.details.cluster_count === formData.details.group_count) {
      return 'increment'; // 递增端口号
    }
    if (formData.details.group_count === 1) {
      return 'same'; // 端口号相同
    }
    const ports = Array(formData.details.group_count)
      .fill(0)
      .map((_, index) => formData.details.port + index);
    const groups = formData.details.cluster_count / formData.details.group_count;
    return _.flatMap(
      Array(groups)
        .fill(0)
        .map(() => ports),
    );
  });

  const resourceSepc = computed(
    () =>
      ({
        backend_group: {
          count: appliedMachineCount.value,
          spec_id: formData.details.resource_spec.backend_group.spec_id,
        },
      }) as ComponentProps<typeof EstimatedCost>['params']['resource_spec'],
  );

  watch(
    [() => formData.details.resource_spec.backend_group.spec_id, machineCount],
    ([newSpecId]) => {
      nextTick(() => {
        // 追加部署模式下规格选择器已卸载（单据回填的规格仍在），不计算 Maxmemory
        if (newSpecId && specRef.value) {
          const { mem } = specRef.value.getData();
          // machineCount / cluster_count 恒等于 1 / group_count，不整除时公式依然成立，不要改成取整后的机器数
          const capicity = ((mem?.min ?? 0) * 0.9 * machineCount.value) / formData.details.cluster_count;
          maxMemory.value = `${capicity.toFixed(2)}G`;
        } else {
          maxMemory.value = '0G';
        }
      });
    },
    {
      deep: true,
    },
  );

  // 设置 domain 数量
  watch(
    () => formData.details.cluster_count,
    (count) => {
      if (count > 0 && count <= 200) {
        const len = formData.details.infos.length;
        if (count > len) {
          const appends = Array.from({ length: count - len }, () => ({
            cluster_name: '',
            databases: 2,
            masterHost: {
              bk_cloud_id: 0,
              bk_host_id: 0,
              ip: '',
            },
            slaveHost: {
              bk_cloud_id: 0,
              bk_host_id: 0,
              ip: '',
            },
          }));
          formData.details.infos.push(...appends);
          return;
        }
        if (count < len) {
          formData.details.infos.splice(count, len - count);
          return;
        }
      }
    },
    {
      immediate: true,
    },
  );

  // 全新部署的 infos 不带主机字段；切到追加部署时补齐，表格渲染与提交都按完整形状处理
  watch(isAppend, (value) => {
    if (value) {
      for (const infoItem of formData.details.infos) {
        infoItem.masterHost ??= {
          bk_cloud_id: 0,
          bk_host_id: 0,
          ip: '',
        };
        infoItem.slaveHost ??= {
          bk_cloud_id: 0,
          bk_host_id: 0,
          ip: '',
        };
      }
    }
  });

  const verifyResult = (isPass: boolean) => {
    passwordIsPass.value = isPass;
  };

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const handleChangeBiz = (info: BizItem) => {
    applyBizInfo(info);
    serviceApply?.changeBizId(info.bk_biz_id);
  };

  const handleCloudChange = (info: { id: number | string; name: string }) => {
    cloudInfo.value = info;
  };

  const handleHostChange = async (filedName: string, value: string, index: number) => {
    await formRef.value!.validate(filedName);
    getRedisMachineList({
      bk_city_name: formData.details.city_name,
      bk_cloud_id: formData.details.bk_cloud_id,
      cluster_type: ClusterTypes.REDIS_INSTANCE,
      instance_role: 'redis_master',
      ip: value,
    }).then((data) => {
      const redisMachineList = data.results;
      if (redisMachineList.length) {
        const [redisMachineItem] = redisMachineList;
        Object.assign(formData.details.infos[index], {
          masterHost: {
            bk_cloud_id: redisMachineItem.bk_cloud_id,
            bk_host_id: redisMachineItem.bk_host_id,
            ip: value,
          },
        });

        const ipInfo = `${formData.details.bk_cloud_id}:${value}`;
        queryMachineInstancePair({ machines: [ipInfo] }).then((pairResult) => {
          const ipMap = pairResult.machines!;
          if (ipMap[ipInfo]) {
            Object.assign(formData.details.infos[index], {
              slaveHost: {
                bk_cloud_id: ipMap[ipInfo].bk_cloud_id,
                bk_host_id: ipMap[ipInfo].bk_host_id,
                ip: ipMap[ipInfo].ip,
              },
            });
          }
        });
      }
    });
  };

  const handleResetFormdata = () => {
    // 改单模式下重置回到单据当前内容
    if (modifyState.isModify) {
      insTicketDetail?.refresh();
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
    const { details }: { details: Partial<UnwrapRef<typeof formData>['details']> } = _.cloneDeep(formData);

    if (details.apply_mode === 'new') {
      Object.assign(details, {
        infos: details.infos!.map((infoItem) => ({
          cluster_name: infoItem.cluster_name,
          databases: infoItem.databases,
          tags: infoItem.tags,
        })),
        resource_spec: {
          backend_group: {
            ...specRef.value!.getData(),
            ...regionRequirementsRef.value!.getValue(),
            count: appliedMachineCount.value,
            label_names: details.resource_spec!.backend_group.labels.map((item: { value: string }) => item.value),
            labels: details.resource_spec!.backend_group.labels.map((item: { id: number }) => String(item.id)),
            spec_id: details.resource_spec!.backend_group.spec_id,
          },
        },
      });
    } else {
      delete details.port;
      // delete details.city_code;
      delete details.db_version;
      delete details.resource_spec;

      Object.assign(details, {
        infos: details.infos!.map((infoItem) => ({
          backend_group: {
            master: infoItem.masterHost,
            slave: infoItem.slaveHost,
          },
          cluster_name: infoItem.cluster_name,
          databases: infoItem.databases,
          tags: infoItem.tags,
        })),
      });
    }

    delete details.cluster_count;
    delete details.group_count;
    delete details.apply_mode;
    delete details.city_name;

    return {
      ...details,
      append_apply: isAppend.value,
      ip_source: isAppend.value ? 'manual_input' : 'resource_pool',
    };
  };

  // 改单模式下与单据当前内容无差异时置灰「重置」；getDetails 依赖的组件挂载前不判断，否则会取到空引用
  // 显式标注类型：它在模板里使用，靠推断会经 regionRequirementsRef 绕回模板形成循环推断
  const isModifyUnchanged: ComputedRef<boolean> = computed(() => {
    if (!modifyState.isModify || !modifyState.ticketData.value) {
      return false;
    }
    if (formData.details.apply_mode === 'new' && (!specRef.value || !regionRequirementsRef.value)) {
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

    :deep(.password-form-item) {
      width: 435px;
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
