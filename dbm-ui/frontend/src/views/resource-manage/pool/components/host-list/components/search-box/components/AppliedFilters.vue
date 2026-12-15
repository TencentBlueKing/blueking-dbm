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
  <div
    v-if="items.length"
    ref="rootRef"
    class="resource-pool-applied-filters">
    <span ref="labelRef">{{ t('搜索项：') }}</span>
    <div class="resource-pool-applied-values">
      <BkPopover
        v-for="item in items.slice(0, visibleCount)"
        :key="item.key"
        placement="bottom-start"
        theme="light"
        trigger="hover">
        <span
          class="resource-pool-applied-tag"
          @click="!loading && emits('edit', item.key)">
          <span class="resource-pool-applied-text">{{ item.text }}</span>
          <DbIcon
            class="resource-pool-applied-remove"
            type="close"
            @click.stop="emits('remove', item.key)" />
        </span>
        <template #content>
          <div class="resource-pool-applied-full-text">{{ item.text }}</div>
        </template>
      </BkPopover>
    </div>
    <BkPopover
      v-if="visibleCount < items.length"
      placement="bottom-end"
      theme="light"
      trigger="click">
      <BkButton
        :disabled="loading"
        text
        theme="primary">
        +{{ items.length - visibleCount }}
      </BkButton>
      <template #content>
        <div class="resource-pool-applied-overflow">
          <span
            v-for="item in items.slice(visibleCount)"
            :key="item.key"
            class="resource-pool-applied-tag"
            @click="!loading && emits('edit', item.key)">
            <span class="resource-pool-applied-full-text">{{ item.text }}</span>
            <DbIcon
              class="resource-pool-applied-remove"
              type="close"
              @click.stop="emits('remove', item.key)" />
          </span>
        </div>
      </template>
    </BkPopover>
    <BkButton
      ref="clearRef"
      :disabled="loading"
      text
      theme="primary"
      @click="emits('clear')">
      {{ t('清空') }}
    </BkButton>
    <div
      ref="measureRef"
      aria-hidden="true"
      class="resource-pool-applied-measure">
      <span
        v-for="item in items"
        :key="item.key"
        class="resource-pool-applied-tag">
        <span class="resource-pool-applied-text">{{ item.text }}</span>
        <DbIcon
          class="resource-pool-applied-remove"
          type="close" />
      </span>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import { useResizeObserver } from '@vueuse/core';

  interface Props {
    items: { key: string; text: string }[];
    loading: boolean;
  }

  type Emits = ((e: 'edit' | 'remove', key: string) => void) & ((e: 'clear') => void);

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();
  const { t } = useI18n();

  const rootRef = useTemplateRef('rootRef');
  const labelRef = useTemplateRef('labelRef');
  const clearRef = useTemplateRef('clearRef');
  const measureRef = useTemplateRef('measureRef');
  const visibleCount = ref(0);

  // 测量完整标签，按真实可用宽度收进 +N；测量层不参与布局。
  const fitTags = () => {
    if (!rootRef.value || !measureRef.value) {
      return;
    }
    const available =
      rootRef.value.clientWidth - (labelRef.value?.offsetWidth ?? 0) - (clearRef.value?.$el.offsetWidth ?? 0) - 64;
    let width = 0;
    let count = 0;
    for (const tag of Array.from(measureRef.value.children)) {
      width += (tag as HTMLElement).offsetWidth + 8;
      if (width > available) {
        break;
      }
      count += 1;
    }
    visibleCount.value = count;
  };

  useResizeObserver(rootRef, fitTags);
  watch(
    () => props.items,
    () => nextTick(fitTags),
    { immediate: true },
  );
</script>
<style lang="less">
  .resource-pool-applied-filters {
    position: relative;
    display: flex;
    gap: 8px;
    align-items: center;
    height: 32px;
    margin-bottom: 16px;
    font-size: 12px;

    > span,
    > .bk-button {
      flex-shrink: 0;
    }
  }

  .resource-pool-applied-values,
  .resource-pool-applied-measure {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
    overflow: hidden;
  }

  .resource-pool-applied-measure {
    position: absolute;
    pointer-events: none;
    visibility: hidden;
  }

  .resource-pool-applied-tag {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    flex-shrink: 0;
    padding: 2px 6px;
    color: #63656e;
    cursor: pointer;
    background: #f0f1f5;
    border-radius: 2px;
  }

  .resource-pool-applied-text {
    max-width: 300px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .resource-pool-applied-remove {
    flex-shrink: 0;
    font-size: 14px;
    cursor: pointer;
  }

  .resource-pool-applied-full-text {
    max-width: 480px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }

  .resource-pool-applied-overflow {
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-height: 360px;
    overflow: auto;
  }
</style>
