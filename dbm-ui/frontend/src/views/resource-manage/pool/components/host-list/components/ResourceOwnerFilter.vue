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
  <MultCascader
    :key="revision"
    :list="list"
    :value="localValue"
    @change="handleChange">
    <template #label="{ item, label, parentLabel }">
      <template v-if="businessMap[item.value]">
        <span>{{ parentLabel ? `${parentLabel} / ` : '' }}{{ businessMap[item.value].name }}</span>
        <span
          class="ml-4"
          style="color: #979ba5">
          (#{{ businessMap[item.value].bk_biz_id }}{{
            businessMap[item.value].english_name ? `, ${businessMap[item.value].english_name}` : ''
          }})
        </span>
      </template>
      <template v-else>{{ label }}</template>
    </template>
  </MultCascader>
</template>
<script setup lang="ts">
  import { useGlobalBizs } from '@stores';

  import MultCascader, { type IListItem } from '@components/db-table/components/MultCascader.vue';

  interface Props {
    list: IListItem[];
    value?: string;
  }

  type Emits = (e: 'change', value: string) => void;

  const props = withDefaults(defineProps<Props>(), { value: '' });
  const emits = defineEmits<Emits>();
  const globalBizs = useGlobalBizs();
  const localValue = ref(props.value);
  const revision = ref(0);
  const businessMap = computed(() =>
    Object.fromEntries(globalBizs.bizListWithPublic.map((biz) => [`for_biz#${biz.bk_biz_id}`, biz])),
  );

  watch(
    () => props.value,
    (value) => {
      if (value !== localValue.value) {
        localValue.value = value;
        revision.value += 1;
      }
    },
  );

  const handleChange = (value: string) => {
    const previous = localValue.value.split(',');
    const selected = value ? value.split(',') : [];
    const normalized = props.list.flatMap((group) => {
      const values = selected.filter((item) => item.startsWith(`${group.value}#`));
      if (group.value === 'label_names') {
        return values;
      }
      // 业务和 DB 类型保持单选，优先保留新勾选项。
      const latest = values.find((item) => !previous.includes(item)) ?? values[0];
      return latest ? [latest] : [];
    });
    localValue.value = normalized.join(',');
    if (localValue.value !== value) {
      revision.value += 1;
    }
    emits('change', localValue.value);
  };
</script>
