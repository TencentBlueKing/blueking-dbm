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
  <FormItemWithHint
    ref="formItemRef"
    class="storage-source-selector-form-item"
    :label="t('存储来源集群')"
    :model="modelValue"
    :property="property"
    required>
    <DbSelect
      v-model="modelValue"
      class="item-input"
      :disabled="isDisabled"
      filterable
      :input-search="false"
      :loading="loading"
      multiple
      multiple-mode="tag"
      :placeholder="placeholderText"
      :remote-method="handleRemoteMethod"
      :scroll-loading="loading"
      @change="handleChange"
      @scroll-end="handleScrollEnd">
      <DbOption
        v-for="item in options"
        :key="item.id"
        :label="item.name"
        :value="item.id" />
    </DbSelect>
    <template #hint>
      {{ t('使用所选标准集群的全部 vmstorage 节点') }}
    </template>
  </FormItemWithHint>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getVictoriametricsSelectStorageSourceClusters } from '@services/source/victoriametricsSelect';

  import FormItemWithHint from '@components/form-item-with-hint/Index.vue';

  interface Props {
    bizId?: number;
    disabled?: boolean;
    k8sClusterName?: string;
    placeholder?: string;
    /** 外层 DbForm 的校验字段路径 */
    property: string;
  }

  const props = withDefaults(defineProps<Props>(), {
    bizId: undefined,
    disabled: false,
    k8sClusterName: undefined,
    placeholder: undefined,
  });
  const modelValue = defineModel<number[]>({
    default: () => [],
  });

  const { t } = useI18n();

  const formItemRef = ref<InstanceType<typeof FormItemWithHint>>();
  const searchKeyword = ref('');
  const initialOptions = shallowRef<{ id: number; name: string }[]>([]);
  const clusterList = shallowRef<ServiceReturnType<typeof getVictoriametricsSelectStorageSourceClusters>['results']>(
    [],
  );
  const isAppend = ref(false);
  const pagination = reactive({
    count: 0,
    limit: 20,
    offset: 0,
  });

  const isDisabled = computed(() => props.disabled || !props.k8sClusterName);
  const placeholderText = computed(() => props.placeholder || t('请选择存储来源集群'));

  const options = computed(() => {
    const list = clusterList.value
      .filter((item) => item.selectable)
      .map((item) => ({
        id: item.id,
        name: item.cluster_name || item.immute_domain,
      }));
    const existingIds = new Set(list.map((item) => item.id));
    const selected = initialOptions.value.filter((item) => !existingIds.has(item.id));
    return [...selected, ...list];
  });

  const { loading, run: fetchClusterList } = useRequest(getVictoriametricsSelectStorageSourceClusters, {
    manual: true,
    onSuccess(data) {
      pagination.count = data.count;
      clusterList.value = isAppend.value ? [...clusterList.value, ...data.results] : data.results;
    },
  });

  const loadOptions = (append = false) => {
    if (isDisabled.value) {
      clusterList.value = [];
      pagination.count = 0;
      pagination.offset = 0;
      return;
    }
    if (!append) {
      pagination.offset = 0;
      clusterList.value = [];
    }
    isAppend.value = append;
    fetchClusterList({
      bk_biz_id: props.bizId || window.PROJECT_CONFIG.BIZ_ID,
      enabled_only: true,
      k8s_cluster_name: props.k8sClusterName || undefined,
      keyword: searchKeyword.value || undefined,
      limit: pagination.limit,
      offset: pagination.offset,
    });
  };

  const handleRemoteMethod = (keyword: string) => {
    searchKeyword.value = keyword.trim();
    loadOptions();
  };

  const handleScrollEnd = () => {
    const nextOffset = pagination.offset + pagination.limit;
    if (loading.value || nextOffset >= pagination.count) {
      return;
    }
    pagination.offset = nextOffset;
    loadOptions(true);
  };

  const handleChange = (value: number[]) => {
    modelValue.value = value;
  };

  const fillInitialClusters = (clusters: { id: number; name: string }[]) => {
    if (props.disabled || !props.bizId || !props.k8sClusterName) {
      return;
    }
    initialOptions.value = clusters;
    modelValue.value = clusters.map((item) => item.id);
    nextTick(() => {
      formItemRef.value?.clearValidate();
    });
  };

  watch([() => props.bizId, () => props.disabled, () => props.k8sClusterName], () => {
    initialOptions.value = [];
    modelValue.value = [];
    loadOptions();
  });

  defineExpose({
    fillInitialClusters,
  });

  onMounted(() => {
    loadOptions();
  });
</script>

<style lang="less" scoped>
  .storage-source-selector-form-item {
    &.is-error {
      :deep(.dbm-select-tag),
      :deep(.dbm-select-input-box) {
        border-color: #ea3636;
        transition: all 0.15s;
      }
    }
  }
</style>
