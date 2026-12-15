<template>
  <div>
    <Item
      v-for="item in displayDbList"
      :key="item"
      ref="item"
      :biz-id-name-map="bizIdNameMap"
      :db-type="item"
      :form-data="formData"
      :keyword="keyword"
      @clear-search="handleClearSearch" />
    <div v-if="isEmpty">
      <EmptyStatus
        class="quick-search-empty"
        :is-anomalies="false"
        :is-searching="false" />
    </div>
  </div>
</template>

<script setup lang="tsx">
  import _ from 'lodash';

  import { DBTypeInfos, FilterType } from '@common/const';

  import EmptyStatus from '@components/empty-status/EmptyStatus.vue';

  import Item from './components/Item.vue';

  interface Props {
    bizIdNameMap: Record<number, string>;
    formData: {
      bk_biz_ids: number[];
      db_types: string[];
      filter_type: FilterType;
      resource_types: string[];
    };
    keyword: string;
  }

  type Emits = (e: 'clear-search') => void;

  interface Exposed {
    fetchData: () => void;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const itemRefs = useTemplateRef<Array<InstanceType<typeof Item>>>('item');

  // name 需按字母序排序
  const dbList = _.sortBy(Object.values(DBTypeInfos), 'name').map((item) => item.id);

  const displayDbList = computed(() => {
    // 资源类型筛选排除了实例时，子组件 fetchData 会直接跳过请求、count 保留上一轮结果，
    // 这里不渲染子组件，让 isEmpty 基于空列表得出「无数据」，避免残留旧表格与旧的空态结论
    const resourceTypes = props.formData.resource_types;
    if (resourceTypes.length > 0 && !resourceTypes.includes('instance')) {
      return [];
    }
    const dbTypes = props.formData.db_types;
    if (dbTypes.length > 0) {
      return dbList.filter((item) => props.formData.db_types.includes(item));
    }
    return dbList;
  });
  const isEmpty = computed(() => {
    // 无可渲染的子组件时 itemRefs 可能为空或未更新，直接判空
    if (displayDbList.value.length === 0) {
      return true;
    }
    return itemRefs.value?.every((item) => item.getCount() === 0);
  });

  const fetchData = () => {
    itemRefs.value?.forEach((item) => {
      item.fetchData();
    });
  };

  const handleClearSearch = () => {
    emits('clear-search');
  };

  defineExpose<Exposed>({
    fetchData,
  });
</script>
