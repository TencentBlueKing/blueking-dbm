<template>
  <TableColumn
    class-name="cluster-list-operation-column"
    col-key="row-operation"
    fixed="left"
    :resizable="false"
    title=" "
    :width="30">
    <template #default="{ row, rowIndex }: { row: IRowData; rowIndex: number }">
      <OperationMenu
        :style="{
          display: !currentClusterId ? (rowIndex === 0 ? 'flex' : '') : currentClusterId === row.id ? 'flex' : '',
        }"
        @show="() => handleShow(row)">
        <slot v-bind="{ data: row }" />
      </OperationMenu>
    </template>
  </TableColumn>
</template>
<script setup lang="ts" generic="T extends ISupportClusterType">
  import { useRoute } from 'vue-router';

  import OperationMenu, { hideAllOperationMenus } from './components/OperationMenu.vue';
  import type { ClusterModel, ISupportClusterType } from './types';

  export interface Props<T extends ISupportClusterType> {
    // eslint-disable-next-line vue/no-unused-properties
    clusterType: T;
  }

  export interface Slots<T extends ISupportClusterType> {
    default: (params: { data: ClusterModel<T> }) => void;
  }

  export interface Exposes {
    hide: () => void;
  }

  type IRowData = ClusterModel<T>;

  defineProps<Props<T>>();

  defineSlots<Slots<T>>();

  const route = useRoute();

  const currentClusterId = ref(0);

  watch(
    () => route.params.clusterId,
    () => {
      const currentClusterIdFromRoute = Number(route.params.clusterId);

      if (currentClusterIdFromRoute > 0) {
        currentClusterId.value = currentClusterIdFromRoute;
      }
    },
    {
      immediate: true,
    },
  );

  const handleShow = (data: IRowData) => {
    currentClusterId.value = data.id;
  };

  onBeforeUnmount(() => {
    currentClusterId.value = 0;
  });

  defineExpose<Exposes>({
    hide() {
      // 收起所有行的菜单：模板 ref 只能拿到最后一行，展开的菜单不一定是那一行
      hideAllOperationMenus();
    },
  });
</script>
<style lang="less">
  td.cluster-list-operation-column {
    padding: 0 !important;
  }
</style>
