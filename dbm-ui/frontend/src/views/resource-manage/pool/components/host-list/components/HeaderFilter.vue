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
  <span class="resource-pool-filter-header">
    <span>{{ title }}</span>
    <BkPopover
      v-if="fields.length > 1"
      placement="bottom-start"
      theme="light"
      trigger="click">
      <button
        :aria-label="title"
        class="resource-pool-filter-header-button"
        :class="{ 'is-active': fields.some((field) => !!applied[field]) }"
        :disabled="loading"
        type="button">
        <DbIcon type="funnel" />
      </button>
      <template #content>
        <div class="resource-pool-filter-header-options">
          <BkButton
            v-for="field in fields"
            :key="field"
            :disabled="loading"
            text
            theme="primary"
            @click="emits('edit', field)">
            {{ fieldLabels[field] }}
          </BkButton>
        </div>
      </template>
    </BkPopover>
    <button
      v-else
      v-bk-tooltips="fieldLabels[fields[0]]"
      :aria-label="fieldLabels[fields[0]]"
      class="resource-pool-filter-header-button"
      :class="{ 'is-active': !!applied[fields[0]] }"
      :disabled="loading"
      type="button"
      @click.stop="emits('edit', fields[0])">
      <DbIcon type="funnel" />
    </button>
  </span>
</template>
<script setup lang="ts">
  import fieldLabels from './search-box/components/field-labels';
  import type { SearchParams } from './search-box/search';

  interface Props {
    applied: SearchParams;
    fields: string[];
    loading: boolean;
    title: string;
  }

  type Emits = (e: 'edit', field: string) => void;

  defineProps<Props>();
  const emits = defineEmits<Emits>();
</script>
<style lang="less" scoped>
  .resource-pool-filter-header {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    white-space: nowrap;
  }

  .resource-pool-filter-header-options {
    display: flex;
    flex-direction: column;
    gap: 8px;
    align-items: flex-start;
  }

  .resource-pool-filter-header-button {
    padding: 0;
    font-size: 14px;
    color: #c4c6cc;
    cursor: pointer;
    background: transparent;
    border: 0;

    &:hover,
    &.is-active {
      color: #3a84ff;
    }

    &:disabled {
      cursor: not-allowed;
    }
  }
</style>
