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
  <div class="resource-pool-search-box">
    <div class="action-box mb-16">
      <slot name="actions" />
      <div class="resource-pool-quick-search">
        <div class="resource-pool-quick-input">
          <div
            class="resource-pool-quick-input-panel"
            :class="{ 'is-focused': isIpFocused, 'has-summary': !isIpFocused && !!ipValue }">
            <DbInput
              ref="quickInputRef"
              v-model="ipValue"
              :autosize="isIpFocused"
              clearable
              :disabled="isQuerying"
              :placeholder="t('请输入 IP 地址，逗号 / 空格 / 换行分隔，Shift+Enter 换行，Enter 搜索')"
              :resize="false"
              :rows="1"
              type="textarea"
              @blur="handleIpBlur"
              @clear="handleQuickSearch"
              @focus="handleIpFocus"
              @keydown="handleKeydown" />
            <div
              v-if="!isIpFocused && ipValue"
              class="resource-pool-quick-input-summary">
              <span class="resource-pool-quick-input-text">{{ quickIps.join(' | ') }}</span>
              <span v-if="quickIps.length > 1">{{ t('共m个', { m: quickIps.length }) }}</span>
            </div>
            <button
              :aria-label="t('查询')"
              class="resource-pool-quick-input-search"
              :disabled="isQuerying"
              type="button"
              @click="handleIpSearch"
              @mousedown.prevent>
              <Search />
            </button>
            <div
              v-if="isIpFocused && isIpMultiline"
              class="resource-pool-quick-input-tip">
              {{ t('”Shift + Enter“ 换行，按”Enter“完成搜索') }}
            </div>
          </div>
        </div>
        <BkButton
          :disabled="isQuerying"
          @click="handleOpen">
          {{ t('高级搜索') }}
        </BkButton>
      </div>
    </div>
    <div
      v-if="errorMessage && !isShow"
      class="resource-pool-search-error">
      {{ errorMessage }}
    </div>
    <AppliedFilters
      :items="tags"
      :loading="isQuerying"
      @clear="handleClearApplied"
      @edit="handleEditTag"
      @remove="handleRemove" />
    <DbSideslider
      v-model:is-show="isShow"
      :before-close="handleBeforeClose"
      class="resource-pool-advanced-search"
      :show-leave-confirm="false"
      :title="t('高级搜索')"
      :width="640"
      @shown="handleLocateField">
      <div
        ref="advancedSearchContentRef"
        class="resource-pool-advanced-search-content">
        <div class="resource-pool-search-ip-label">IP</div>
        <DbInput
          ref="draftIpRef"
          v-model="draftIps"
          clearable
          :placeholder="t('请输入 IP，支持批量粘贴')"
          :resize="false"
          :rows="3"
          type="textarea" />
        <CollectSearchParams
          ref="favoritesRef"
          class="resource-pool-search-collect"
          :enable-spec="enableSpec"
          :search-params="draftWithIps"
          @change="handleFavorite" />
        <FieldInput
          :key="formKey"
          ref="fieldInputRef"
          v-model="draft"
          v-model:enable-spec="enableSpec"
          :cities="cities"
          :cloud-zones="cloudZones ?? []"
          :inventory="inventory?.results ?? []"
          :is-business="isBusiness"
          :regions="regions ?? []"
          :subzones="subzones ?? []" />
        <div
          v-if="errorMessage"
          class="resource-pool-search-error">
          {{ errorMessage }}
        </div>
      </div>
      <template #footer>
        <BkButton
          class="mr-8"
          :loading="isQuerying"
          style="min-width: 88px"
          theme="primary"
          @click="handleSubmit">
          {{ t('查询') }}
        </BkButton>
        <BkButton
          :disabled="isQuerying"
          style="min-width: 88px"
          @click="handleClearDraft">
          {{ t('清空') }}
        </BkButton>
      </template>
    </DbSideslider>
  </div>
</template>
<script setup lang="ts">
  import { Search } from 'bkui-vue/lib/icon';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import DbResourceModel from '@services/model/db-resource/DbResource';
  import { fetchList } from '@services/source/dbresourceResource';
  import { getResourceSpec } from '@services/source/dbresourceSpec';
  import {
    getCommonCities,
    getInfrasCloudRegions,
    getInfrasCloudZones,
    getInfrasSubzonesByCity,
  } from '@services/source/infras';

  import { useGlobalBizs } from '@stores';

  import {
    DBTypeInfos,
    DBTypes,
    getCloudRegionNameDisplay,
    getCloudZoneName,
    readResourceDbTypes,
    specialOptionLabelMap,
    SpecialOptions,
  } from '@common/const';
  import { ipv4 } from '@common/regex';

  import { useResizeObserver } from '@vueuse/core';

  import AppliedFilters from './components/AppliedFilters.vue';
  import CollectSearchParams from './components/field-input/components/CollectSearchParams.vue';
  import FieldInput from './components/field-input/Index.vue';
  import fieldLabels from './components/field-labels';
  import { normalizeSearch, parseIps, searchFields, type SearchParams } from './search';

  interface Props {
    applied: SearchParams;
    forBiz?: number;
    isBusiness: boolean;
    search: (params: SearchParams) => Promise<void>;
  }

  const props = defineProps<Props>();
  const { t } = useI18n();
  const globalBizs = useGlobalBizs();
  const advancedSearchContentRef = useTemplateRef<HTMLElement>('advancedSearchContentRef');
  const favoritesRef = useTemplateRef('favoritesRef');
  const quickInputRef = useTemplateRef('quickInputRef');
  const draftIpRef = useTemplateRef('draftIpRef');
  const fieldInputRef = useTemplateRef('fieldInputRef');
  const locateField = ref('');
  const isShow = ref(false);
  const isQuerying = ref(false);
  const ipValue = ref(props.applied.hosts ?? '');
  const isIpFocused = ref(false);
  const isIpMultiline = ref(false);
  const quickIps = computed(() => parseIps(ipValue.value));

  const measureIpLines = () => {
    nextTick(() => {
      const textarea = quickInputRef.value?.$el.querySelector('textarea') as HTMLTextAreaElement | null;
      if (!textarea) {
        return;
      }
      const { lineHeight, paddingBottom, paddingTop } = window.getComputedStyle(textarea);
      const singleLineHeight = parseFloat(lineHeight) + parseFloat(paddingTop) + parseFloat(paddingBottom);
      isIpMultiline.value = /[\r\n]/.test(ipValue.value) || textarea.scrollHeight > singleLineHeight + 2;
    });
  };
  watch([ipValue, isIpFocused], measureIpLines, { flush: 'post', immediate: true });
  useResizeObserver(() => quickInputRef.value?.$el, measureIpLines);

  const draftIps = ref('');
  const draft = ref<SearchParams>({});
  const enableSpec = ref(true);
  const appliedEnableSpec = ref(true);
  const errorMessage = ref('');
  const formKey = ref(0);
  const draftWithIps = computed(() => normalizeSearch({ ...draft.value, hosts: draftIps.value }));
  const { data: cities } = useRequest(getCommonCities);
  const { data: regions } = useRequest(getInfrasCloudRegions);
  const { data: cloudZones } = useRequest(getInfrasCloudZones);
  const { data: subzones } = useRequest(getInfrasSubzonesByCity);
  const { data: spec, run: loadSpec } = useRequest(getResourceSpec, { manual: true });
  const { data: inventory, run: loadInventory } = useRequest(fetchList, { manual: true });

  watch(
    () => props.forBiz,
    (value) => {
      loadInventory({
        for_biz: value,
        limit: -1,
        offset: 0,
        status: Object.values(DbResourceModel.ResourceStatus).join(','),
      });
    },
    { immediate: true },
  );

  watch(
    () => props.applied,
    (value) => {
      // 同一批 IP 查询成功时保留输入原文，再次聚焦仍能还原换行和分隔符。
      if (parseIps(ipValue.value).join(',') !== (value.hosts ?? '')) {
        ipValue.value = value.hosts ?? '';
      }
      if (value.spec_id) {
        loadSpec({ spec_id: Number(value.spec_id) });
      }
    },
    { immediate: true },
  );

  const tags = computed(() =>
    searchFields
      .filter((key) => props.applied[key] !== undefined)
      .map((key) => {
        const value = props.applied[key];
        let text = value;
        if (key === 'hosts') {
          text = parseIps(value).join(' | ');
        } else if (['cpu', 'disk', 'mem'].includes(key)) {
          const [min, max] = value.split('-');
          text = `${min || '--'} ${t('至')} ${max || '--'}`;
        } else if (key === 'for_biz') {
          text = globalBizs.bizIdMap.get(Number(value))?.name || (value === '0' ? t('公共资源池') : value);
        } else if (key === 'resource_type') {
          text =
            readResourceDbTypes.find((item) => item.value === value)?.label ||
            (value === SpecialOptions.PUBLIC ? specialOptionLabelMap[SpecialOptions.PUBLIC] : value);
        } else if (key === 'status') {
          text = value
            .split(',')
            .map((item) => DbResourceModel.ResourceStatusDisplayMap[item] || item)
            .join(', ');
        } else if (key === 'agent_status') {
          text = value === '0' ? t('异常') : t('正常');
        } else if (key === 'idle_days') {
          text = t('大于 n 天', { n: value });
        } else if (key === 'bk_cloud_region') {
          text = getCloudRegionNameDisplay(value) || value;
        } else if (key === 'bk_cloud_zone') {
          text = getCloudZoneName(value) || value;
        } else if (key === 'city') {
          text =
            [...(cities.value?.common ?? []), ...(cities.value?.internal ?? [])].find(
              (item) => item.city_code === value,
            )?.city_name || value;
        } else if (key === 'subzone_ids') {
          text = value
            .split(',')
            .map((item) => subzones.value?.find((zone) => String(zone.bk_sub_zone_id) === item)?.bk_sub_zone || item)
            .join(', ');
        } else if (key === 'bk_cloud_ids') {
          text = value
            .split(',')
            .map(
              (item) =>
                inventory.value?.results.find((host) => String(host.bk_cloud_id) === item)?.bk_cloud_name || item,
            )
            .join(', ');
        } else if (key === 'spec_id' && spec.value && String(spec.value.spec_id) === value) {
          const machineName =
            DBTypeInfos[spec.value.spec_cluster_type as unknown as DBTypes]?.machineList.find(
              (item) => item.value === spec.value!.spec_machine_type,
            )?.label || spec.value.spec_machine_type;
          text = `${machineName} / ${spec.value.spec_name}`;
        }
        if (value === SpecialOptions.EMPTY) {
          text = specialOptionLabelMap[SpecialOptions.EMPTY];
        }
        return { key, text: `${fieldLabels[key]}：${text}` };
      }),
  );

  const validate = (params: SearchParams) => {
    const invalidIps = parseIps(params.hosts ?? '').filter((ip) => !ipv4.test(ip));
    if (invalidIps.length) {
      errorMessage.value = t('IP 格式错误:n', { n: invalidIps.join(',') });
      return false;
    }
    for (const key of ['cpu', 'mem', 'disk']) {
      if (!params[key]) {
        continue;
      }
      const [min, max] = params[key].split('-');
      if (
        !/^\d*-\d*$/.test(params[key]) ||
        (min && (!Number.isFinite(Number(min)) || Number(min) < 0)) ||
        (max && (!Number.isFinite(Number(max)) || Number(max) < 0)) ||
        (min !== '' && max !== '' && Number(min) > Number(max))
      ) {
        errorMessage.value = t('请输入合理的范围值');
        return false;
      }
    }
    errorMessage.value = '';
    return true;
  };

  let queryPromise: Promise<boolean> | undefined;
  const query = (params: SearchParams, closeOnSuccess = false) => {
    if (queryPromise) {
      return queryPromise;
    }
    const normalized = normalizeSearch(params);
    if (!validate(normalized)) {
      return Promise.resolve(false);
    }
    isQuerying.value = true;
    queryPromise = (async () => {
      try {
        await props.search(normalized);
        if (closeOnSuccess) {
          appliedEnableSpec.value = enableSpec.value;
          isShow.value = false;
        }
        return true;
      } catch {
        // 查询失败不更新草稿、标签或列表，错误由请求层统一展示。
        ipValue.value = props.applied.hosts ?? '';
        return false;
      } finally {
        isQuerying.value = false;
        queryPromise = undefined;
      }
    })();
    return queryPromise;
  };

  const handleQuickSearch = () => {
    const hosts = parseIps(ipValue.value).join(',');
    if (hosts === (props.applied.hosts ?? '')) {
      return queryPromise ?? Promise.resolve(true);
    }
    return query({ ...props.applied, hosts });
  };

  const handleIpFocus = () => {
    ipValue.value = parseIps(ipValue.value).join('\n');
    isIpFocused.value = true;
  };

  const handleIpBlur = () => {
    isIpFocused.value = false;
    handleQuickSearch();
  };

  const handleIpSearch = async () => {
    if (await handleQuickSearch()) {
      quickInputRef.value?.blur();
      isIpFocused.value = false;
    }
  };

  const handleKeydown = (_value: string, event: KeyboardEvent) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      handleIpSearch();
    }
  };

  const openSearch = async (field = '') => {
    if (!(await handleQuickSearch())) {
      return;
    }
    draft.value = { ...props.applied };
    draftIps.value = parseIps(props.applied.hosts ?? '').join('\n');
    enableSpec.value = appliedEnableSpec.value;
    errorMessage.value = '';
    locateField.value = field;
    formKey.value += 1;
    isShow.value = true;
  };

  const handleOpen = () => openSearch();
  const handleEditTag = (field: string) => openSearch(field);

  const handleLocateField = async () => {
    if (!locateField.value) {
      return;
    }
    await nextTick();
    // shown 早于侧滑进入动画，等动画启动并结束后再打开下拉，避免定位偏移。
    await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    const animations: Animation[] = [];
    for (let element: HTMLElement | null = advancedSearchContentRef.value; element; element = element.parentElement) {
      animations.push(...element.getAnimations());
    }
    await Promise.allSettled(animations.map((animation) => animation.finished));
    if (!isShow.value || !locateField.value) {
      return;
    }
    if (locateField.value === 'hosts') {
      draftIpRef.value?.$el.scrollIntoView({ block: 'center', inline: 'nearest' });
      const input = draftIpRef.value?.$el.querySelector('textarea') as HTMLTextAreaElement | undefined;
      input?.focus();
      input?.setSelectionRange(input.value.length, input.value.length);
    } else {
      await fieldInputRef.value?.locateField(locateField.value);
    }
    locateField.value = '';
  };

  const handleBeforeClose = () => {
    if (favoritesRef.value?.isPopoverOpen()) {
      favoritesRef.value.closePopover();
      return false;
    }
    return !isQuerying.value;
  };

  const handleSubmit = () => query(draftWithIps.value, true);

  const handleClearDraft = () => {
    favoritesRef.value?.closePopover();
    draft.value = {};
    draftIps.value = '';
    enableSpec.value = true;
    errorMessage.value = '';
    formKey.value += 1;
  };

  const handleFavorite = (value: SearchParams, enabled: boolean) => {
    draft.value = { ...value };
    draftIps.value = parseIps(value.hosts ?? '').join('\n');
    enableSpec.value = enabled;
    errorMessage.value = '';
    formKey.value += 1;
  };

  const handleRemove = (key: string) => {
    if (isQuerying.value) {
      return;
    }
    const params = { ...props.applied };
    delete params[key];
    if (key === 'spec_id') {
      delete params.spec_machine_type;
    } else if (key === 'bk_cloud_region') {
      delete params.bk_cloud_zone;
      delete params.subzone_ids;
    } else if (key === 'bk_cloud_zone') {
      delete params.subzone_ids;
    }
    query(params);
  };

  const handleClearApplied = () => query({});

  const handleEscape = (event: KeyboardEvent) => {
    if (event.key === 'Escape' && isShow.value && favoritesRef.value?.isPopoverOpen()) {
      event.preventDefault();
      event.stopImmediatePropagation();
      favoritesRef.value.closePopover();
    }
  };
  onMounted(() => window.addEventListener('keydown', handleEscape, true));
  onBeforeUnmount(() => window.removeEventListener('keydown', handleEscape, true));
  onDeactivated(() => {
    isShow.value = false;
    isIpFocused.value = false;
    ipValue.value = props.applied.hosts ?? '';
  });

  const getHeaderContext = () => ({
    cloudZones: cloudZones.value ?? [],
    inventory: inventory.value?.results ?? [],
    isBusiness: props.isBusiness,
    regions: regions.value ?? [],
    subzones: subzones.value ?? [],
  });

  defineExpose({ getHeaderContext, query });
</script>
<style lang="less">
  .resource-pool-search-box {
    min-width: 0;

    .resource-pool-quick-search {
      display: flex;
      padding-left: 16px;
      margin-left: auto;
      gap: 8px;
      align-items: center;
    }

    .resource-pool-quick-input {
      position: relative;
      width: 300px;
      height: 32px;
    }

    .resource-pool-quick-input-panel {
      position: absolute;
      top: 0;
      right: 0;
      left: 0;
      z-index: 9;
      max-height: 400px;
      background: #fff;
      border: 1px solid #c4c6cc;
      border-radius: 2px;

      &.is-focused {
        border-color: #3a84ff;

        .dbm-textarea > textarea {
          overflow-y: auto !important;
        }
      }

      &.has-summary textarea {
        color: transparent;
      }

      .dbm-textarea {
        display: flex;
        border: none;
        box-shadow: none;

        > textarea {
          max-height: 366px;
          min-height: 30px;
          padding: 5px 56px 5px 10px;
          overflow-y: hidden !important;
          line-height: 20px;
          box-sizing: border-box;
        }

        .dbm-textarea-clear-icon {
          right: 32px;
          padding-right: 0;
        }
      }
    }

    .resource-pool-quick-input-summary {
      position: absolute;
      top: 0;
      right: 56px;
      left: 10px;
      display: flex;
      gap: 8px;
      align-items: center;
      height: 30px;
      font-size: 12px;
      color: #63656e;
      pointer-events: none;

      > span:last-child {
        flex-shrink: 0;
      }
    }

    .resource-pool-quick-input-text {
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .resource-pool-quick-input-search {
      position: absolute;
      top: 0;
      right: 4px;
      width: 24px;
      height: 30px;
      padding: 0;
      color: #979ba5;
      cursor: pointer;
      background: transparent;
      border: none;

      &:hover:not(:disabled) {
        color: #3a84ff;
      }

      &:disabled {
        cursor: not-allowed;
      }
    }

    .resource-pool-quick-input-tip {
      height: 32px;
      padding: 0 10px;
      font-size: 12px;
      line-height: 32px;
      color: #c4c6cc;
    }
  }

  .resource-pool-advanced-search-content {
    padding: 24px;
  }

  .resource-pool-search-ip-label {
    margin-bottom: 8px;
    font-size: 12px;
    color: #63656e;
  }

  .resource-pool-search-collect {
    margin-top: 16px;
  }

  .resource-pool-search-error {
    margin-top: 16px;
    color: #ea3636;
  }
</style>
