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
  <span
    v-if="!diffInfo.isZero"
    class="value-diff"
    :class="[diffInfo.isPositive ? 'positive-value' : 'negtive-value']">
    {{ `(${rate}${diffInfo.num}${numUnit})` }}
  </span>
  <span
    v-else
    class="value-diff zero-value">
    {{ t('无变化') }}
  </span>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  interface Props {
    currentValue: number;
    /**
     * 单位
     */
    numUnit?: string;
    /**
     * 是否展示百分数
     */
    showRate?: boolean;
    targetValue: number;
  }

  const props = withDefaults(defineProps<Props>(), {
    numUnit: '',
    showRate: true,
  });

  const { t } = useI18n();

  const diffInfo = computed(() => {
    const { currentValue, showRate, targetValue } = props;

    // 保留两位小数而不是先取整：小数容量差（如 0.4G）取整后会变成 +0，与「有变化」矛盾
    const diff = Number((targetValue - currentValue).toFixed(2));
    let rate = '0';
    if (diff !== 0 && currentValue > 0 && showRate) {
      rate = ((diff / currentValue) * 100).toFixed(2);
    }
    // 无变化
    if (diff === 0) {
      return {
        isPositive: false,
        isZero: true,
        num: 0,
        rate,
      };
    }
    // 负数
    if (diff < 0) {
      return {
        isPositive: false,
        isZero: false,
        num: diff,
        rate,
      };
    }
    // 正数
    return {
      isPositive: true,
      isZero: false,
      num: `+${diff}`,
      rate: `+${rate}`,
    };
  });

  const rate = computed(() => {
    if (props.showRate) {
      return `${diffInfo.value.rate}% ,`;
    }
    return '';
  });
</script>

<style lang="less" scoped>
  .value-diff {
    margin-left: 5px;
    font-size: 12px;
    font-weight: bold;

    &.positive-value {
      color: #ea3636;
    }

    &.negtive-value {
      color: #2dcb56;
    }

    &.zero-value {
      font-weight: normal;
      color: #979ba5;
    }
  }
</style>
