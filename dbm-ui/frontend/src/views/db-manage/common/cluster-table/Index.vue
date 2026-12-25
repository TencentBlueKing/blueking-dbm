<template>
  <div ref="root">
    <DbTable
      ref="tableRef"
      v-bind="$attrs"
      :bk-ui-settings="bkUiSettings"
      class="db-cluster-table"
      :data-source="dataSource"
      :disable-select-method="disableSelectMethod"
      :filter-value="filterValue"
      :polling="isPolling"
      releate-url-query
      :row-class-name="getRowClass"
      row-key="id"
      selectable
      @bk-ui-settings-change="handleTableSettings"
      @filter-change="handleFilterChange"
      @request-success="handleRequestSuceess"
      @selection="handleSelection">
      <slot name="operation" />
      <slot name="masterDomain" />
      <slot name="queryDomain" />
      <slot name="storageEntry" />
      <IdColumn :cluster-type="clusterType" />
      <ClusterAliasColumn
        :cluster-type="clusterType"
        @refresh="handleRefresh" />
      <slot name="slaveDomain" />
      <slot name="clusterTag">
        <ClusterTagColumn
          :cluster-type="clusterType"
          @refresh="handleRefresh" />
      </slot>
      <slot
        v-if="isK8sCluster"
        name="k8sDeploy">
        <K8sDeployColumn />
      </slot>
      <slot name="status">
        <StatusColumn :cluster-type="clusterType" />
      </slot>
      <slot
        v-if="!isK8sCluster"
        name="clusterState">
        <ClusterStatsColumn :cluster-type="clusterType" />
      </slot>
      <slot name="role" />
      <slot name="clusterTypeName" />
      <slot name="syncMode" />
      <slot name="moduleNames" />
      <CommonColumn :cluster-type="clusterType" />
      <template #bkUiAppearanceSettings>
        <div>
          <div class="mb-8">{{ t('详情打开方式') }}</div>
          <BkRadioGroup
            v-model="viewMode"
            style="display: flex">
            <BkRadioButton
              label="drawer"
              style="flex: 1">
              {{ t('抽屉侧滑') }}
            </BkRadioButton>
            <BkRadioButton
              label="jump"
              style="flex: 1">
              {{ t('新窗口') }}
            </BkRadioButton>
          </BkRadioGroup>
        </div>
      </template>
    </DbTable>
    <NewFeatureGuide
      v-if="isDataRequestSuccess"
      :list="newFeatureGuideList"
      name="cluster_list" />
  </div>
</template>
<script lang="ts">
  import type { VNode } from 'vue';
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import DbTable from '@components/db-table/IndexNew.vue';
  import type { BkUiSettingsChangePayload } from '@components/tdesign-ui/table';

  import ClusterAliasColumn from './ClusterAliasColumn.vue';
  import ClusterNameColumn from './ClusterNameColumn.vue';
  import ClusterStateColumn from './ClusterStateColumn.vue';
  import ClusterStatsColumn from './ClusterStatsColumn.vue';
  import ClusterTagColumn from './ClusterTagColumn.vue';
  import CommonColumn from './CommonColumn.vue';
  import IdColumn from './IdColumn.vue';
  import K8sDeployColumn from './K8sDeployColumn.vue';
  import MasterDomainColumn from './MasterDomainColumn.vue';
  import ModuleNameColumn from './ModuleNameColumn.vue';
  import OperationColumn from './OperationColumn.vue';
  import QueryDomainColumn from './QueryDomainColumn.vue';
  import RoleColumn from './RoleColumn.vue';
  import SlaveDomainColumn from './SlaveDomainColumn.vue';
  import StatusColumn from './StatusColumn.vue';
  import StorageEntryColumn from './StorageEntryColumn.vue';

  export {
    ClusterNameColumn,
    ClusterStateColumn,
    ClusterStatsColumn,
    ClusterTagColumn,
    CommonColumn,
    IdColumn,
    MasterDomainColumn,
    ModuleNameColumn,
    OperationColumn,
    QueryDomainColumn,
    RoleColumn,
    SlaveDomainColumn,
    StatusColumn,
    StorageEntryColumn,
  };

  type IViewMode = 'drawer' | 'jump';
</script>
<script setup lang="ts" generic="T extends ISupportClusterType">
  import { useUserProfile } from '@stores';

  import type { ClusterModel, ISupportClusterType } from './types.ts';

  export interface Props<C extends ISupportClusterType> {
    bkUiSettings?: ComponentProps<typeof DbTable>['bkUiSettings'];
    clusterId: number;
    clusterType: C;
    dataSource: (params: any) => Promise<any>;
    disableSelectMethod?: (data: any) => boolean;
    filterValue?: Record<string, string>;
  }

  export interface Emits<C extends ISupportClusterType> {
    (e: 'selection', key: number[], list: ClusterModel<C>[]): void;
    (e: 'setting-change', params: BkUiSettingsChangePayload): void;
    (e: 'filter-change', params: Record<string, string>): void;
  }

  export interface Expose {
    // clearSelected: () => void;
    fetchData: (params: Record<string, any>) => void;
    getAllData: <C>() => Promise<C[]>;
    getData: <C>() => C[];
    removeSelectByKey: (key: string) => void;
  }

  export interface Slots {
    clusterName: () => VNode;
    clusterState: () => VNode;
    clusterTag: () => VNode;
    clusterTypeName: () => VNode;
    k8sDeploy: () => VNode;
    masterDomain: () => VNode;
    moduleNames: () => VNode;
    operation: () => VNode;
    queryDomain: () => VNode;
    role: () => VNode;
    slaveDomain: () => VNode;
    status: () => VNode;
    storageEntry: () => VNode;
    syncMode: () => VNode;
  }

  const props = withDefaults(defineProps<Props<T>>(), {
    bkUiSettings: undefined,
    disableSelectMethod: () => false,
    filterValue: undefined,
  });

  const emits = defineEmits<Emits<T>>();

  defineSlots<Slots>();

  const getRowClass = ({ row }: { row: { id: number; isNew: boolean; isOffline: boolean } }) => {
    const classList = [];
    if (row.isNew) {
      classList.push('is-new');
    }
    if (row.isOffline) {
      classList.push('is-offline');
    }
    if (row.id === props.clusterId) {
      classList.push('is-selected-row');
    }
    return classList.join(' ');
  };

  const TABLE_VIEW_MODE_SETTING_KEY = 'CLUSTER_TABLE_VIEW_MODE';

  const { t } = useI18n();
  const userProfileStore = useUserProfile();

  let fetchDataParams: Record<string, any> = {};
  const rootRef = useTemplateRef('root');
  const viewMode = ref<IViewMode>(userProfileStore.profile[TABLE_VIEW_MODE_SETTING_KEY] || 'drawer');
  const tableRef = ref<InstanceType<typeof DbTable>>();
  const isFilter = ref(false);
  const isDataRequestSuccess = ref(false);
  const selected = shallowRef<ClusterModel<T>[]>([]);

  const newFeatureGuideList = [
    {
      content: t('注意！集群操作已移到此处，助您更快触达'),
      entry: () => {
        rootRef.value!.querySelectorAll('.t-table__cell--fixed-left').forEach((ele) => {
          (ele as HTMLElement).style.setProperty('z-index', 'unset', 'important');
        });
      },
      leave: () => {
        rootRef.value!.querySelectorAll('.t-table__cell--fixed-left').forEach((ele) => {
          (ele as HTMLElement).style.removeProperty('z-index');
        });
      },
      target: '.cluster-list-column-operation-btn',
      title: t('温馨提示'),
    },
  ];

  const isK8sCluster = computed(() => props.clusterType.includes('k8s'));

  // k8s 集群状态变化频繁需要轮询，打开集群详情时暂停
  const isPolling = computed(() => isK8sCluster.value && !props.clusterId);

  const fetchData = () => {
    tableRef.value?.fetchData(fetchDataParams);
    isFilter.value = Object.keys(fetchDataParams).length > 0;
  };

  const handleRefresh = () => {
    fetchData();
  };

  const handleSelection = (keyList: any[], list: ClusterModel<T>[]) => {
    selected.value = list;
    emits('selection', keyList, list);
  };

  const handleTableSettings = (payload: BkUiSettingsChangePayload) => {
    userProfileStore.updateProfile({
      label: TABLE_VIEW_MODE_SETTING_KEY,
      values: viewMode.value,
    });
    emits('setting-change', {
      ...payload,
    });
  };
  const handleFilterChange = (filterValue: Record<string, string>) => {
    emits('filter-change', filterValue);
  };

  const handleRequestSuceess = () => {
    isDataRequestSuccess.value = true;
  };

  defineExpose<Expose>({
    // clearSelected() {
    //   tableRef.value?.clearSelected();
    // },
    fetchData(params: Record<string, any>) {
      fetchDataParams = params;
      fetchData();
    },
    getAllData<T>() {
      return tableRef.value?.fetchAllData<T>() || Promise.resolve([]);
    },
    getData<T>() {
      return tableRef.value?.getData<T>() || [];
    },
    removeSelectByKey(key) {
      tableRef.value?.removeSelectByKey(key);
    },
  });
</script>
<style lang="less">
  .db-cluster-table {
    position: relative;

    thead {
      [class*='db-icon'] {
        margin-left: 8px;
        cursor: pointer;

        &:hover {
          color: #3a84ff;
        }
      }
    }

    [role='table-cell-operation'] {
      display: none;
      margin-left: 4px;
      color: #3a84ff;
      cursor: pointer;
    }

    tbody {
      tr {
        &.is-new {
          td {
            background-color: #f3fcf5 !important;
          }
        }

        &.is-offline {
          color: #c4c6cc !important;

          .bk-button.bk-button-primary.is-text {
            color: #c4c6cc !important;
          }
        }

        &.is-selected-row {
          td {
            background: #ebf2ff !important;
          }
        }

        &:hover {
          [role='table-cell-operation'] {
            display: inline-block;
          }
        }
      }
    }

    .is-stand-by {
      color: #531dab !important;
      background: #f9f0ff !important;
    }

    .is-primary {
      color: #531dab !important;
      background: #f9f0ff !important;
    }
  }
</style>
