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
    ref="rootRef"
    class="resource-pool-search-fields">
    <div class="resource-pool-search-grid">
      <div
        v-for="field in basicFields"
        :key="field"
        class="resource-pool-search-field"
        :class="{ 'resource-pool-search-wide': field === 'spec_id' || (field === 'resource_type' && isBusiness) }"
        :data-search-field="field"
        tabindex="-1">
        <template v-if="field === 'spec_id'">
          <div class="resource-pool-search-label">
            <span>{{ fieldLabels[field] }}</span>
            <BkCheckbox
              :model-value="enableSpec"
              @change="(value: boolean) => emits('update:enableSpec', value)">
              {{ t('仅显示【已启用】') }}
            </BkCheckbox>
          </div>
          <div class="resource-pool-search-grid">
            <DbSelect
              clearable
              :disabled="!specDbType || specDbType === 'PUBLIC'"
              filterable
              :model-value="modelValue.spec_machine_type ?? ''"
              :placeholder="t('请选择规格类型')"
              @change="(value: unknown) => handleChange('spec_machine_type', value)">
              <DbOption
                v-for="item in machineList"
                :key="item.value"
                :label="item.label"
                :value="item.value" />
            </DbSelect>
            <DbSelect
              clearable
              :disabled="!modelValue.spec_machine_type"
              filterable
              :loading="isSpecLoading"
              :model-value="modelValue.spec_id ?? ''"
              :placeholder="t('请选择匹配规格')"
              @change="(value: unknown) => handleChange('spec_id', value)">
              <DbOption
                v-for="item in specOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value" />
            </DbSelect>
          </div>
        </template>
        <template v-else>
          <div class="resource-pool-search-label">{{ fieldLabels[field] }}</div>
          <DbAppSelect
            v-if="field === 'for_biz'"
            class="resource-pool-search-biz-select"
            clearable
            :list="globalBizs.bizs"
            :min-width="0"
            :model-value="selectedBiz"
            tabindex="-1"
            @change="handleBizChange" />
          <DbSelect
            v-else-if="field === 'idle_days'"
            clearable
            :model-value="modelValue.idle_days ? Number(modelValue.idle_days) : undefined"
            :placeholder="t('请选择闲置时长')"
            @change="(value: number | '') => handleChange(field, value)">
            <DbOption
              v-for="value in [30, 60, 90, 180]"
              :key="value"
              :label="t('大于 n 天', { n: value })"
              :value="value" />
          </DbSelect>
          <DbSelect
            v-else
            clearable
            collapse-tags
            :disabled="isFieldDisabled(field)"
            filterable
            :model-value="
              multipleFields.includes(field) ? (modelValue[field]?.split(',') ?? []) : (modelValue[field] ?? '')
            "
            :multiple="multipleFields.includes(field)"
            multiple-mode="tag"
            @change="(value: unknown) => handleChange(field, value)">
            <DbOption
              v-for="item in options[field]"
              :key="item.value"
              :label="item.label"
              :value="item.value" />
          </DbSelect>
        </template>
      </div>
    </div>
    <BkButton
      v-if="!isShowMore"
      class="resource-pool-search-more"
      text
      theme="primary"
      @click="isShowMore = true">
      {{ t('更多条件') }}
      <DbIcon type="down-big" />
    </BkButton>
    <div
      v-if="isShowMore"
      class="resource-pool-search-grid resource-pool-search-more-fields">
      <div
        v-for="field in moreFields"
        :key="field"
        class="resource-pool-search-field"
        :data-search-field="field"
        tabindex="-1">
        <div class="resource-pool-search-label">{{ fieldLabels[field] }}</div>
        <div
          v-if="rangeFields.includes(field)"
          class="resource-pool-search-range">
          <DbInput
            allow-empty-value
            :disabled="Boolean(modelValue.spec_id)"
            :min="0"
            :model-value="modelValue[field]?.split('-')[0] ?? ''"
            :placeholder="t('下限')"
            :show-control="false"
            type="number"
            @input="(value: string | number) => handleRangeChange(field, 0, value)" />
          <span>{{ t('至') }}</span>
          <DbInput
            allow-empty-value
            :disabled="Boolean(modelValue.spec_id)"
            :min="0"
            :model-value="modelValue[field]?.split('-')[1] ?? ''"
            :placeholder="t('上限')"
            :show-control="false"
            type="number"
            @input="(value: string | number) => handleRangeChange(field, 1, value)" />
        </div>
        <DbSelect
          v-else
          clearable
          collapse-tags
          filterable
          :model-value="
            multipleFields.includes(field) ? (modelValue[field]?.split(',') ?? []) : (modelValue[field] ?? '')
          "
          :multiple="multipleFields.includes(field)"
          multiple-mode="tag"
          @change="(value: unknown) => handleChange(field, value)">
          <DbOption
            v-for="item in options[field]"
            :key="item.value"
            :label="item.label"
            :value="item.value" />
        </DbSelect>
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import DbResourceModel from '@services/model/db-resource/DbResource';
  import type ResourceSpecModel from '@services/model/resource-spec/resourceSpec';
  import { getBizs } from '@services/source/cmdb';
  import { getResourceSpec, getResourceSpecList } from '@services/source/dbresourceSpec';
  import type {
    getCommonCities,
    getInfrasCloudRegions,
    getInfrasCloudZones,
    getInfrasSubzonesByCity,
  } from '@services/source/infras';

  import { useGlobalBizs } from '@stores';

  import {
    type ClusterTypes,
    DBTypeInfos,
    DBTypes,
    getCloudRegionNameDisplay,
    getCloudZoneName,
    readResourceDbTypes,
    specialOptionLabelMap,
    SpecialOptions,
  } from '@common/const';

  import DbAppSelect from '@components/db-app-select/Index.vue';

  import { checkDbEnabled } from '@utils';

  import { moreFields, type SearchParams } from '../../search';
  import fieldLabels from '../field-labels';

  interface Props {
    cities?: ServiceReturnType<typeof getCommonCities>;
    cloudZones: ServiceReturnType<typeof getInfrasCloudZones>;
    enableSpec: boolean;
    inventory: DbResourceModel[];
    isBusiness: boolean;
    modelValue: SearchParams;
    regions: ServiceReturnType<typeof getInfrasCloudRegions>;
    subzones: ServiceReturnType<typeof getInfrasSubzonesByCity>;
  }

  type Emits = ((e: 'update:modelValue', params: SearchParams) => void) &
    ((e: 'update:enableSpec', value: boolean) => void);
  type Option = { label: string; value: string };

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();
  const { t } = useI18n();
  const globalBizs = useGlobalBizs();
  const rootRef = useTemplateRef('rootRef');

  const rangeFields = ['cpu', 'mem', 'disk'];
  const multipleFields = ['status', 'subzone_ids', 'label_names', 'bk_cloud_ids'];
  const basicFields = computed(() => [
    ...(!props.isBusiness ? ['for_biz'] : []),
    'resource_type',
    'spec_id',
    'status',
    'idle_days',
    'bk_cloud_region',
    'bk_cloud_zone',
    'subzone_ids',
    'device_class',
  ]);
  // 地域 → 可用区 → 园区 逐级递进，前一级未选时后一级禁用
  const isFieldDisabled = (field: string) => {
    if (field === 'bk_cloud_zone') {
      return !props.modelValue.bk_cloud_region;
    }
    if (field === 'subzone_ids') {
      return !props.modelValue.bk_cloud_zone;
    }
    return false;
  };
  const isShowMore = ref(moreFields.some((key) => props.modelValue[key] !== undefined));
  const specDetail = shallowRef<ResourceSpecModel>();
  const inferredDbType = ref('');
  const specList = shallowRef<ResourceSpecModel[]>([]);
  const isSpecLoading = ref(false);
  const specDbType = computed(() => props.modelValue.resource_type || inferredDbType.value);
  const machineList = computed(() => DBTypeInfos[specDbType.value as DBTypes]?.machineList ?? []);
  const selectedBiz = computed(() => globalBizs.bizIdMap.get(Number(props.modelValue.for_biz)));

  const specOptions = computed(() => {
    const items = specList.value.map((item) => ({ label: item.spec_name, value: String(item.spec_id) }));
    if (specDetail.value && !items.some((item) => item.value === props.modelValue.spec_id)) {
      items.push({ label: specDetail.value.spec_name, value: String(specDetail.value.spec_id) });
    }
    return items;
  });

  // 库存候选只在库存变化时重算，编辑条件不重复扫描主机列表。
  const inventoryOptions = computed<Record<string, Option[]>>(() => {
    return {
      bk_cloud_ids: props.inventory.map((host) => ({
        label: host.bk_cloud_name || String(host.bk_cloud_id),
        value: String(host.bk_cloud_id),
      })),
      resource_type: [
        ...readResourceDbTypes,
        { label: specialOptionLabelMap[SpecialOptions.PUBLIC], value: SpecialOptions.PUBLIC },
      ],
      ...Object.fromEntries(
        ['device_class', 'label_names', 'disk_type', 'mount_point', 'os_names', 'os_type'].map((field) => {
          const values = props.inventory.flatMap((host) => {
            if (field === 'disk_type') {
              return Object.values(host.storage_device).map((disk) => disk.disk_type);
            }
            if (field === 'mount_point') {
              return Object.keys(host.storage_device);
            }
            if (field === 'label_names') {
              return Array.isArray(host.labels) ? host.labels.map((label) => label.name) : [];
            }
            const fields: Record<string, string> = {
              device_class: host.device_class,
              os_names: host.os_name,
              os_type: host.os_type,
            };
            return [fields[field] ?? ''];
          });
          return [
            field,
            [...new Set(values)].map((value) => ({
              label: value || specialOptionLabelMap[SpecialOptions.EMPTY],
              value: value || SpecialOptions.EMPTY,
            })),
          ];
        }),
      ),
    };
  });

  const options = computed<Record<string, Option[]>>(() => {
    const fields: Record<string, Option[]> = {
      ...inventoryOptions.value,
      agent_status: [
        { label: t('正常'), value: '1' },
        { label: t('异常'), value: '0' },
      ],
      bk_cloud_region: (props.regions ?? []).map((item) => ({
        label: getCloudRegionNameDisplay(item.bk_cloud_region),
        value: item.bk_cloud_region,
      })),
      bk_cloud_zone: (props.cloudZones ?? [])
        .filter(
          (item) => !props.modelValue.bk_cloud_region || item.bk_cloud_region === props.modelValue.bk_cloud_region,
        )
        .map((item) => ({ label: getCloudZoneName(item.bk_cloud_zone), value: item.bk_cloud_zone })),
      city: [...(props.cities?.common ?? []), ...(props.cities?.internal ?? [])]
        .filter((item) => item.city_code !== 'default')
        .map((item) => ({ label: item.city_name, value: item.city_code })),
      status: Object.entries(DbResourceModel.ResourceStatusDisplayMap).map(([value, label]) => ({ label, value })),
      subzone_ids: props.subzones
        .filter(
          (item) =>
            (!props.modelValue.bk_cloud_region || item.bk_cloud_region === props.modelValue.bk_cloud_region) &&
            (!props.modelValue.bk_cloud_zone || item.bk_cloud_zone === props.modelValue.bk_cloud_zone),
        )
        .map((item) => ({ label: item.bk_sub_zone, value: String(item.bk_sub_zone_id) })),
    };
    return Object.fromEntries(
      Object.entries(fields).map(([field, items]) => {
        const result = new Map(items.map((item) => [item.value, item]));
        if (['city', 'subzone_ids'].includes(field)) {
          result.set(SpecialOptions.EMPTY, {
            label: specialOptionLabelMap[SpecialOptions.EMPTY],
            value: SpecialOptions.EMPTY,
          });
        }
        // 老收藏和下钻值可能已不在库存中，仍保留回填项。
        (props.modelValue[field]?.split(',') ?? []).forEach((value) => {
          if (!result.has(value)) {
            result.set(value, { label: value, value });
          }
        });
        const itemsWithFallback = [...result.values()];
        // DB 类型在回填后过滤，避免旧收藏和下钻值绕过社区版限制，通用始终保留。
        return [
          field,
          field === 'resource_type'
            ? itemsWithFallback.filter(
                (item) => item.value === SpecialOptions.PUBLIC || checkDbEnabled(item.value as DBTypes),
              )
            : itemsWithFallback,
        ];
      }),
    );
  });

  const handleChange = (field: string, value: unknown) => {
    const result = { ...props.modelValue };
    const text = Array.isArray(value) ? value.join(',') : String(value ?? '');
    if (text) {
      result[field] = text;
    } else {
      delete result[field];
    }
    if (field === 'resource_type') {
      inferredDbType.value = '';
      delete result.spec_id;
      delete result.spec_machine_type;
    } else if (field === 'spec_id' && text) {
      // 规格已包含资源范围，沿用现有控件的互斥规则。
      delete result.cpu;
      delete result.mem;
      delete result.disk;
    } else if (field === 'spec_machine_type') {
      delete result.spec_id;
    } else if (field === 'bk_cloud_region') {
      delete result.bk_cloud_zone;
      delete result.subzone_ids;
    } else if (field === 'bk_cloud_zone') {
      delete result.subzone_ids;
    }
    emits('update:modelValue', result);
  };

  const handleBizChange = (value?: ServiceReturnType<typeof getBizs>[number]) => {
    handleChange('for_biz', value?.bk_biz_id);
  };

  const handleRangeChange = (field: string, index: number, value: string | number) => {
    const bounds = props.modelValue[field]?.split('-') ?? ['', ''];
    bounds[index] = value === '' ? '' : String(Math.max(0, Number(value)));
    handleChange(field, bounds.every((item) => item === '') ? '' : bounds.join('-'));
  };

  let detailSeq = 0;
  watch(
    () => props.modelValue.spec_id,
    async (value) => {
      const seq = ++detailSeq;
      specDetail.value = undefined;
      if (!value) {
        return;
      }
      try {
        const data = await getResourceSpec({ spec_id: Number(value) });
        if (seq === detailSeq) {
          specDetail.value = data;
          inferredDbType.value = data.spec_cluster_type;
          if (!props.modelValue.spec_machine_type) {
            emits('update:modelValue', { ...props.modelValue, spec_machine_type: data.spec_machine_type });
          }
        }
      } catch {
        // 请求层显示错误，保留原规格 ID，允许重试查询。
      }
    },
    { immediate: true },
  );

  let specSeq = 0;
  watch(
    [specDbType, () => props.modelValue.spec_machine_type, () => props.enableSpec],
    async ([dbType, machineType]) => {
      const seq = ++specSeq;
      specList.value = [];
      isSpecLoading.value = false;
      if (!dbType || !machineType) {
        return;
      }
      isSpecLoading.value = true;
      try {
        const data = await getResourceSpecList({
          ...(props.isBusiness ? { biz_ids: String(globalBizs.currentBizId) } : {}),
          ...(props.enableSpec ? { enable: true } : {}),
          limit: -1,
          spec_cluster_type: dbType as ClusterTypes,
          spec_machine_type: machineType,
        });
        if (seq === specSeq) {
          specList.value = data.results;
        }
      } catch {
        // 请求层显示错误，不改变编辑中的条件。
      } finally {
        if (seq === specSeq) {
          isSpecLoading.value = false;
        }
      }
    },
    { immediate: true },
  );

  const locateField = async (field: string) => {
    if (moreFields.includes(field)) {
      isShowMore.value = true;
    }
    await nextTick();
    const target = rootRef.value?.querySelector<HTMLElement>(`[data-search-field="${field}"]`);
    if (!target) {
      return;
    }
    target.scrollIntoView({ block: 'center', inline: 'nearest' });
    // 业务选择器没有可见输入框，通过触发器展开菜单。
    const bizSelect = target.querySelector<HTMLElement>('.resource-pool-search-biz-select:not(.is-disabled)');
    if (bizSelect) {
      bizSelect.focus({ preventScroll: true });
      bizSelect.firstElementChild?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return;
    }
    const select = target.querySelector<HTMLElement>('.dbm-select:not(.is-disabled) .dbm-select-trigger');
    if (select) {
      select.click();
      return;
    }
    const input = target.querySelector<HTMLInputElement | HTMLTextAreaElement>(
      'input:not(:disabled), textarea:not(:disabled)',
    );
    (input ?? target).focus({ preventScroll: true });
    if (input && (input instanceof HTMLTextAreaElement || input.type === 'text')) {
      input.setSelectionRange(input.value.length, input.value.length);
    }
  };

  defineExpose({ locateField });
</script>
<style lang="less" scoped>
  .resource-pool-search-fields {
    margin-top: 24px;

    .resource-pool-search-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 24px 16px;
    }

    .resource-pool-search-field {
      min-width: 0;
    }

    :deep(.resource-pool-search-biz-select:focus) {
      border-color: #3a84ff;
      outline: none;
    }

    .resource-pool-search-label {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 8px;
      font-size: 12px;
      color: #63656e;
    }

    .resource-pool-search-wide {
      grid-column: span 2;
    }

    .resource-pool-search-range {
      display: flex;
      align-items: center;
      gap: 8px;
    }

    .resource-pool-search-more,
    .resource-pool-search-more-fields {
      margin-top: 24px;
    }
  }
</style>
