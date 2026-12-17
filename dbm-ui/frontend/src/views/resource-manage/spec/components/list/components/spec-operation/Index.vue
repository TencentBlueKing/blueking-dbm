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
  <div class="spec-create-form">
    <DbForm
      ref="formRef"
      form-type="vertical"
      :model="formdata">
      <BkFormItem
        ref="nameInputRef"
        :label="t('规格名称')"
        property="spec_name"
        required
        :rules="nameRules">
        <DbInput
          v-model.trim="formdata.spec_name"
          :maxlength="128"
          :placeholder="t('请输入')"
          show-word-limit
          @input="handleInputName" />
      </BkFormItem>
      <div class="machine-item">
        <div class="machine-item-label">
          {{ machineTypeLabel }}
        </div>
        <div class="machine-item-content">
          <SpecDeviceOrCpuMem
            ref="specDeviceOrCpuMemRef"
            v-model:cpu="formdata.cpu"
            v-model:device-class="formdata.device_class"
            v-model:mem="formdata.mem"
            :editable="editable" />
          <SpecStorage
            ref="specStorageRef"
            :data="formdata.storage_spec"
            :db-type="dbType"
            :editable="editable"
            :is-required="isRequired"
            :mode="mode"
            @table-value-change="handleTableValueChange" />
        </div>
      </div>
      <BkFormItem
        v-if="hasInstance"
        :label="t('每台主机实例数量')"
        property="instance_num"
        required>
        <DbInput
          v-model="formdata.instance_num"
          :allow-empty-value="false"
          :min="1"
          type="number" />
      </BkFormItem>
      <SpecQps
        v-if="hasQPS && formdata.qps"
        v-model="formdata.qps"
        :editable="editable" />
      <BizScopeItem
        ref="bizScopeItemRef"
        :data="formdata.biz_scope"
        @change="bizScopeChange" />
      <BkFormItem :label="t('描述')">
        <DbInput
          v-model="formdata.desc"
          :maxlength="100"
          :placeholder="t('请输入xx', [t('描述')])"
          show-word-limit
          type="textarea" />
      </BkFormItem>
      <BkFormItem :label="t('是否启用')">
        <BkPopConfirm
          :confirm-text="formdata.enable ? t('停用') : t('启用')"
          :content="
            formdata.enable
              ? t('停用：存量集群的变更操作不受影响，新增集群不可使用此规格')
              : t('启用：所有场景均可使用，如：部署、扩容、迁移规格')
          "
          :is-show="isShowSwitchTip"
          placement="bottom"
          :title="formdata.enable ? t('确认停用该规格？') : t('确认启用该规格？')"
          trigger="manual"
          width="308"
          @cancel="handleCancelSwitch"
          @confirm="handleConfirmSwitch">
          <BkSwitcher
            v-model="formdata.enable"
            size="small"
            theme="primary"
            @change="handleChangeSwitch" />
        </BkPopConfirm>
        <span class="enable-desc ml-4">
          {{
            `（${t('启用：所有场景均可使用，如：部署、扩容、迁移规格')}；${t('停用：存量集群的变更操作不受影响，新增集群不可使用此规格')}）`
          }}
        </span>
      </BkFormItem>
      <BkFormItem
        v-if="isShowReplenish"
        :label="t('自动补货')">
        <BkSwitcher
          v-model="needReplenish"
          size="small"
          theme="primary"
          @change="handleChangeNeedReplenish" />
        <span class="enable-desc ml-4">
          {{ `（${t('开启后，当资源池主机数低于参考水位时，将自动补货至目标配置')}）` }}
        </span>
      </BkFormItem>
      <BkFormItem
        v-if="isShowReplenish && needReplenish"
        :label="t('参考水位')">
        <DbInput
          v-model.trim="ratioValue"
          style="width: 200px"
          suffix="%" />
      </BkFormItem>
    </DbForm>
  </div>
  <div class="spec-create-footer">
    <span
      v-bk-tooltips="{
        content: t('请编辑配置'),
        disabled: isChange,
      }"
      class="inline-block">
      <BkButton
        class="mr-8 w-88"
        :disabled="!isChange"
        :loading="isLoading"
        theme="primary"
        @click="submit">
        {{ t('提交') }}
      </BkButton>
    </span>
    <BkButton
      class="w-88"
      :loading="isLoading"
      @click="cancel">
      {{ t('取消') }}
    </BkButton>
  </div>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import type ResourceSpecModel from '@services/model/resource-spec/resourceSpec';
  import {
    addSpecReplenishTag,
    createResourceSpec,
    setSpecReplenishRatio,
    updateResourceSpec,
    verifyDuplicatedSpecName,
  } from '@services/source/dbresourceSpec';

  import { useFunController } from '@stores';

  import { ClusterTypes, DBTypes, MachineTypes } from '@common/const';

  import { messageSuccess } from '@utils';

  import { useHasQPS } from '../../hooks/useHasQPS';

  import BizScopeItem from './components/BizScopeItem.vue';
  import SpecDeviceOrCpuMem from './components/spec-device-or-cpu-mem/Index.vue';
  import SpecStorage from './components/spec-storage/Index.vue';
  import SpecQps from './components/SpecQPS.vue';

  interface Emits {
    (e: 'cancel'): void;
    (e: 'successed'): void;
  }

  interface Props {
    data?: ResourceSpecModel;
    dbType: DBTypes;
    hasInstance: boolean;
    machineType: MachineTypes;
    machineTypeLabel: string;
    mode: 'create' | 'edit' | 'clone';
    ratioMap?: Record<string, number>;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const funControllerStore = useFunController();

  const notRequiredStorageList = [
    `${DBTypes.MYSQL}_proxy`,
    `${DBTypes.REDIS}_${ClusterTypes.TWEMPROXY_REDIS_INSTANCE}`,
    `${DBTypes.REDIS}_${ClusterTypes.TWEMPROXY_TENDIS_SSD_INSTANCE}`,
    `${DBTypes.REDIS}_${ClusterTypes.PREDIXY_TENDISPLUS_CLUSTER}`,
    `${DBTypes.ES}_es_client`,
    `${DBTypes.PULSAR}_pulsar_broker`,
    `${DBTypes.TENDBCLUSTER}_proxy`,
    `${DBTypes.SQLSERVER}_sqlserver`,
  ];

  const isShowReplenish = funControllerStore.funControllerData?.getFlatData('resourceManage').specListReplenish;

  const isRequired = !notRequiredStorageList.includes(`${props.dbType}_${props.machineType}`);

  const isSqlserver = computed(() => props.dbType === DBTypes.SQLSERVER);
  const editable = computed(() => !(props.mode === 'edit' && Boolean(props.data?.is_refer)));

  const initFormdata = () => {
    if (props.data) {
      const data = _.cloneDeep(props.data);
      return data;
    }

    const genStorageSpec = () => [
      {
        max: '' as string | number,
        min: '' as string | number,
        mount_point: isRequired ? '/data' : '',
        type: '',
      },
    ];

    const genSystemDriveStorageSpec = () => [
      {
        isSystemDrive: true,
        max: '' as string | number,
        min: '' as string | number,
        mount_point: 'C:\\',
        type: '',
      },
      {
        isSystemDrive: true,
        max: '' as string | number,
        min: '' as string | number,
        mount_point: 'D:\\',
        type: '',
      },
    ];

    return {
      biz_scope: [] as number[],
      cpu: {
        max: '' as string | number,
        min: '' as string | number,
      },
      desc: '',
      device_class: [],
      enable: true,
      instance_num: 1,
      mem: {
        max: '' as string | number,
        min: '' as string | number,
      },
      qps: {
        max: '',
        min: '',
      },
      spec_cluster_type: props.dbType,
      spec_id: undefined,
      spec_machine_type: props.machineType,
      spec_name: '',
      storage_spec: isSqlserver.value ? genSystemDriveStorageSpec() : genStorageSpec(),
    };
  };

  const { t } = useI18n();
  const { hasQPS } = useHasQPS(props);

  const formRef = useTemplateRef('formRef');
  const nameInputRef = useTemplateRef('nameInputRef');
  const specDeviceOrCpuMemRef = useTemplateRef('specDeviceOrCpuMemRef');
  const specStorageRef = useTemplateRef('specStorageRef');
  const bizScopeItemRef = useTemplateRef('bizScopeItemRef');

  const formdata = ref(initFormdata());
  const isLoading = ref(false);
  const isCustomInput = ref(false);
  const isShowSwitchTip = ref(false);
  const isTableValueChange = ref(false);
  const isBizScopeChange = ref(false);
  const needReplenish = ref(false);
  const needReplenishChange = ref(false);
  const ratioValue = ref(0);
  const initFormdataStringify = JSON.stringify(formdata.value);
  let initNeedReplenish = false;
  let initRatioValue = 0;

  const isChange = computed(
    () =>
      JSON.stringify(formdata.value) !== initFormdataStringify ||
      isTableValueChange.value ||
      isBizScopeChange.value ||
      needReplenishChange.value ||
      ratioValue.value !== initRatioValue,
  );

  const nameRules = computed(() => [
    {
      message: t('规格名称不能为空'),
      required: true,
      trigger: 'blur',
      validator: (value: string) => !!value,
    },
    {
      message: t('规格名称已存在_请修改规格'),
      trigger: 'blur',
      validator: (value: string) => {
        if (props.mode !== 'edit') {
          return true;
        }
        return verifyDuplicatedSpecName({
          spec_cluster_type: props.dbType,
          spec_id: formdata.value.spec_id,
          spec_machine_type: props.machineType,
          spec_name: value,
        }).then((exists) => !exists);
      },
    },
  ]);

  watch(
    () => [formdata.value.cpu, formdata.value.mem, formdata.value.storage_spec, formdata.value.qps],
    () => {
      if (props.mode === 'create' && isCustomInput.value === false) {
        formdata.value.spec_name = getName();
        nameInputRef.value?.clearValidate();
      }
    },
    { deep: true },
  );

  watch(
    () => props.data,
    () => {
      if (isShowReplenish && props.data?.needReplenish) {
        needReplenish.value = props.data.needReplenish;
        initNeedReplenish = props.data.needReplenish;
      }
    },
    {
      immediate: true,
    },
  );

  watch(
    () => props.ratioMap,
    () => {
      if (isShowReplenish && props.ratioMap) {
        ratioValue.value = (props.ratioMap?.[`${formdata.value.spec_id}`] || props.ratioMap['default']) * 100;
        initRatioValue = ratioValue.value;
      }
    },
    {
      immediate: true,
    },
  );

  const handleTableValueChange = () => {
    isTableValueChange.value = true;
  };

  const bizScopeChange = () => {
    isBizScopeChange.value = true;
  };

  const handleCancelSwitch = () => {
    isShowSwitchTip.value = false;
  };

  const handleChangeSwitch = () => {
    isShowSwitchTip.value = true;
    formdata.value.enable = !formdata.value.enable;
  };

  const handleChangeNeedReplenish = () => {
    needReplenishChange.value = needReplenish.value !== initNeedReplenish;
  };

  const handleConfirmSwitch = () => {
    formdata.value.enable = !formdata.value.enable;
    handleCancelSwitch();
  };

  const getName = () => {
    const { cpu, mem, qps, storage_spec: StorageSpec } = formdata.value;
    const displayList = [
      {
        unit: t('核'),
        value: cpu.min,
      },
      {
        unit: 'G',
        value: mem.min,
      },
      {
        unit: 'G',
        value: Math.min(...StorageSpec.map((item) => Number(item.min))),
      },
      {
        unit: '/s',
        value: qps?.min ?? 0,
      },
    ];
    return displayList
      .filter((item) => item.value)
      .map((item) => item.value + item.unit)
      .join('_');
  };

  const handleInputName = () => {
    isCustomInput.value = true;
  };

  const submit = async () => {
    isLoading.value = true;
    try {
      await formRef.value!.validate();
      const storageSpec = await specStorageRef.value!.getValue();
      const params = Object.assign(_.cloneDeep(formdata.value), {
        biz_scope: bizScopeItemRef.value!.getValue(),
        device_class: formdata.value.device_class[0] === '-1' ? [] : formdata.value.device_class,
        spec_id: (formdata.value as ResourceSpecModel).spec_id,
        storage_spec: storageSpec,
      });
      const type = specDeviceOrCpuMemRef.value!.getCurrentType();
      if (type === 'device_class') {
        const deviceClassCpuMem = specDeviceOrCpuMemRef.value!.getDeviceClassCpuMem();
        Object.assign(params, deviceClassCpuMem);
      } else {
        params.device_class = [];
      }

      // QPS 输入框给的是字符串，编辑与新建都按数字提交
      if (hasQPS.value && params.qps) {
        params.qps = {
          max: Number(params.qps.max),
          min: Number(params.qps.min),
        };
      }

      // 编辑规格
      if (props.mode === 'edit') {
        const requestList = [updateResourceSpec(params)];
        if (isShowReplenish) {
          requestList.push(
            addSpecReplenishTag({
              need_replenish: needReplenish.value,
              spec_ids: [params.spec_id],
            }),
          );
          requestList.push(
            setSpecReplenishRatio({
              ratio_map: {
                ...props.ratioMap,
                [params.spec_id]: ratioValue.value / 100,
              },
            }),
          );
        }
        // 等全部请求结束再由 finally 复位 loading，防止重复提交
        await Promise.all(requestList);
        messageSuccess(t('编辑成功'));
        emits('successed');
        window.changeConfirm = false;
        return;
      }

      if (!props.hasInstance) {
        delete params.instance_num;
      }

      if (!hasQPS.value) {
        delete params.qps;
      }

      // 新增规格
      const specData = await createResourceSpec(params);
      const requestList = [];
      if (isShowReplenish) {
        requestList.push(
          addSpecReplenishTag({
            need_replenish: needReplenish.value,
            spec_ids: [specData.spec_id],
          }),
        );
        requestList.push(
          setSpecReplenishRatio({
            ratio_map: {
              ...props.ratioMap,
              [specData.spec_id]: ratioValue.value / 100,
            },
          }),
        );
      }
      await Promise.all(requestList);
      messageSuccess(t('新建成功'));
      emits('successed');
      window.changeConfirm = false;
    } finally {
      isLoading.value = false;
    }
  };

  const cancel = () => {
    emits('cancel');
  };
</script>

<style lang="less" scoped>
  .spec-create-form {
    max-height: calc(100vh - 105px);
    padding: 28px 40px 21px;
    overflow-y: auto;

    :deep(.bk-form-label) {
      font-weight: bold;
      color: @title-color;
    }

    .machine-item {
      &-label {
        position: relative;
        margin-bottom: 8px;
        font-size: 12px;
        font-weight: bold;
        line-height: 20px;
        color: @title-color;

        &::after {
          position: absolute;
          width: 14px;
          font-weight: normal;
          color: @danger-color;
          text-align: center;
          content: '*';
        }
      }

      &-content {
        position: relative;

        &::before {
          position: absolute;
          top: 0;
          left: 20px;
          width: 1px;
          height: 100%;
          background-color: #dcdee5;
          content: '';
        }
      }

      .spec-form-item {
        position: relative;
        margin-bottom: 16px;
        margin-left: 56px;

        &::before {
          position: absolute;
          top: 50%;
          left: -35px;
          width: 35px;
          height: 1px;
          line-height: 22px;
          background-color: #dcdee5;
          content: '';
        }

        &::after {
          position: absolute;
          bottom: -18px;
          left: -56px;
          width: 42px;
          line-height: 22px;
          color: @primary-color;
          text-align: center;
          background-color: #e1ecff;
          content: 'AND';
        }

        &:first-child {
          &::before {
            top: 0;
            left: -36px;
            width: 36px;
            height: 50%;
            background-color: white;
            border-bottom: 1px solid #dcdee5;
            border-left: 1px solid white;
            content: '';
          }
        }

        &:last-child {
          &::after {
            display: none;
          }

          &::before {
            top: 50%;
            left: -36px;
            width: 36px;
            height: 50%;
            background-color: white;
            border-top: 1px solid #dcdee5;
            border-left: 1px solid white;
            content: '';
          }
        }
      }
    }

    .enable-desc {
      font-size: 12px;
      color: #979ba5;
    }
  }

  .spec-create-footer {
    padding: 11px 40px;
  }
</style>
