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
    :append-rules="rules"
    field="master.ip"
    fixed="left"
    :label="t('目标Master主机')"
    :loading="loading"
    :min-width="150"
    required>
    <template #headAppend>
      <span
        v-bk-tooltips="t('批量选择')"
        class="batch-host-select"
        @click="handleShowSelector">
        <DbIcon type="batch-host-select" />
      </span>
    </template>
    <EditableInput
      v-model="modelValue.ip"
      :placeholder="t('请输入IP')"
      @change="handleInputChange" />
  </EditableColumn>
  <EditableColumn
    :label="t('同机关联实例')"
    :loading="loading"
    :min-width="150"
    readonly>
    <EditableBlock :placeholder="t('自动生成')">
      <p
        v-for="item in modelValue.related_instances"
        :key="item">
        {{ item }}
      </p>
    </EditableBlock>
  </EditableColumn>
  <EditableColumn
    :label="t('同机关联集群')"
    :loading="loading"
    :min-width="150"
    readonly>
    <EditableBlock :placeholder="t('自动生成')">
      <p
        v-for="item in modelValue.related_clusters"
        :key="item">
        {{ item }}
      </p>
    </EditableBlock>
  </EditableColumn>
  <HostSelector
    v-model="selectedInstances"
    v-model:is-show="showSelector"
    :cluster-types="[ClusterTypes.TENDBHA]"
    :data-source-map="dataSourceMap"
    :tab-name-map="{ [ClusterTypes.TENDBHA]: t('Master 主机') }"
    @change="handleSelectorChange" />
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { checkInstance } from '@services/source/dbbase';
  import { getTendbhaMachineList } from '@services/source/tendbha';

  import { ClusterTypes, DBTypes } from '@common/const';
  import { ipv4 } from '@common/regex';

  import HostSelector, { type HostModel, type HostSelectorValues } from '@components/host-selector/Index.vue';
  import { withFixedParams } from '@components/selector-with-fixed-params';

  export type SelectorItem = HostModel<ClusterTypes.TENDBHA>;

  interface Props {
    selected: {
      ip: string;
    }[];
  }

  type Emits = (e: 'batch-edit', list: SelectorItem[]) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<{
    bk_biz_id: number;
    bk_cloud_id: number;
    bk_host_id: number;
    city: string;
    cluster_ids: number[];
    ip: string;
    port: number;
    related_clusters: string[];
    related_instances: string[];
    role: string;
    spec_id: number;
    subzones: string;
  }>({
    required: true,
  });

  const { t } = useI18n();

  // Master 主机：角色过滤 backend_master
  const dataSourceMap = {
    [ClusterTypes.TENDBHA]: withFixedParams(
      {
        instance_role: 'backend_master',
      },
      (params: ServiceParameters<typeof getTendbhaMachineList>) => getTendbhaMachineList(params),
    ),
  };

  let illegalInstances = '';

  const rules = [
    {
      message: t('IP格式有误，请输入合法IP'),
      trigger: 'change',
      validator: (value: string) => !value || ipv4.test(value),
    },
    {
      message: t('目标主机不存在'),
      trigger: 'blur',
      validator: (value: string) => !value || Boolean(modelValue.value.bk_host_id),
    },
    {
      message: '',
      trigger: 'blur',
      validator: (value: string) =>
        !value || illegalInstances ? t('主机包含非 Master 实例 (instances)', [illegalInstances]) : true,
    },
  ];

  const showSelector = ref(false);
  const selectedInstances = computed<HostSelectorValues<ClusterTypes.TENDBHA>>(() => ({
    [ClusterTypes.TENDBHA]: props.selected.map(
      (item) =>
        ({
          ip: item.ip,
        }) as HostModel<ClusterTypes.TENDBHA>,
    ),
  }));

  const { loading, run: queryHost } = useRequest(checkInstance, {
    manual: true,
    onSuccess: (data) => {
      illegalInstances = data
        .filter((item) => item.role !== 'backend_master')
        .map((item) => item.instance_address)
        .join('、');
      const [currentHost] = data;
      if (currentHost) {
        const clusterIds: number[] = [];
        const relatedInstances: string[] = [];
        const relatedClusters: string[] = [];
        data.forEach((item) => {
          clusterIds.push(item.cluster_id);
          relatedInstances.push(item.instance_address);
          relatedClusters.push(item.master_domain);
        });
        // 主机在 CMDB 里存在但没有任何关联集群时 related_clusters 为 []，
        // 直接解构会抛 TypeError 被 vue-request 当成请求失败，导致 modelValue 不更新、误报「目标主机不存在」
        const [{ region, zone_names: zoneNames } = { region: '', zone_names: [] }] = currentHost.related_clusters || [];
        modelValue.value = {
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          bk_cloud_id: currentHost.bk_cloud_id,
          bk_host_id: currentHost.bk_host_id,
          city: region && region !== 'default' ? region : '',
          cluster_ids: clusterIds,
          ip: currentHost.ip,
          port: currentHost.port,
          related_clusters: relatedClusters,
          related_instances: relatedInstances,
          role: currentHost.role,
          spec_id: currentHost.spec_config.id,
          subzones: zoneNames?.join(',') || '',
        };
      }
    },
  });

  const handleShowSelector = () => {
    showSelector.value = true;
  };

  const handleInputChange = (value: string) => {
    illegalInstances = '';
    modelValue.value = {
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      bk_cloud_id: 0,
      bk_host_id: 0,
      city: '',
      cluster_ids: [],
      ip: value,
      port: 0,
      related_clusters: [],
      related_instances: [],
      role: '',
      spec_id: 0,
      subzones: '',
    };
  };

  const handleSelectorChange = (selected: HostSelectorValues<ClusterTypes.TENDBHA>) => {
    emits('batch-edit', selected[ClusterTypes.TENDBHA]);
  };

  watch(
    modelValue,
    () => {
      if (modelValue.value.ip && !modelValue.value.bk_host_id) {
        // 每次重新查询前清掉上一次的非法实例标记：查询失败或无结果时不会重算，残留会误报「主机包含非 Master 实例」
        illegalInstances = '';
        queryHost({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_type: [ClusterTypes.TENDBHA],
          db_type: DBTypes.MYSQL,
          instance_addresses: [modelValue.value.ip],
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
