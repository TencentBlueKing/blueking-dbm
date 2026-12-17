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

<!-- 集群列表搜索栏「标签」面板：左侧标签键单选导航，右侧「任意值」与标签值多选；标签键本身不能勾选，选「任意值」即选中整个标签键；确定 / 重置由外层值面板提供 -->
<template>
  <div class="cluster-tag-search-panel">
    <div class="bk-quick-search-value-panel-filter-box">
      <Input v-model="filterKey" />
    </div>
    <BkLoading :loading="loading">
      <div
        v-if="isSearching"
        class="bk-quick-search-value-wrapper cluster-tag-search-panel-result">
        <div
          v-for="item in searchResultList"
          :key="item.value"
          class="value-item"
          :class="{ 'is-checked': item.isAnyValue && Boolean(localValueMap[item.value]) }"
          @click="() => handleToggle(item.value)">
          <span
            v-if="item.isAnyValue"
            class="cluster-tag-search-panel-any-tag">
            ALL
          </span>
          <Checkbox
            v-else
            :checked="Boolean(localValueMap[item.value])"
            style="pointer-events: none" />
          {{ item.tagKey }} / {{ item.label }}
        </div>
        <div
          v-if="searchResultList.length < 1 && !loading"
          class="cluster-tag-search-panel-empty">
          <BkException
            :description="t('搜索为空')"
            scene="part"
            type="search-empty" />
        </div>
      </div>
      <div
        v-else-if="tagList.length > 0"
        class="bk-quick-search-value-wrapper cluster-tag-search-panel-columns">
        <div class="cluster-tag-search-panel-keys">
          <div
            v-for="item in tagList"
            :key="item.value"
            class="value-item"
            :class="{ active: item.value === activeTag?.value }"
            @click="() => handleActiveTag(item.value)">
            <span class="cluster-tag-search-panel-key-name">{{ item.label }}</span>
            <span
              v-if="selectedCountMap[item.value]"
              class="cluster-tag-search-panel-key-count">
              {{ selectedCountMap[item.value] }}
            </span>
          </div>
        </div>
        <div
          v-if="activeTag"
          class="cluster-tag-search-panel-values">
          <!-- 选中整个标签键，与该键下的标签值互斥 -->
          <div
            class="value-item cluster-tag-search-panel-any"
            :class="{ 'is-checked': Boolean(localValueMap[activeTag.value]) }"
            @click="() => handleToggle(activeTag!.value)">
            <span class="cluster-tag-search-panel-any-tag">ALL</span>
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
      </div>
      <!-- 标签请求失败或业务下没有集群标签 -->
      <div
        v-else-if="!loading"
        class="bk-quick-search-value-wrapper cluster-tag-search-panel-empty">
        <BkException
          :description="t('暂无数据')"
          scene="part"
          type="empty" />
      </div>
    </BkLoading>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import Input from '@components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/common/Input.vue';
  import { isSearchKeywordMatch } from '@components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/common/searchKeyword';
  import Checkbox from '@components/tdesign-ui/checkbox';

  interface IValueItem {
    label: string;
    value: string | number;
  }

  // 标签键：value 为 tag_keys#key，children 为该键下的标签值（tag_ids#id）
  type ITagItem = { children?: IValueItem[] } & IValueItem;

  interface Props {
    // 拉取标签候选，由搜索项配置传入，与 URL 回显共用同一份转换
    getTagList: () => Promise<ITagItem[]>;
    // 当前编辑的拆分标签所含的取值，打开面板时定位到标签对应的标签键；新建条件时为空
    groupValues?: IValueItem[];
    // 已生效的条件（编辑已有标签时传入），新建条件时为空
    modelValue?: IValueItem[];
  }

  type Emits = (e: 'change', value: IValueItem[]) => void;

  // 外层值面板会透传 list、remoteSearch 等本组件不使用的属性，不挂到根节点
  defineOptions({
    inheritAttrs: false,
  });

  const props = withDefaults(defineProps<Props>(), {
    groupValues: undefined,
    modelValue: undefined,
  });

  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const { data, loading } = useRequest(props.getTagList);

  const filterKey = ref('');
  const activeTagValue = ref('');
  // 面板内暂存的勾选，key 为取值
  const localValueMap = shallowRef<Record<string, IValueItem>>({});

  const tagList = computed(() => data.value || []);
  const isSearching = computed(() => Boolean(_.trim(filterKey.value)));
  const activeTag = computed(() => tagList.value.find((item) => String(item.value) === activeTagValue.value));

  // 取值与所属标签键「任意值」取值（tag_keys#key）的映射，任意值映射到自身，用于任意值与标签值互斥
  const anyValueMap = computed(() =>
    tagList.value.reduce<Record<string, string>>((result, item) => {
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
    tagList.value.reduce<{ isAnyValue: boolean; label: string; tagKey: string; value: string }[]>((result, item) => {
      const isKeyMatch = isSearchKeywordMatch(item.label, filterKey.value);
      if (isKeyMatch) {
        result.push({
          isAnyValue: true,
          label: t('任意值'),
          tagKey: item.label,
          value: String(item.value),
        });
      }
      (item.children || []).forEach((child) => {
        if (isKeyMatch || isSearchKeywordMatch(child.label, filterKey.value)) {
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

  // 外层值面板的暂存值变化（打开、重置）时同步勾选
  watch(
    () => props.modelValue,
    () => {
      localValueMap.value = _.keyBy(props.modelValue || [], (item) => String(item.value));
    },
    {
      immediate: true,
    },
  );

  // 当前标签键：优先当前编辑标签所属的标签键，其次第一个已有取值的标签键，否则第一个标签键
  watch(
    tagList,
    () => {
      if (activeTag.value) {
        return;
      }
      const groupValue = props.groupValues?.[0];
      const groupTagValue = groupValue ? anyValueMap.value[String(groupValue.value)] : undefined;
      const groupTag = tagList.value.find((item) => String(item.value) === groupTagValue);
      const selectedTag = tagList.value.find((item) => selectedCountMap.value[item.value]);
      activeTagValue.value = String((groupTag || selectedTag || tagList.value[0])?.value ?? '');
    },
    {
      immediate: true,
    },
  );

  const handleActiveTag = (value: string | number) => {
    activeTagValue.value = String(value);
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
      latestValueMap[toggleValue] = {
        label: '',
        value: toggleValue,
      };
    }
    localValueMap.value = latestValueMap;

    // 按标签键、标签值的候选顺序输出，保证回显顺序稳定；任意值的文案为「任意值」
    const result: IValueItem[] = [];
    tagList.value.forEach((item) => {
      if (latestValueMap[String(item.value)]) {
        result.push({
          label: t('任意值'),
          value: item.value,
        });
      }
      (item.children || []).forEach((child) => {
        if (latestValueMap[String(child.value)]) {
          result.push({
            label: child.label,
            value: child.value,
          });
        }
      });
    });
    emits('change', result);
  };
</script>
<style lang="less">
  .cluster-tag-search-panel {
    padding-bottom: 8px;

    .cluster-tag-search-panel-result {
      flex-direction: column;
      overflow-y: auto;
    }

    .cluster-tag-search-panel-columns {
      display: flex;
      min-width: max-content;
      overflow: unset;
    }

    .cluster-tag-search-panel-keys {
      min-width: 120px;
      overflow-y: auto;
      flex: 0 1 auto;
    }

    .cluster-tag-search-panel-values {
      min-width: 160px;
      overflow-y: auto;
      border-left: 1px solid #dcdee5;
      flex: 1;
    }

    .cluster-tag-search-panel-key-name {
      flex: 1;
    }

    .cluster-tag-search-panel-key-count {
      padding: 0 6px;
      margin-left: 8px;
      line-height: 16px;
      color: #3a84ff;
      background: #e1ecff;
      border-radius: 2px;
    }

    .cluster-tag-search-panel-any {
      border-bottom: 1px solid #dcdee5;
    }

    .cluster-tag-search-panel-any-tag {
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

    .value-item.is-checked {
      color: #3a84ff;

      .cluster-tag-search-panel-any-tag {
        background: #3a84ff;
      }
    }

    .cluster-tag-search-panel-empty {
      padding: 8px 16px;
      color: #63656e;
      text-align: center;
    }
  }
</style>
