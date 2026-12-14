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
        <DbInput
          v-model="ipValue"
          clearable
          :disabled="isQuerying"
          :placeholder="t('请输入 IP，支持批量粘贴')"
          :resize="false"
          :rows="1"
          type="textarea"
          @blur="handleQuickSearch"
          @clear="handleQuickSearch"
          @keydown="handleKeydown" />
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
      @remove="handleRemove" />
    <DbSideslider
      v-model:is-show="isShow"
      :before-close="handleBeforeClose"
      class="resource-pool-advanced-search"
      :show-leave-confirm="false"
      :title="t('高级搜索')"
      :width="640">
      <div class="resource-pool-advanced-search-content">
        <div class="resource-pool-search-ip-label">IP</div>
        <DbInput
          v-model="draftIps"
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
          v-model="draft"
          v-model:enable-spec="enableSpec"
          :cities="cities"
          :inventory="inventory?.results ?? []"
          :is-business="isBusiness"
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
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import DbResourceModel from '@services/model/db-resource/DbResource';
  import { fetchList } from '@services/source/dbresourceResource';
  import { getResourceSpec } from '@services/source/dbresourceSpec';
  import { getCommonCities, getInfrasSubzonesByCity } from '@services/source/infras';

  import { useGlobalBizs } from '@stores';

  import { DBTypeInfos, DBTypes, readResourceDbTypes, specialOptionLabelMap, SpecialOptions } from '@common/const';
  import { ipv4 } from '@common/regex';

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
  const favoritesRef = useTemplateRef('favoritesRef');
  const isShow = ref(false);
  const isQuerying = ref(false);
  const ipValue = ref(props.applied.hosts ?? '');
  const draftIps = ref('');
  const draft = ref<SearchParams>({});
  const enableSpec = ref(true);
  const appliedEnableSpec = ref(true);
  const errorMessage = ref('');
  const formKey = ref(0);
  const draftWithIps = computed(() => normalizeSearch({ ...draft.value, hosts: draftIps.value }));
  const { data: cities } = useRequest(getCommonCities);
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
      ipValue.value = value.hosts ?? '';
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
      ipValue.value = hosts;
      return queryPromise ?? Promise.resolve(true);
    }
    return query({ ...props.applied, hosts });
  };

  const handleKeydown = (_value: string, event: KeyboardEvent) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      handleQuickSearch();
    }
  };

  const handleOpen = async () => {
    if (!(await handleQuickSearch())) {
      return;
    }
    draft.value = { ...props.applied };
    draftIps.value = parseIps(props.applied.hosts ?? '').join('\n');
    enableSpec.value = appliedEnableSpec.value;
    errorMessage.value = '';
    formKey.value += 1;
    isShow.value = true;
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
    ipValue.value = props.applied.hosts ?? '';
  });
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

      .dbm-textarea {
        width: 300px;
      }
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
