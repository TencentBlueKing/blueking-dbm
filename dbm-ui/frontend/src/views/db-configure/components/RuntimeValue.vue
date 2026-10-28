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
  <Component
    :is="isReadonly ? 'span' : 'button'"
    class="param-runtime-value"
    :class="{
      'param-runtime-value-has-value': hasValues && !isReadonly,
      'param-runtime-value-inconsistent': comparison === 'inconsistent' && !isReadonly,
      'param-runtime-value-readonly': isReadonly,
    }"
    :type="isReadonly ? undefined : 'button'"
    @click="!isReadonly && emit('click')">
    <span
      v-if="isEmptyStringValue"
      class="param-runtime-value-empty">
      {{ t('空字符串') }}
    </span>
    <span
      v-else
      v-bk-tooltips="{
        content: tooltipContent,
        disabled: !tooltipContent,
        extCls: 'param-runtime-value-tooltip',
      }"
      class="param-runtime-value-text"
      @mouseenter="handleMouseEnter">
      {{ displayValue }}
    </span>
    <DbIcon
      v-if="comparison === 'unknown' && hasValues"
      v-bk-tooltips="{ content: conclusion, disabled: !conclusion }"
      class="param-runtime-value-warning"
      type="attention" />
  </Component>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import type { RuntimeConfig } from '@views/db-configure/components/runtime-config';

  interface Props {
    encrypted?: boolean;
    readonly?: boolean;
    runtime?: RuntimeConfig;
  }

  const props = withDefaults(defineProps<Props>(), {
    encrypted: false,
    readonly: false,
    runtime: undefined,
  });

  const emit = defineEmits<(e: 'click') => void>();

  const { t } = useI18n();
  const collator = new Intl.Collator(undefined, { numeric: true });
  const comparison = computed(() => props.runtime?.comparison ?? 'unknown');
  const values = computed(() =>
    [...(props.runtime?.values ?? [])].sort((left, right) => {
      const leftNumber = Number(left);
      const rightNumber = Number(right);
      if (left.trim() && right.trim() && Number.isFinite(leftNumber) && Number.isFinite(rightNumber)) {
        return leftNumber - rightNumber;
      }
      return collator.compare(left, right);
    }),
  );
  const hasValues = computed(() => values.value.length > 0);
  // 运行值为空字符串（合法值）时展示灰字「空字符串」，与获取失败（null）的 '--' 区分
  const isEmptyStringValue = computed(() => values.value.length === 1 && values.value[0] === '');
  // 一致态、以及获取不到运行值时，按只读形态渲染（不可点击、无 hover 态）
  const isReadonly = computed(() => props.readonly || !hasValues.value || comparison.value === 'consistent');
  const visibleValues = computed(() => values.value.map((value) => (props.encrypted ? '******' : value)));
  const displayValue = computed(() => {
    if (!hasValues.value) return '--';
    const text = visibleValues.value.slice(0, 3).join('，');
    return visibleValues.value.length > 3 ? `${text}…（${t('共n种', { n: visibleValues.value.length })}）` : text;
  });
  // 结论文本：不一致 / 表达不同 / 部分实例失败，不超长时直接作为 tooltip
  const conclusion = computed(() => {
    const lines: string[] = [];
    if (comparison.value === 'inconsistent') {
      lines.push(t('与设定值不一致'));
      if (props.runtime?.hasFailedInstances) lines.push(t('部分实例运行值获取失败'));
    } else if (props.runtime?.equivalentExpressions) {
      lines.push(t('表达不同，语义一致'));
    }
    return lines.join('\n');
  });
  const isOverflow = ref(false);
  const handleMouseEnter = (e: MouseEvent) => {
    const el = e.currentTarget as HTMLElement;
    isOverflow.value = el.scrollWidth > el.clientWidth;
  };
  // 超长时 tooltip 展示完整值；不一致时首行为「与设定值不一致」，换行后再展示完整值
  const tooltipContent = computed(() => {
    const fullValue = visibleValues.value.join('，');
    if (isOverflow.value) {
      return conclusion.value ? `${conclusion.value}\n${fullValue}` : fullValue;
    }
    return conclusion.value || (visibleValues.value.length > 1 ? fullValue : '');
  });
</script>

<style lang="less" scoped>
  .param-runtime-value {
    display: inline-flex;
    max-width: 100%;
    padding: 0;
    overflow: hidden;
    font: inherit;
    color: #63656e;
    text-align: left;
    cursor: pointer;
    background: transparent;
    border: none;
    align-items: center;
    gap: 4px;

    .param-runtime-value-text {
      max-width: 300px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .param-runtime-value-empty {
      color: #c4c6cc;
    }

    .param-runtime-value-warning {
      color: #979ba5;
      flex-shrink: 0;
    }
  }

  .param-runtime-value-has-value:hover {
    .param-runtime-value-text {
      text-decoration: underline;
    }

    &:not(.param-runtime-value-inconsistent) {
      color: #3a84ff;
    }
  }

  .param-runtime-value-inconsistent {
    color: #ff9c01;
  }

  .param-runtime-value-readonly {
    cursor: default;
  }
</style>

<style lang="less">
  .param-runtime-value-tooltip {
    max-width: 400px;
    overflow-wrap: break-word;
    white-space: pre-wrap;
  }
</style>
