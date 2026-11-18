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

<!-- 集群列表「标签」列筛选：左侧标签键单选导航，右侧「任意值」与标签值多选；标签键本身不能勾选，选「任意值」即选中整个标签键；值形态与搜索栏同一条件一致 -->
<template>
  <div
    class="db-table-filter-type-cluster-tag"
    :style="{ 'min-width': contentMinWidth > 0 ? `${contentMinWidth}px` : '' }">
    <div
      ref="searchBox"
      class="t-table__filter-pop-search">
      <Input
        v-model="filterKey"
        borderless
        clearable
        :placeholder="t('请输入关键字')">
        <template #prefix-icon> <SearchIcon /></template>
      </Input>
    </div>
    <BkLoading :loading="loading">
      <div
        ref="layoutWrapper"
        class="layout-wrapper">
        <div
          v-if="isSearching"
          class="search-wrapper">
          <div
            v-for="item in searchResultList"
            :key="item.value"
            class="value-item"
            :class="{ 'is-checked': item.isAnyValue && Boolean(localValueMap[item.value]) }"
            @click="() => handleToggle(item.value)">
            <span
              v-if="item.isAnyValue"
              class="any-value-tag">
              ALL
            </span>
            <Checkbox
              v-else
              :checked="Boolean(localValueMap[item.value])"
              style="pointer-events: none" />
            {{ item.tagKey }} / {{ item.label }}
          </div>
        </div>
        <template v-else>
          <div class="key-wrapper">
            <div
              v-for="item in list"
              :key="item.value"
              class="value-item"
              :class="{ active: String(item.value) === activeTagValue }"
              @click="() => handleActiveTag(item.value)">
              <span class="key-name">{{ item.label }}</span>
              <span
                v-if="selectedCountMap[item.value]"
                class="key-count">
                {{ selectedCountMap[item.value] }}
              </span>
            </div>
          </div>
          <div
            v-if="activeTag"
            :key="activeTagValue"
            class="tag-value-wrapper">
            <!-- 选中整个标签键，与该键下的标签值互斥 -->
            <div
              class="value-item any-value-item"
              :class="{ 'is-checked': Boolean(localValueMap[activeTag.value]) }"
              @click="() => handleToggle(activeTag!.value)">
              <span class="any-value-tag">ALL</span>
              {{ t('任意值') }}
            </div>
            <div
              v-for="child in activeTag.children"
              :key="child.value"
              class="value-item"
              @click="() => handleToggle(child.value)">
              <Checkbox
                :checked="Boolean(localValueMap[child.value])"
                style="pointer-events: none" />
              {{ child.label }}
            </div>
          </div>
        </template>
      </div>
    </BkLoading>
    <div
      v-if="isSearching && searchResultList.length < 1 && !loading"
      class="t-table-filter-empty">
      <BkException
        :description="t('搜索为空')"
        scene="part"
        type="search-empty" />
    </div>
    <!-- 标签请求失败或业务下没有集群标签 -->
    <div
      v-else-if="!isSearching && list.length < 1 && !loading"
      class="t-table-filter-empty">
      <BkException
        :description="t('暂无数据')"
        scene="part"
        type="empty" />
    </div>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { SearchIcon } from 'tdesign-icons-vue-next';
  import { Input } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';

  import Checkbox from '@components/tdesign-ui/checkbox';

  import { isLabelMatch } from './common/searchKeyword';
  import useMenuList from './hooks/useMenuList';

  interface IValueItem {
    label: string;
    value: string | number;
  }

  // 标签键：value 为 tag_keys#key（选中表示该键的任意值），children 为该键下的标签值（tag_ids#id）
  type ITagItem = { children?: IValueItem[] } & IValueItem;

  export interface Props {
    // 拉取标签候选，由列筛选配置传入

    remoteMethod?: (params: { defaultValue?: string; keyword?: string }) => Promise<ITagItem[]>;
    // 逗号分隔的取值：tag_keys#key（任意值）、tag_ids#id（标签值），与搜索栏「标签」条件的值一致
    value?: string;
  }

  type Emits = (e: 'change', value: string) => void;

  // 表头筛选会透传本组件不使用的属性，不挂到根节点
  defineOptions({
    inheritAttrs: false,
  });

  const props = withDefaults(defineProps<Props>(), {
    remoteMethod: undefined,
    value: '',
  });

  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const { filterKey, list, loading } = useMenuList<ITagItem>(props);

  const layoutWrapperRef = useTemplateRef('layoutWrapper');
  const searchBoxRef = useTemplateRef('searchBox');
  const contentMinWidth = ref(0);
  const activeTagValue = ref('');
  // 面板内暂存的勾选，key 为取值
  const localValueMap = shallowRef<Record<string, boolean>>({});

  const isSearching = computed(() => Boolean(_.trim(filterKey.value)));
  const activeTag = computed(() => list.value.find((item) => String(item.value) === activeTagValue.value));

  // 取值与所属标签键「任意值」取值（tag_keys#key）的映射，任意值映射到自身，用于任意值与标签值互斥
  const anyValueMap = computed(() =>
    list.value.reduce<Record<string, string>>((result, item) => {
      const anyValue = String(item.value);
      Object.assign(result, {
        [anyValue]: anyValue,
      });
      (item.children || []).forEach((child) => {
        Object.assign(result, {
          [String(child.value)]: anyValue,
        });
      });
      return result;
    }, {}),
  );

  // 左侧标签键的已选数量，选中「任意值」计 1
  const selectedCountMap = computed(() =>
    _.countBy(Object.keys(localValueMap.value), (value) => anyValueMap.value[value]),
  );

  // 关键字同时匹配标签键与标签值：命中标签键时列出该键的任意值与全部标签值
  const searchResultList = computed(() =>
    list.value.reduce<{ isAnyValue: boolean; label: string; tagKey: string; value: string }[]>((result, item) => {
      const isKeyMatch = isLabelMatch(item.label, filterKey.value);
      if (isKeyMatch) {
        result.push({
          isAnyValue: true,
          label: t('任意值'),
          tagKey: item.label,
          value: String(item.value),
        });
      }
      (item.children || []).forEach((child) => {
        if (isKeyMatch || isLabelMatch(child.label, filterKey.value)) {
          result.push({
            isAnyValue: false,
            label: child.label,
            tagKey: item.label,
            value: String(child.value),
          });
        }
      });
      return result;
    }, []),
  );

  // 切换标签键时右侧宽度会变化，只增不减，避免弹层宽度来回跳动
  const calcPanelWidth = () => {
    nextTick(() => {
      if (!layoutWrapperRef.value) {
        return;
      }
      contentMinWidth.value = Math.max(layoutWrapperRef.value.getBoundingClientRect().width, contentMinWidth.value);
    });
  };

  // 外部值变化（打开、重置、搜索栏回写）时同步勾选
  watch(
    () => props.value,
    () => {
      localValueMap.value = _.filter((props.value || '').split(','), (item) => Boolean(_.trim(item))).reduce<
        Record<string, boolean>
      >((result, item) => Object.assign(result, { [item]: true }), {});
    },
    {
      immediate: true,
    },
  );

  // 当前标签键：优先第一个已有取值的标签键，否则第一个标签键
  watch(
    list,
    () => {
      if (activeTag.value) {
        return;
      }
      const selectedTag = list.value.find((item) => selectedCountMap.value[item.value]);
      activeTagValue.value = String((selectedTag || list.value[0])?.value ?? '');
      calcPanelWidth();
    },
    {
      immediate: true,
    },
  );

  watch(filterKey, calcPanelWidth);

  const handleActiveTag = (value: string | number) => {
    activeTagValue.value = String(value);
    calcPanelWidth();
  };

  const handleToggle = (value: string | number) => {
    const toggleValue = String(value);
    const latestValueMap = { ...localValueMap.value };
    if (latestValueMap[toggleValue]) {
      delete latestValueMap[toggleValue];
    } else {
      // 任意值与标签值互斥：选任意值时去掉该键已选的标签值，选标签值时去掉该键的任意值
      const anyValue = anyValueMap.value[toggleValue];
      Object.keys(latestValueMap).forEach((selectedValue) => {
        if (anyValueMap.value[selectedValue] === anyValue && (toggleValue === anyValue || selectedValue === anyValue)) {
          delete latestValueMap[selectedValue];
        }
      });
      latestValueMap[toggleValue] = true;
    }
    localValueMap.value = latestValueMap;

    // 按标签键、标签值的候选顺序输出，保证回显顺序稳定
    const result: string[] = [];
    list.value.forEach((item) => {
      if (latestValueMap[String(item.value)]) {
        result.push(String(item.value));
      }
      (item.children || []).forEach((child) => {
        if (latestValueMap[String(child.value)]) {
          result.push(String(child.value));
        }
      });
    });
    emits('change', result.join(','));
  };

  onMounted(() => {
    calcPanelWidth();
    setTimeout(() => {
      searchBoxRef.value?.querySelector('input')?.focus();
    }, 100);
  });
</script>
<style lang="less">
  .db-table-filter-type-cluster-tag {
    .layout-wrapper {
      display: flex;
      max-height: 280px;
      min-width: max-content;
      margin-top: 8px;
      margin-bottom: 8px;
      overflow: hidden;
    }

    .key-wrapper {
      min-width: 120px;
      overflow-y: auto;
      flex: 0 1 auto;
    }

    .tag-value-wrapper {
      min-width: 160px;
      overflow-y: auto;
      border-left: 1px solid #dcdee5;
      flex: 1;
    }

    .search-wrapper {
      overflow-y: auto;
      flex: 1;
    }

    .value-item {
      display: flex;
      height: 32px;
      padding: 0 10px 0 16px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      cursor: pointer;
      transition: all 0.1s;
      flex: 1 0 32px;
      align-items: center;
      justify-content: flex-start;

      &:hover {
        color: #3a84ff;
        background-color: #eaf3ff;
      }

      &.active {
        color: #3a84ff;
        background: #f4f6fa;
      }

      &.is-checked {
        color: #3a84ff;

        .any-value-tag {
          background: #3a84ff;
        }
      }
    }

    .any-value-item {
      border-bottom: 1px solid #dcdee5;
    }

    .any-value-tag {
      height: 16px;
      padding: 0 4px;
      margin-right: 8px;
      font-size: 12px;
      font-weight: 700;
      line-height: 16px;
      color: #fff;
      background: #979ba5;
      border-radius: 2px;
      flex: 0 0 auto;
    }

    .key-name {
      flex: 1;
    }

    .key-count {
      padding: 0 6px;
      margin-left: 8px;
      line-height: 16px;
      color: #3a84ff;
      background: #e1ecff;
      border-radius: 2px;
    }
  }
</style>
