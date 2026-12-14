<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<template>
  <div class="resource-pool-range-filter">
    <template
      v-for="(placeholder, index) in [t('下限'), t('上限')]"
      :key="index">
      <span v-if="index === 1">{{ t('至') }}</span>
      <DbInput
        allow-empty-value
        class="resource-pool-range-filter-input"
        :disabled="disabled"
        :min="0"
        :model-value="localValue.split('-')[index] ?? ''"
        :placeholder="placeholder"
        :show-control="false"
        type="number"
        @input="(value: string | number) => handleChange(index, value)" />
    </template>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  interface Props {
    disabled?: boolean;
    value?: string;
  }

  type Emits = (e: 'change', value: string) => void;

  const props = withDefaults(defineProps<Props>(), { disabled: false, value: '' });
  const emits = defineEmits<Emits>();
  const { t } = useI18n();
  const localValue = ref(props.value);

  watch(
    () => props.value,
    (value) => {
      localValue.value = value;
    },
  );

  const handleChange = (index: number, value: string | number) => {
    const bounds = localValue.value.split('-');
    bounds[index] = value === '' ? '' : String(Math.max(0, Number(value)));
    localValue.value = bounds.every((item) => !item) ? '' : `${bounds[0] ?? ''}-${bounds[1] ?? ''}`;
    emits('change', localValue.value);
  };
</script>
<style lang="less" scoped>
  .resource-pool-range-filter {
    display: flex;
    width: 280px;
    padding: 8px 12px;
    box-sizing: border-box;
    align-items: center;
    gap: 8px;

    .resource-pool-range-filter-input {
      flex: 1;
      min-width: 0;
    }

    span {
      flex-shrink: 0;
    }
  }
</style>
