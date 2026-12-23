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
  <div class="instance-selector-table">
    <DbQuickSearch
      v-model="quickSearchValue"
      class="mt-16 mb-16"
      :data="quickSearchData"
      @change="handleQuickSearchChange" />
    <DbTable
      ref="instanceTable"
      class="db-instance-table"
      :container-height="containerHeight"
      :data-source="realDataSource"
      :disable-select-method="disableSelectMethod"
      :filter-value="quickSearchValue"
      row-click-selectable
      row-key="instance_address"
      :select-single="single"
      selectable
      :selected="selected"
      @filter-change="handleFilterChange"
      @selection="handleSelection">
      <TableColumn
        col-key="instance_address"
        fixed="left"
        :min-width="160"
        :title="t('实例')">
        <template #default="{ row }: { row: IRowData }">
          {{ row.instance_address || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="id"
        :filter="columnFilter?.['id']"
        title="ID"
        :width="80">
        <template #default="{ row }: { row: IRowData }">
          {{ row.id }}
        </template>
      </TableColumn>
      <TableColumn
        v-if="isMongodb"
        col-key="instance_domain"
        :min-width="250"
        :title="t('域名')">
        <template #default="{ row }: { row: MongodbInstanceModel }">
          {{ row.instance_domain || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        v-if="clusterType === ClusterTypes.MONGO_SHARED_CLUSTER"
        col-key="shard"
        :filter="columnFilter?.['shard']"
        :title="t('分片名')"
        :width="150">
        <template #default="{ row }: { row: MongodbInstanceModel }">
          {{ row.shard || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="status"
        :filter="columnFilter?.['status']"
        :title="t('状态')"
        width="100">
        <template #default="{ row }: { row: IRowData }">
          <ClusterInstanceStatus :data="row.status" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="role"
        :filter="columnFilter?.['role']"
        :title="t('部署角色')"
        :width="140">
        <template #default="{ row }: { row: IRowData }">
          {{ row.role }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="version"
        :filter="columnFilter?.['version']"
        :title="t('版本')"
        :width="140">
        <template #default="{ row }: { row: IRowData }">
          {{ row.version || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        :col-key="isMongodb ? 'cluster_name' : 'master_domain'"
        :min-width="250"
        :title="t('关联集群')">
        <template #default="{ row }: { row: IRowData }">
          {{ isMongodb ? row.cluster_name : row.master_domain }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="ip"
        :filter="columnFilter?.['ip']"
        :title="t('主机 IP')"
        :width="140">
      </TableColumn>
      <TableColumn
        col-key="bk_sub_zone"
        :filter="columnFilter?.['bk_sub_zone']"
        :title="t('园区')"
        :width="140">
        <template #default="{ row }: { row: IRowData }">
          {{ row.bk_sub_zone || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_os_name"
        :filter="columnFilter?.['bk_os_name']"
        :title="t('操作系统')"
        :width="140">
        <template #default="{ row }: { row: IRowData }">
          {{ row.bk_os_name || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="create_at"
        :filter="columnFilter?.['create_at']"
        sorter
        :title="t('部署时间')"
        :width="180">
        <template #default="{ row }: { row: IRowData }">
          {{ row.createAtDisplay || '--' }}
        </template>
      </TableColumn>
    </DbTable>
  </div>
</template>

<script setup lang="ts" generic="T extends ISupportClusterType">
  import _ from 'lodash';
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import MongodbInstanceModel from '@services/model/mongodb/mongodb-instance';

  import { useInstanceColumnFilter, useInstanceQuickSearch } from '@hooks';

  import { ClusterTypes } from '@common/const';

  import ClusterInstanceStatus from '@components/cluster-instance-status/Index.vue';
  import DbTable from '@components/db-table/IndexNew.vue';
  import {
    type FixedParams,
    getFixedParams,
    mergeFixedParams,
    restrictCandidates,
    type TaggedDataSource,
  } from '@components/selector-with-fixed-params';

  import useClusterInstaceList from '@views/db-manage/hooks/useClusterInstaceList';

  import type { InstanceModel, ISupportClusterType } from '../types';

  export interface Props<C extends ISupportClusterType> {
    clusterType: ISupportClusterType;
    dataSourceMap?: {
      [key in C]?: TaggedDataSource;
    };
    disableSelectMethod?: (data: InstanceModel<C>) => boolean | string;
    selected: InstanceModel<C>[];
    single?: boolean;
  }

  type Emits = (e: 'selection', list: IRowData[]) => void;

  type IRowData = InstanceModel<T>;

  const props = defineProps<Props<T>>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();
  const requestHandler = useClusterInstaceList(props.clusterType);

  const { quickSearchData: rawQuickSearchData, quickSearchValue } = useInstanceQuickSearch({
    cluster_type: props.clusterType,
  });
  const { data: rawColumnFilter } = useInstanceColumnFilter({
    cluster_type: props.clusterType,
    instance_attrs: ['role', 'version', 'bk_os_name', 'bk_sub_zone'] as const,
  });

  // 调用方写在查询函数上的固定参数（含筛选项字段与隐藏字段）
  const fixedParams = computed<FixedParams>(() => getFixedParams(props.dataSourceMap?.[props.clusterType as T]));

  // 候选项收敛到固定值；share hooks 被详情页复用，后处理只在选择器内做
  const quickSearchData = computed(() =>
    rawQuickSearchData.map((item) => {
      const value = fixedParams.value[item.id];
      if (value === undefined) {
        return item;
      }
      if (item.remoteMethod) {
        return {
          ...item,
          remoteMethod: (params: { defaultValue?: string; keyword?: string }) =>
            item.remoteMethod!(params).then((options) => restrictCandidates(options, value)),
        };
      }
      if (item.list) {
        return { ...item, list: restrictCandidates(item.list, value) };
      }
      return item;
    }),
  );

  const columnFilter = computed(() => {
    if (!rawColumnFilter.value) {
      return rawColumnFilter.value;
    }
    return Object.fromEntries(
      Object.entries(rawColumnFilter.value).map(([key, config]) => {
        const value = fixedParams.value[key];
        if (value === undefined) {
          return [key, config];
        }
        const newConfig = { ...config, props: { ...config.props } };
        if (newConfig.props.list) {
          newConfig.props.list = restrictCandidates(newConfig.props.list, value);
        }
        if (newConfig.props.remoteMethod) {
          const remoteMethod = newConfig.props.remoteMethod;
          newConfig.props.remoteMethod = (params: { defaultValue?: string; keyword?: string }) =>
            remoteMethod(params).then((options) => restrictCandidates(options, value));
        }
        return [key, newConfig];
      }),
    );
  });

  // 搜索栏与列筛选共用的字段集合，用于判断固定参数是否命中筛选项（只在请求合并时兜底，不回填筛选框）
  const filterFieldKeys = computed(
    () => new Set([...rawQuickSearchData.map((item) => item.id), ...Object.keys(rawColumnFilter.value ?? {})]),
  );

  const instanceTableRef = useTemplateRef('instanceTable');

  const containerHeight = 570 - 32 - 16; // 去除搜索框的高度和margin bottom
  const isMongodb = [ClusterTypes.MONGO_REPLICA_SET, ClusterTypes.MONGO_SHARED_CLUSTER].includes(props.clusterType);

  const realDataSource: ComponentProps<typeof DbTable>['dataSource'] = (params) => {
    const mergedParams = mergeFixedParams(params, fixedParams.value, filterFieldKeys.value);
    return (props.dataSourceMap?.[props.clusterType as T] || requestHandler)(mergedParams);
  };

  const fetchData = () => {
    instanceTableRef.value!.fetchData(Object.assign({}, quickSearchValue.value));
  };

  // DbQuickSearch 挂载时会回显一次并 emit change，首次列表数据由此拉取，不再额外 onMounted 请求
  const handleQuickSearchChange = () => {
    fetchData();
  };

  const handleFilterChange = (filterValue: Record<string, string | string[]>) => {
    // 搜索栏与筛选面板共用 quickSearchValue，只写状态，由 DbQuickSearch 回显 emit change 统一发请求，避免查两次
    quickSearchValue.value = _.mapValues(filterValue, (value) => (Array.isArray(value) ? value.join(',') : value));
  };

  const handleSelection = (_key: string[], list: IRowData[]) => {
    emits('selection', list);
  };
</script>

<style lang="less">
  .instance-selector-table {
    height: 570px;
    padding: 0 24px;
  }
</style>
