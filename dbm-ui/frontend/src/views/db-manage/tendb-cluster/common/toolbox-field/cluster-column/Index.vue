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
  <EditableColumn
    ref="editableColumnRef"
    :append-rules="rules"
    field="cluster.master_domain"
    fixed="left"
    :label="label"
    :loading="loading"
    :min-width="minWidth"
    required
    :rowspan="rowspan">
    <template #headAppend>
      <span
        v-bk-tooltips="t('批量选择')"
        class="batch-host-select"
        @click="handleShowSelector">
        <DbIcon type="batch-host-select" />
      </span>
    </template>
    <EditableInput
      v-model="modelValue.master_domain"
      :placeholder="t('请输入集群域名')"
      @change="handleChange" />
  </EditableColumn>
  <ClusterSelector
    v-model:is-show="showSelector"
    :cluster-types="[ClusterTypes.TENDBCLUSTER]"
    :selected="selectedClusters"
    :support-offline-data="supportOfflineData"
    :tab-list-config="selectorTabListConfig"
    @change="handleSelectorChange" />
</template>
<script lang="ts" setup>
  import { useRequest } from 'vue-request';

  import TendbClusterModel from '@services/model/tendbcluster/tendbcluster';
  import { filterClusters } from '@services/source/dbbase';

  import { ClusterTypes, DBTypes } from '@common/const';
  import { domainRegex } from '@common/regex';

  import ClusterSelector, { type TabConfig } from '@components/cluster-selector/Index.vue';

  import { t } from '@/locales/index';

  interface DisableRule {
    /**
     * @description 命中规则的集群将被禁用（禁选）并拦截（校验报错）
     */
    handler: (data: TendbClusterModel) => boolean;
    /**
     * @description 禁选与拦截时展示的文案
     */
    tip: string;
  }

  interface Props {
    /**
     * @description 是否允许重复选择集群
     * @default false
     */
    allowRepeat?: boolean;
    /**
     * @description 集群禁用规则：命中规则的集群在接入层选择器中禁用（禁选），并在表格中拦截（校验报错）
     */
    disableRule?: DisableRule;
    label?: string;
    minWidth?: number;
    rowspan?: number;
    selected: TendbClusterModel[];
    /**
     * @description 是否支持离线数据
     * @default false
     */
    supportOfflineData?: boolean;
    tabListConfig?: Record<ClusterTypes.TENDBCLUSTER, TabConfig>;
  }

  interface Emits {
    (e: 'batch-edit', list: TendbClusterModel[]): void;
    (e: 'request-success'): void;
  }

  const props = withDefaults(defineProps<Props>(), {
    allowRepeat: false,
    disableRule: undefined,
    label: t('目标集群'),
    minWidth: 350,
    rowspan: 1,
    supportOfflineData: false,
    tabListConfig: () => ({}) as Record<ClusterTypes.TENDBCLUSTER, TabConfig>,
  });

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<
    {
      city?: string;
      cloud_zone?: string;
      spec_ids?: number[];
    } & TendbClusterModel
  >({
    required: true,
  });

  const editableColumnRef = useTemplateRef('editableColumnRef');
  const showSelector = ref(false);
  const selectedClusters = computed<Record<string, TendbClusterModel[]>>(() => ({
    [ClusterTypes.TENDBCLUSTER]: props.selected,
  }));

  // 将 disableRule 合并进选择器配置，实现接入层禁选
  const selectorTabListConfig = computed<Record<ClusterTypes.TENDBCLUSTER, TabConfig>>(() => {
    if (!props.disableRule) {
      return props.tabListConfig;
    }
    const baseConfig = props.tabListConfig[ClusterTypes.TENDBCLUSTER] ?? {};
    return {
      ...props.tabListConfig,
      [ClusterTypes.TENDBCLUSTER]: {
        ...baseConfig,
        disabledRowConfig: [
          ...(baseConfig.disabledRowConfig ?? []),
          {
            handler: props.disableRule.handler,
            tip: props.disableRule.tip,
          },
        ],
      },
    };
  });

  const rules = computed(() => {
    const baseRules = [
      {
        message: t('集群域名格式不正确'),
        trigger: 'change',
        validator: (value: string) => !value || domainRegex.test(value),
      },
      {
        message: t('目标集群重复'),
        trigger: 'change',
        validator: (value: string) =>
          props.allowRepeat || !value || props.selected.filter((item) => item.master_domain === value).length < 2,
      },
      {
        message: t('目标集群不存在'),
        trigger: 'blur',
        validator: (value: string) => !value || Boolean(modelValue.value.id),
      },
    ];

    // 命中禁用规则的集群在表格中拦截（校验报错）
    if (props.disableRule) {
      const disableRule = props.disableRule;
      baseRules.push({
        message: disableRule.tip,
        trigger: 'blur',
        validator: (value: string) => {
          if (!value || !modelValue.value.id) {
            return true;
          }
          return !disableRule.handler(modelValue.value);
        },
      });
    }

    return baseRules;
  });

  const { loading, runAsync: queryCluster } = useRequest(filterClusters<TendbClusterModel>, {
    manual: true,
    onSuccess(data) {
      const [currentCluster] = data;
      if (currentCluster) {
        const spedIdsSet = new Set<number>();
        const citiesSet = new Set<string>();
        const zonesSet = new Set<string>();
        data.forEach((item) => {
          // 规格ID
          if (item.cluster_spec?.spec_id) {
            spedIdsSet.add(item.cluster_spec.spec_id);
          }

          // 地域信息
          if (item.region && item.region !== 'default') {
            citiesSet.add(item.region);
          }

          // 可用区信息
          (item?.cluster_cloud_zones || []).forEach((zone) => {
            zonesSet.add(zone);
          });
        });
        modelValue.value = Object.assign({}, currentCluster, {
          city: Array.from(citiesSet).join(','),
          cloud_zone: Array.from(zonesSet).join(','),
          spec_ids: Array.from(spedIdsSet),
        });
        emits('request-success');
        // 集群信息异步回填完成后刷新本单元格校验（如批量录入提前触发的“集群不存在”报错）
        editableColumnRef.value?.validate();
      } else {
        // 集群不存在：不回填，主动触发校验让「目标集群不存在」标红（与 mysql 侧 cluster-column 一致）
        editableColumnRef.value?.validate();
      }
    },
  });

  const handleShowSelector = () => {
    showSelector.value = true;
  };

  const handleChange = (value: string) => {
    modelValue.value = Object.assign(
      {
        id: 0,
        master_domain: value,
      } as TendbClusterModel,
      {
        city: '',
        cloud_zone: '',
        spec_ids: [],
      },
    );
  };

  const handleSelectorChange = (selected: Record<string, TendbClusterModel[]>) => {
    emits('batch-edit', selected[ClusterTypes.TENDBCLUSTER]!);
  };

  watch(
    modelValue,
    () => {
      if (modelValue.value.master_domain && !modelValue.value.id) {
        queryCluster({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_type: ClusterTypes.TENDBCLUSTER,
          db_type: DBTypes.TENDBCLUSTER,
          exact_domain: modelValue.value.master_domain,
        });
      }
    },
    {
      immediate: true,
    },
  );
</script>
<style lang="less" scoped>
  .batch-host-select {
    font-size: 14px;
    color: #3a84ff;
    cursor: pointer;
  }
</style>
