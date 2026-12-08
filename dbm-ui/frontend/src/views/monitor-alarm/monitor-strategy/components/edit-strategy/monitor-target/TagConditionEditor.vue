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
  <DbForm
    ref="formRef"
    class="tag-condition-editor"
    form-type="vertical"
    :model="formModel">
    <DbFormItem
      ref="keyFormItemRef"
      :label="t('标签键')"
      property="tagKey"
      required
      :rules="keyRules">
      <DbSelect
        v-model="selectedKey"
        :clearable="false"
        filterable
        :placeholder="t('请选择标签键')"
        @change="handleKeyChange">
        <DbOption
          v-if="invalidSavedKey"
          disabled
          :label="`${invalidSavedKey}（${t('已失效')}）`"
          :value="invalidSavedKey" />
        <DbOption
          v-for="key in validKeyList"
          :key="key"
          :label="key"
          :value="key" />
      </DbSelect>
    </DbFormItem>
    <DbFormItem
      ref="valueFormItemRef"
      :label="t('标签值')"
      property="tagValues"
      required
      :rules="valueRules">
      <DbSelect
        v-model="selectedValues"
        :all-option-id="TAG_ANY_VALUE"
        :all-option-text="t('任意值')"
        :disabled="!selectedKey || isKeyInvalid"
        filterable
        multiple
        multiple-mode="tag"
        :placeholder="t('请选择标签值')"
        :show-all="!!selectedKey && !isKeyInvalid"
        show-select-all
        @change="handleValueChange">
        <template #tag="{ selected }">
          <DbTag
            v-for="item in selected"
            :key="item.value ?? item"
            v-bk-tooltips="{
              disabled: !invalidValues.includes(item.value ?? item),
              content: invalidMessage,
            }"
            :class="{ 'invalid-tag': invalidValues.includes(item.value ?? item) }"
            :closable="!isKeyInvalid"
            @close="() => handleRemoveValue(item.value ?? item)">
            {{ item.value === TAG_ANY_VALUE ? t('任意值') : (item.label ?? item.value ?? item) }}
          </DbTag>
        </template>
        <DbOption
          v-for="value in valueOptions"
          :key="value"
          :disabled="invalidValues.includes(value)"
          :label="value"
          :value="value" />
        <DbOption
          v-for="value in invalidValues"
          :key="`invalid-${value}`"
          disabled
          :label="value"
          :value="value" />
      </DbSelect>
    </DbFormItem>
    <BkAlert
      v-if="props.isKafka"
      class="mt-8"
      theme="warning"
      :title="t('命中集群下的全部 Topic、消费组均适用')" />
  </DbForm>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import type MonitorPolicyModel from '@services/model/monitor/monitor-policy';
  import { TAG_ANY_VALUE } from '@services/model/ticket-flow-describe/TicketFlowDescribe';
  import { listTag } from '@services/source/tag';

  import { useGlobalBizs } from '@stores';

  type MonitorTagCondition = MonitorPolicyModel['tag_conditions'][number];
  type MonitorTagConditionStatus = NonNullable<MonitorPolicyModel['tag_condition_status']>;

  interface Props {
    isKafka?: boolean;
    tagConditions?: MonitorTagCondition[];
    tagStatus?: MonitorTagConditionStatus;
  }

  type Emits = (e: 'change') => void;

  interface Exposes {
    clearValidate: () => void;
    getValue: () => Promise<MonitorTagCondition[]>;
    markInvalidValues: (values: string[]) => void;
    reset: () => void;
  }

  interface ValidateRef {
    clearValidate?: () => void;
    validate: () => Promise<unknown>;
  }

  const props = withDefaults(defineProps<Props>(), {
    isKafka: false,
    tagConditions: () => [],
    tagStatus: undefined,
  });
  const emits = defineEmits<Emits>();

  const { t } = useI18n();
  const { currentBizId } = useGlobalBizs();

  const keyValueMap = ref<Record<string, string[]>>({});
  const { loading: isLoading } = useRequest(listTag, {
    defaultParams: [
      {
        bk_biz_ids: `${currentBizId}`,
        limit: -1,
        offset: 0,
        ordering: 'key',
        type: 'cluster',
      },
    ],
    onSuccess(data) {
      const map: Record<string, string[]> = {};
      data.results.forEach((item) => {
        if (!map[item.key]) {
          map[item.key] = [];
        }
        if (!map[item.key].includes(item.value)) {
          map[item.key].push(item.value);
        }
      });
      keyValueMap.value = Object.fromEntries(
        Object.keys(map)
          .sort((a, b) => a.localeCompare(b, 'zh-Hans-CN', { numeric: true }))
          .map((key) => [key, map[key]]),
      );
    },
  });

  const formRef = ref<ValidateRef>();
  const keyFormItemRef = ref<ValidateRef>();
  const valueFormItemRef = ref<ValidateRef>();

  const selectedKey = ref('');
  const selectedValues = ref<string[]>([]);
  const markedInvalidValues = ref<string[]>([]);

  const formModel = computed(() => ({
    tagKey: selectedKey.value,
    tagValues: selectedValues.value,
  }));

  const savedCondition = computed(() => props.tagConditions[0]);
  const savedKey = computed(() => savedCondition.value?.key ?? '');
  const savedValues = computed<string[]>(() => {
    if (savedCondition.value?.match_type === 'exists') {
      return [TAG_ANY_VALUE];
    }
    return savedCondition.value?.values ?? [];
  });
  const savedConcreteValues = computed(() => savedValues.value.filter((value) => value !== TAG_ANY_VALUE));

  const validKeyList = computed(() => Object.keys(keyValueMap.value));

  const isSavedKey = computed(() => !!selectedKey.value && selectedKey.value === savedKey.value);

  const invalidValues = computed<string[]>(() => {
    if (!isSavedKey.value) {
      return [];
    }
    return Array.from(new Set([...(props.tagStatus?.invalid_values ?? []), ...markedInvalidValues.value]));
  });

  const isKeyInvalid = computed(() => {
    if (!isSavedKey.value || props.tagStatus?.status !== 'invalid' || isLoading.value) {
      return false;
    }
    if (!Object.prototype.hasOwnProperty.call(keyValueMap.value, savedKey.value)) {
      return true;
    }
    return savedConcreteValues.value.length === 0;
  });

  const invalidSavedKey = computed(() => (isKeyInvalid.value ? savedKey.value : ''));

  const selectedInvalidValues = computed(() =>
    invalidValues.value.filter((value) => selectedValues.value.includes(value)),
  );
  const selectedConcreteValues = computed(() => selectedValues.value.filter((value) => value !== TAG_ANY_VALUE));

  const invalidMessage = computed(() => {
    if (isKeyInvalid.value) {
      return t('该标签已被删除');
    }
    if (selectedInvalidValues.value.length === 0) {
      return '';
    }
    if (
      selectedConcreteValues.value.length > 0 &&
      selectedInvalidValues.value.length >= selectedConcreteValues.value.length
    ) {
      return t('标签值均已被删除');
    }
    return t('部分标签值已被删除');
  });

  const valueOptions = computed(() =>
    (keyValueMap.value[selectedKey.value] ?? []).filter((value) => !invalidValues.value.includes(value)),
  );

  const keyRules = [
    {
      trigger: 'change',
      validator: () => (isKeyInvalid.value ? invalidMessage.value : true),
    },
  ];

  const valueRules = [
    {
      trigger: 'change',
      validator: () => {
        if (!selectedKey.value || selectedValues.value.length === 0) {
          return true;
        }
        return invalidMessage.value || true;
      },
    },
  ];

  const handleKeyChange = () => {
    markedInvalidValues.value = [];
    selectedValues.value = [];
    emits('change');
    nextTick(() => valueFormItemRef.value?.clearValidate?.());
  };

  const handleRemoveValue = (value: string) => {
    selectedValues.value = selectedValues.value.filter((item) => item !== value);
    emits('change');
    nextTick(() => valueFormItemRef.value?.validate?.());
  };

  const handleValueChange = () => {
    markedInvalidValues.value = [];
    if (selectedValues.value.includes(TAG_ANY_VALUE)) {
      selectedValues.value = [TAG_ANY_VALUE];
    } else {
      selectedValues.value = selectedValues.value.filter(
        (value) => value !== TAG_ANY_VALUE && !invalidValues.value.includes(value),
      );
    }
    emits('change');
    nextTick(() => valueFormItemRef.value?.validate?.());
  };

  const reset = () => {
    selectedKey.value = savedKey.value;
    selectedValues.value = [...savedValues.value];
    markedInvalidValues.value = [];
    formRef.value?.clearValidate?.();
    keyFormItemRef.value?.clearValidate?.();
    valueFormItemRef.value?.clearValidate?.();
  };

  watch(
    () => props.tagConditions,
    () => reset(),
    { deep: true, immediate: true },
  );

  defineExpose<Exposes>({
    clearValidate: () => {
      formRef.value?.clearValidate?.();
      keyFormItemRef.value?.clearValidate?.();
      valueFormItemRef.value?.clearValidate?.();
    },
    async getValue() {
      await formRef.value?.validate();
      const isAnyValue = selectedValues.value.includes(TAG_ANY_VALUE);
      return [
        {
          key: selectedKey.value,
          match_type: isAnyValue ? 'exists' : selectedValues.value.length > 1 ? 'in' : 'eq',
          values: isAnyValue ? [] : [...selectedValues.value],
        },
      ];
    },
    markInvalidValues: (values: string[]) => {
      markedInvalidValues.value = Array.from(new Set(values));
      nextTick(() => valueFormItemRef.value?.validate?.());
    },
    reset,
  });
</script>

<style lang="less" scoped>
  .tag-condition-editor {
    padding: 16px;
    background: #f5f7fa;

    .invalid-tag {
      color: #c4c6cc;
      text-decoration: line-through;
    }
  }
</style>
