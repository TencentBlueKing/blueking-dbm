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
  <div
    class="resourece-pool-serach-item"
    :style="styles">
    <div class="wrapper">
      <div class="search-item-label">
        {{ config.label }}
        <div
          v-if="name === 'spec_id'"
          class="enable-checkbox">
          <BkCheckbox
            v-model="isEnableSpec"
            class="mr-6" />
          {{ t('仅显示【已启用】') }}
        </div>
      </div>
      <Component
        :is="renderCom"
        ref="handleRef"
        :default-value="model[name]"
        :is-enable-spec="isEnableSpec"
        :model="model"
        :name="name"
        v-bind="{ ...inhertProps, ...listeners }"
        @change="handleChange" />
      <div
        v-if="errorMessage"
        class="search-item-error">
        {{ errorMessage }}
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { ref } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { useListeners, useProps } from '@hooks';

  import fieldConfig from '../field-config';

  import AgentStatus from './components/AgentStatus.vue';
  import BkCloudIds from './components/BkCloudIds.vue';
  import CitySubzones from './components/CitySubzones.vue';
  import Cpu from './components/Cpu.vue';
  import DeviceClass from './components/DeviceClass.vue';
  import Disk from './components/Disk.vue';
  import DiskType from './components/DiskType.vue';
  import ForBiz from './components/ForBiz.vue';
  import Hosts from './components/Hosts.vue';
  import IdleDays from './components/IdleDays.vue';
  import LabelNames from './components/LabelNames.vue';
  import Mem from './components/Mem.vue';
  import MountPoint from './components/MountPoint.vue';
  import OSNames from './components/OSNames.vue';
  import OSType from './components/OSType.vue';
  import ResourceStatus from './components/ResourceStatus.vue';
  import ResourceType from './components/ResourceType.vue';
  import SpecId from './components/SpecId.vue';

  interface Props {
    model: Record<string, any>;
    name: string;
  }
  type Emits = (e: 'change', name: string, value: any) => void;
  interface Expose {
    getValue: () => Promise<boolean>;
    reset: () => void;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const inhertProps = useProps();
  const listeners = useListeners();
  const { t } = useI18n();

  const handleRef = ref();
  const errorMessage = ref('');
  const isEnableSpec = ref(true);

  const comMap = {
    agent_status: AgentStatus,
    bk_cloud_ids: BkCloudIds,
    city: CitySubzones,
    cpu: Cpu,
    device_class: DeviceClass,
    disk: Disk,
    disk_type: DiskType,
    for_biz: ForBiz,
    hosts: Hosts,
    idle_days: IdleDays,
    label_names: LabelNames,
    mem: Mem,
    mount_point: MountPoint,
    os_names: OSNames,
    os_type: OSType,
    resource_type: ResourceType,
    spec_id: SpecId,
    status: ResourceStatus,
  };

  const config = fieldConfig[props.name];

  const styles = {
    flex: config.flex ? config.flex : 1,
  };

  const renderCom = comMap[props.name as keyof typeof comMap];

  const handleChange = (value: any, name?: string) => {
    errorMessage.value = '';
    emits('change', name || props.name, value);
  };

  defineExpose<Expose>({
    getValue() {
      if (!config.validator) {
        return Promise.resolve(true);
      }
      const result = config.validator(props.model[props.name]);
      if (_.isString(result)) {
        errorMessage.value = result;
        return Promise.reject(false);
      }

      errorMessage.value = '';
      return Promise.resolve(true);
    },
    reset() {
      handleRef.value.reset?.();
    },
  });
</script>
<style lang="less">
  .resourece-pool-serach-item {
    display: inline-block;
    min-width: 0;

    .dbm-select {
      &.is-selected-all {
        .dbm-tag-close {
          display: none !important;
        }
      }
    }

    .wrapper {
      position: relative;
      padding: 0 6px;
    }

    .search-item-label {
      display: flex;
      align-items: flex-start;
      margin-bottom: 6px;
      font-size: 12px;
      line-height: 20px;
      color: #63656e;

      .enable-checkbox {
        display: flex;
        margin-left: 8px;
        font-size: 12px;
        color: #4d4f56;
        align-items: center;
      }
    }

    .search-item-error {
      position: absolute;
      // right: 0;
      bottom: -16px;
      // left: 20px;
      left: 6px;
      font-size: 12px;
      color: #ea3636;
    }
  }

  .resourece-pool-serach-item-action {
    display: flex;
    flex: 1;

    .action-item {
      flex: 1;
      text-align: center;
      cursor: pointer;

      & ~ .action-item {
        border-left: 1px solid #dcdee5;
      }
    }
  }
</style>
