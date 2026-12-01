<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
-->

<template>
  <EditableColumn
    ref="columnRef"
    :append-rules="rules"
    field="keys"
    label="Key"
    :min-width="300"
    required>
    <template #headAppend>
      <BatchFillKeys @change="handleBatchFill" />
    </template>
    <EditableTagInput
      v-model="modelValue"
      allow-create
      clearable
      :placeholder="t('请输入 Key')"
      :split-fn="splitKeys" />
    <template #tips>
      {{ t('Key 支持逗号、分号、空格或换行分隔，通配符按普通字符处理') }}
    </template>
  </EditableColumn>
</template>

<script lang="ts">
  // 只拆分输入分隔符，不修改 Key 内容，也不去重。
  export const splitKeys = (value: string) => value.split(/[,;\s]+/).filter((key) => key.length > 0);
</script>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import BatchFillKeys from '@views/db-manage/redis/key-shard-query/components/BatchFillKeys.vue';

  type Emits = (e: 'batch-edit', keys: string[]) => void;

  const emits = defineEmits<Emits>();
  const modelValue = defineModel<string[]>({ required: true });

  const { t } = useI18n();
  const columnRef = useTemplateRef('columnRef');

  const rules = [
    {
      message: t('单个 Key 最长 4096 个字符'),
      trigger: 'change',
      validator: (keys: string[]) => keys.every((key) => Array.from(key).length <= 4096),
    },
  ];

  const handleBatchFill = (keys: string[]) => {
    emits('batch-edit', keys);
  };

  watch(modelValue, () => {
    columnRef.value?.validate().catch(() => {});
  });
</script>
