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
    <component
      :is="isOwnerFilter ? Popup : bkPopover"
      v-bind="popoverProps">
      <button
        ref="triggerRef"
        :aria-label="title"
        class="resource-pool-filter-header-button"
        :class="{ 'is-active': fields.some((field) => !!applied[field]) }"
        :disabled="loading || isSubmitting"
        type="button"
        @click.stop="handleOpen">
        <DbIcon type="funnel" />
      </button>
      <template #content>
        <div
          v-if="isShow"
          ref="panelRef"
          :class="isOwnerFilter ? 't-table__filter-pop' : 'resource-pool-filter-header-panel'"
          @keydown="handleKeydown">
          <div
            v-if="isOwnerFilter"
            class="t-table__filter-pop-content">
            <div class="t-table__filter-pop-content-inner">
              <MultCascader
                :key="ownerRevision"
                :inert="isSubmitting"
                :list="ownerList"
                :value="ownerValue"
                @change="handleOwnerChange" />
            </div>
          </div>
          <DbInput
            v-else-if="activeField === 'hosts'"
            v-model="hosts"
            clearable
            :disabled="isSubmitting"
            :placeholder="t('请输入 IP，支持批量粘贴')"
            :resize="false"
            :rows="3"
            type="textarea" />
          <FieldInput
            v-else-if="context"
            :key="activeField"
            v-model="draft"
            v-model:enable-spec="enableSpec"
            v-bind="context"
            :inert="isSubmitting"
            :only-field="activeField" />
          <div :class="isOwnerFilter ? 't-table__filter--bottom-buttons' : 'resource-pool-filter-header-actions'">
            <template v-if="isOwnerFilter">
              <Button
                :disabled="isSubmitting"
                size="small"
                variant="text"
                @click="handleResetOwner">
                {{ t('重置') }}
              </Button>
              <Button
                :loading="isSubmitting"
                size="small"
                theme="primary"
                @click="handleSubmit">
                {{ t('确定') }}
              </Button>
            </template>
            <template v-else>
              <BkButton
                :loading="isSubmitting"
                size="small"
                theme="primary"
                @click="handleSubmit">
                {{ t('查询') }}
              </BkButton>
              <BkButton
                :disabled="isSubmitting"
                size="small"
                @click="handleClear">
                {{ t('清空') }}
              </BkButton>
              <BkButton
                :disabled="isSubmitting"
                size="small"
                @click="isShow = false">
                {{ t('取消') }}
              </BkButton>
            </template>
          </div>
        </div>
      </template>
    </component>
  </span>
</template>
<script setup lang="ts">
  import { Button, Popup } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';

  import { useGlobalBizs } from '@stores';

  import { readResourceDbTypes, specialOptionLabelMap, SpecialOptions } from '@common/const';

  import MultCascader, { type IListItem } from '@components/db-table/components/MultCascader.vue';

  import { onClickOutside } from '@vueuse/core';

  import FieldInput from './search-box/components/field-input/Index.vue';
  import fieldLabels from './search-box/components/field-labels';
  import { parseIps, type SearchParams } from './search-box/search';

  interface Props {
    applied: SearchParams;
    fields: string[];
    getContext: () =>
      Pick<InstanceType<typeof FieldInput>['$props'], 'cities' | 'inventory' | 'isBusiness' | 'subzones'> | undefined;
    loading: boolean;
    search: (params: SearchParams) => Promise<boolean>;
    title: string;
  }

  const props = defineProps<Props>();
  const { t } = useI18n();
  const isShow = ref(false);
  const isSubmitting = ref(false);
  const draft = ref<SearchParams>({});
  const hosts = ref('');
  const activeField = ref('');
  const enableSpec = ref(true);
  const isOwnerFilter = computed(() => props.fields.length > 1);
  const bkPopover = resolveComponent('BkPopover');
  const popoverProps = computed(() => isOwnerFilter.value
    ? {
        overlayClassName: 't-table__filter-pop',
        placement: 'bottom-left' as const,
        showArrow: true,
        trigger: 'click' as const,
        visible: isShow.value,
      }
    : {
        disableOutsideClick: true,
        isShow: isShow.value,
        placement: 'bottom-start',
        theme: 'light',
        trigger: 'manual',
        width: 360,
      });
  const context = computed(() => props.getContext());
  const triggerRef = useTemplateRef('triggerRef');
  const panelRef = useTemplateRef('panelRef');
  const globalBizs = useGlobalBizs();
  const ownerOptionMap = computed<Record<string, { label: string; value: string }[]>>(() => ({
    for_biz: globalBizs.bizListWithPublic
      .filter((biz) => biz.status === 'managed')
      .map((biz) => ({ label: `${biz.name} (#${biz.bk_biz_id})`, value: String(biz.bk_biz_id) })),
    label_names: [
      ...new Set(
        (context.value?.inventory ?? []).flatMap((host) =>
          Array.isArray(host.labels) ? host.labels.map((label) => label.name) : [],
        ),
      ),
    ].map((name) => ({ label: name, value: name })),
    resource_type: [
      ...readResourceDbTypes,
      { label: specialOptionLabelMap[SpecialOptions.PUBLIC], value: SpecialOptions.PUBLIC },
    ],
  }));
  const ownerRevision = ref(0);
  const ownerList = computed<IListItem[]>(() =>
    props.fields.map((field) => {
      const items = new Map((ownerOptionMap.value[field] ?? []).map((item) => [item.value, item]));
      // 老收藏或下钻值不在库存候选里时，仍保留已选项。
      (draft.value[field]?.split(',') ?? []).forEach((value) => {
        if (!items.has(value)) {
          items.set(value, { label: value, value });
        }
      });
      return {
        children: [...items.values()].map((item) => ({ ...item, value: `${field}#${item.value}` })),
        label: fieldLabels[field],
        value: field,
      };
    }),
  );
  const ownerValue = computed(() =>
    props.fields
      .flatMap((field) => (draft.value[field]?.split(',') ?? []).map((value) => `${field}#${value}`))
      .join(','),
  );

  const handleOwnerChange = (value: string) => {
    const encodedValues = value ? value.split(',') : [];
    const valuesByField = new Map<string, string[]>();
    encodedValues.forEach((item) => {
      const separator = item.indexOf('#');
      const field = item.slice(0, separator);
      const values = valuesByField.get(field) ?? [];
      values.push(item.slice(separator + 1));
      valuesByField.set(field, values);
    });
    const params = { ...draft.value };
    props.fields.forEach((field) => {
      const values = valuesByField.get(field) ?? [];
      // 业务和 DB 类型保持单选，优先保留新勾选值；标签支持多选。
      const selected =
        field === 'label_names' ? values.join(',') : (values.find((item) => item !== draft.value[field]) ?? values[0]);
      if (selected) {
        params[field] = selected;
      } else {
        delete params[field];
      }
    });
    if (params.resource_type !== draft.value.resource_type) {
      delete params.spec_id;
      delete params.spec_machine_type;
    }
    draft.value = params;
    const selectedValues = ownerValue.value ? ownerValue.value.split(',') : [];
    const encodedValueSet = new Set(encodedValues);
    // 公共面板跳过自身 change 的回写，单选归一后重建以同步勾选态。
    if (selectedValues.length !== encodedValues.length || selectedValues.some((item) => !encodedValueSet.has(item))) {
      ownerRevision.value += 1;
    }
  };

  const handleResetOwner = () => {
    const params = { ...draft.value };
    props.fields.forEach((field) => delete params[field]);
    if (draft.value.resource_type) {
      delete params.spec_id;
      delete params.spec_machine_type;
    }
    draft.value = params;
  };

  const handleKeydown = (event: KeyboardEvent) => {
    if (isOwnerFilter.value && event.ctrlKey && event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      event.stopPropagation();
      if (!isSubmitting.value && !props.loading) {
        handleSubmit();
      }
    }
  };

  onClickOutside(
    panelRef,
    () => {
      if (!isSubmitting.value) {
        isShow.value = false;
      }
    },
    { ignore: [triggerRef, '.dbm-select-popover', '.bk-app-select-menu'] },
  );

  const handleOpen = () => {
    if (isShow.value) {
      isShow.value = false;
      return;
    }
    draft.value = { ...props.applied };
    hosts.value = parseIps(props.applied.hosts ?? '').join('\n');
    activeField.value = props.fields.find((field) => props.applied[field]) ?? props.fields[0];
    isShow.value = true;
  };

  const handleSubmit = async () => {
    if (isSubmitting.value || props.loading) {
      return;
    }
    isSubmitting.value = true;
    try {
      if (await props.search({ ...draft.value, hosts: parseIps(hosts.value).join(',') })) {
        isShow.value = false;
      }
    } finally {
      isSubmitting.value = false;
    }
  };

  const handleClear = () => {
    const value = { ...draft.value };
    delete value[activeField.value];
    if (activeField.value === 'hosts') {
      hosts.value = '';
    } else if (activeField.value === 'city') {
      delete value.subzone_ids;
    } else if (activeField.value === 'resource_type') {
      delete value.spec_id;
      delete value.spec_machine_type;
    }
    draft.value = value;
  };

  onDeactivated(() => {
    isShow.value = false;
  });
</script>
<style lang="less" scoped>
  .resource-pool-filter-header {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    white-space: nowrap;
  }

  .resource-pool-filter-header-panel {
    padding: 8px;
    font-size: 12px;
    font-weight: normal;
    text-align: left;
    white-space: normal;
  }

  .resource-pool-filter-header-actions {
    display: flex;
    gap: 8px;
    margin-top: 16px;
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
