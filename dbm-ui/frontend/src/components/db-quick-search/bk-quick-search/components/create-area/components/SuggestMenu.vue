<template>
  <div
    ref="root"
    class="bk-quick-search-suggest-panel">
    <div
      v-for="(item, index) in renderList"
      :key="index"
      class="suggest-item"
      :class="{ active: activeIndex === index }"
      @click="handleChange(item)">
      <div class="suggest-item-label">{{ item.displayName || item.name }}:</div>
      <div class="suggest-item-value">
        {{ getValuesText(item.values) }}
      </div>
    </div>
    <!-- 关键字清空后面板处于收起动画中，不再提示「不支持搜索」 -->
    <div
      v-if="keyword && renderList.length < 1"
      class="bk-quick-search-suggest-panel-empty">
      {{ t('不支持搜索') }} "
      <span>
        {{ keyword }}
      </span>
      " {{ t('相关数据') }}
    </div>
  </div>
  <div
    key="submitTips"
    class="bk-quick-search-panel-footer">
    <div class="bk-quick-search-panel-submit-tips">
      <div class="action-tips">
        <div class="tag">
          <DbIcon type="up-big" />
        </div>
        <div class="tag">
          <DbIcon type="down-big" />
        </div>
        <span>{{ t('移动光标') }}</span>
      </div>
      <div class="action-tips">
        <div class="tag">Enter</div>
        <span>{{ t('选中') }}</span>
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import { comType } from '@components/db-quick-search/bk-quick-search/constants';
  import useMenuKeyboard from '@components/db-quick-search/bk-quick-search/hooks/useMenuKeyboard';
  import type { IValue, Props as ContextProps } from '@components/db-quick-search/bk-quick-search/Index.vue';
  import { BK_QUICK_SEARCH } from '@components/db-quick-search/bk-quick-search/Index.vue';
  import { calcNeedShowValueMenu, getValuesText } from '@components/db-quick-search/bk-quick-search/utils';

  import { isSearchKeywordMatch } from './value-menu/common/searchKeyword';

  interface Props {
    data: ContextProps['data'];
    keyword: string;
  }

  interface ISuggestion extends IValue {
    // 仅用于建议项展示分组上下文，不写入最终选中的 IValue
    displayName?: string;
  }

  type Emits = (e: 'change', value: IValue) => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const context = inject(BK_QUICK_SEARCH);

  const rootRef = useTemplateRef('root');

  // 配置了 remoteImmediate 的搜索项 id 与初始化请求结果的映射，请求返回前没有对应 key
  const remoteImmediateResultMap = shallowRef<Record<string, NonNullable<ContextProps['data'][number]['list']>>>({});

  // 等待 remoteImmediate 初始化请求返回，结果作为备选列表参与输入匹配
  watch(
    () => props.data,
    () => {
      remoteImmediateResultMap.value = {};
      props.data.forEach((dataItem) => {
        const request = context!.getRemoteImmediateRequest(dataItem);
        if (!request) {
          return;
        }
        request
          .then((data) => {
            // 配置变更后旧请求可能晚返回，不能覆盖新配置的候选
            if (context!.remoteImmediateListMap.get(dataItem.id)?.request !== request) {
              return;
            }
            // 整体替换触发 renderList 重新匹配
            remoteImmediateResultMap.value = {
              ...remoteImmediateResultMap.value,
              [dataItem.id]: data,
            };
          })
          // 请求失败由 bk-quick-search 移除缓存，这里不参与匹配即可
          .catch(_.noop);
      });
    },
    {
      immediate: true,
    },
  );

  const renderList = computed<ISuggestion[]>(() => {
    const valueList = context!.pasteParseMethod(props.keyword);
    const result: ISuggestion[] = [];

    if (valueList.length === 1) {
      const valueWord = valueList[0]!;
      props.data.forEach((dataItem) => {
        let dataList = dataItem.list;
        // 数据来自服务端，不支持自动匹配；配置了 remoteImmediate 时用初始化请求的结果当作备选列表匹配
        if (dataItem.remoteSearch || _.isFunction(dataItem.remoteMethod)) {
          dataList = dataItem.remoteImmediate ? remoteImmediateResultMap.value[dataItem.id] : undefined;
          if (!dataList) {
            return;
          }
        }
        // 从备选列表匹配
        if (_.isArray(dataList)) {
          dataList.forEach((childItem) => {
            const showAllLevels = Boolean(dataItem.props?.showAllLevels);
            if (
              dataItem.type &&
              [comType.CASCADER, comType.MULTIPLE_CASCADER].includes(dataItem.type as comType) &&
              dataItem.props?.checkStrictly &&
              isSearchKeywordMatch(childItem.label, valueWord)
            ) {
              result.push({
                id: dataItem.id,
                name: dataItem.name,
                values: [
                  {
                    label: childItem.label,
                    value: childItem.value,
                  },
                ],
              });
            }
            if (dataItem.type && [comType.MULTIPLE, comType.SINGLE].includes(dataItem.type as comType)) {
              // 匹配规则与值面板保持一致：不区分大小写，支持拼音
              if (isSearchKeywordMatch(childItem.label, valueWord)) {
                result.push({
                  id: dataItem.id,
                  name: dataItem.name,
                  values: [
                    {
                      label: childItem.label,
                      value: childItem.value,
                    },
                  ],
                });
              }
            }
            if (dataItem.type && [comType.CASCADER, comType.MULTIPLE_CASCADER].includes(dataItem.type as comType)) {
              (childItem.children ?? []).forEach((grandChildItem) => {
                // 分组场景（标签键 / 运行概况字段）同时按分组名匹配，并在建议项展示分组上下文
                const groupName = dataItem.getValueGroupName
                  ? dataItem.getValueGroupName({ label: grandChildItem.label, value: grandChildItem.value })
                  : '';
                if (
                  !isSearchKeywordMatch(grandChildItem.label, valueWord) &&
                  !(groupName && isSearchKeywordMatch(groupName, valueWord))
                ) {
                  return;
                }
                const suggestion: ISuggestion = {
                  id: dataItem.id,
                  name: dataItem.name,
                  values: [
                    {
                      // 与值面板、回显保持一致：showAllLevels 时 label 带上父级
                      label: showAllLevels ? `${childItem.label}/${grandChildItem.label}` : grandChildItem.label,
                      value: grandChildItem.value,
                    },
                  ],
                };
                if (groupName && !showAllLevels) {
                  suggestion.displayName = `${dataItem.name} › ${groupName}`;
                }
                result.push(suggestion);
              });
            }
          });
          return;
        }

        // 时间不支持直接输入
        let validatorResult = dataItem.type
          ? ![comType.DATE, comType.DATE_RANGE, comType.DATETIME, comType.DATETIME_RANGE].includes(
              dataItem.type as comType,
            )
          : true;

        if (_.isFunction(dataItem.validator) && dataItem.validator(valueWord) !== true) {
          validatorResult = false;
        }
        if (validatorResult) {
          result.push({
            id: dataItem.id,
            name: dataItem.name,
            values: [
              {
                label: valueWord,
                value: valueWord,
              },
            ],
          });
        }
      });
    }

    if (valueList.length > 1) {
      for (const dataItem of props.data) {
        if (calcNeedShowValueMenu(dataItem)) {
          continue;
        }
        let validatorResult = true;
        if (_.isFunction(dataItem.validator)) {
          validatorResult = _.every(valueList, (item) => dataItem.validator!(item) === true);
        }

        // 命中了一个可选项后不在检索后面的
        if (validatorResult) {
          result.push({
            id: dataItem.id,
            name: dataItem.name,
            values: valueList.map((item) => ({
              label: item,
              value: item,
            })),
          });
          break;
        }
      }
    }

    return result;
  });

  const handleChange = (value: ISuggestion) => {
    const suggestion = { ...value };
    delete suggestion.displayName;
    emits('change', suggestion);
  };

  const { activeIndex } = useMenuKeyboard(renderList, rootRef, (value) => {
    handleChange(value);
  });

  watch(
    renderList,
    () => {
      const defaultData = _.find(props.data, (item) => Boolean(item.default));
      if (!defaultData) {
        return;
      }
      const defaultValueIndex = _.findIndex(renderList.value, (item) => item.id === defaultData.id);
      if (defaultValueIndex > -1) {
        activeIndex.value = defaultValueIndex;
      }
    },
    {
      immediate: true,
    },
  );
</script>
<style lang="less">
  .bk-quick-search-suggest-panel {
    max-height: 350px;
    min-width: 230px;
    min-height: 32px;
    padding: 8px 0;
    overflow: hidden auto;
    font-size: 12px;
    pointer-events: all;

    .suggest-item {
      display: flex;
      height: 32px;
      max-width: 500px;
      padding: 0 12px;
      overflow: hidden;
      font-size: 12px;
      color: #63656e;
      white-space: nowrap;
      pointer-events: auto;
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

      .suggest-item-label {
        padding-right: 4px;
        font-weight: bold;
      }

      .suggest-item-value {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        pointer-events: auto;
      }
    }
  }

  .bk-quick-search-suggest-panel-empty {
    display: flex;
    max-width: 30vw;
    padding: 8px 16px;
    overflow: hidden;
    color: #63656e;
    text-align: center;
    white-space: nowrap;

    span {
      display: inline-flex;
      flex: 0 1 auto;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  }
</style>
