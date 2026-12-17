/*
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
 */

import { Popover } from 'bkui-vue';
import _ from 'lodash';
import {
  Comment,
  defineComponent,
  getCurrentInstance,
  type Reactive,
  type Ref,
  ref,
  shallowReactive,
  type UnwrapRef,
  useSlots,
} from 'vue';
import { useI18n } from 'vue-i18n';

import DbIcon from '@components/db-icon/index';
import Checkbox from '@components/tdesign-ui/checkbox';
import Radio from '@components/tdesign-ui/radio';
import { TableColumn } from '@components/tdesign-ui/table';

import { type Exposes, type Props } from '../IndexNew.vue';

import { type Pagination } from './use-pagination.ts';

export const useSelect = (
  props: Props,
  tableData: Ref<{ results: Record<string, any>[] }>,
  pagination: Reactive<Pagination>,
  options?: { callback: () => void },
) => {
  const { t } = useI18n();
  const currentInstance = getCurrentInstance();
  const slots = useSlots();

  // 按 key 追踪：勾选单元格只读自己那一行的 key，勾选一行只让该行重渲染
  // 用 shallowReactive：行对象按原样存取（代理仍是代理、原始对象仍是原始对象），selection emit 出去的行与整体替换时一致
  const selectedRowMap = shallowReactive<Record<string | number, Record<any, any>>>({});
  const isWholeChecked = ref(false);

  // 按 key 同步已选集合：只有读到这个 key 的行会失效，取值语义与整体替换一致
  const syncSelectedRowMap = (next: Record<string | number, Record<any, any>>) => {
    Object.keys(selectedRowMap).forEach((key) => {
      if (!(key in next)) {
        delete selectedRowMap[key];
      }
    });
    Object.keys(next).forEach((key) => {
      selectedRowMap[key] = next[key];
    });
  };

  // 整表重建的入口（页内全选、默认选中同步）：先清空再写入，保持 key 顺序与整体替换一致
  const rebuildSelectedRowMap = (next: Record<string | number, Record<any, any>>) => {
    Object.keys(selectedRowMap).forEach((key) => {
      delete selectedRowMap[key];
    });
    syncSelectedRowMap(next);
  };

  const isOnlyOnePage = computed(() => Math.ceil(pagination.count / pagination.limit) < 2);

  // 是否本页全选
  const isCurrentPageAllSelected = computed(() => {
    if (isWholeChecked.value) {
      return false;
    }
    if (tableData.value.results.length < 1) {
      return false;
    }
    const selectedMap = { ...selectedRowMap };
    // 整页都不可选时没有可勾选的行，不能视为全选
    let hasSelectableRow = false;
    // eslint-disable-next-line @typescript-eslint/prefer-for-of
    for (let i = 0; i < tableData.value.results.length; i++) {
      if (props.disableSelectMethod && props.disableSelectMethod(tableData.value.results[i])) {
        continue;
      }
      hasSelectableRow = true;
      if (!selectedMap[_.get(tableData.value.results[i], props.rowKey)]) {
        return false;
      }
    }
    return hasSelectableRow;
  });

  const handleTogglePageSelect = (checked: boolean) => {
    const selectedMap = {} as UnwrapRef<typeof selectedRowMap>;
    tableData.value.results.forEach((dataItem: any) => {
      if (checked) {
        if (!props.disableSelectMethod?.(dataItem)) {
          selectedMap[_.get(dataItem, props.rowKey)] = dataItem;
        }
      } else {
        delete selectedMap[_.get(dataItem, props.rowKey)];
      }
    });
    isWholeChecked.value = false;
    rebuildSelectedRowMap(selectedMap);
    options?.callback();
  };

  // 默认为跨页全选；如果只有一页, 则直接本页全选
  const handleWholeSelect = () => {
    if (isOnlyOnePage.value) {
      handleTogglePageSelect(true);
      return;
    }
    (currentInstance!.exposeProxy as Exposes).fetchAllData().then((results) => {
      const selectedMap = { ...selectedRowMap };
      results.forEach((dataItem: any) => {
        if (props.disableSelectMethod?.(dataItem)) {
          return;
        }
        selectedMap[_.get(dataItem, props.rowKey)] = dataItem;
      });
      syncSelectedRowMap(selectedMap);
      isWholeChecked.value = true;
      options?.callback();
    });
  };

  const handleSelect = (rowData: Record<string, any>) => {
    if (props.selectSingle) {
      syncSelectedRowMap({});
    }
    const selectedMap = { ...selectedRowMap };
    if (selectedMap[_.get(rowData, props.rowKey)]) {
      delete selectedMap[_.get(rowData, props.rowKey)];
    } else {
      selectedMap[_.get(rowData, props.rowKey)] = rowData;
    }
    isWholeChecked.value = false;
    syncSelectedRowMap(selectedMap);
    options?.callback();
  };

  const handleClearWholeSelect = () => {
    syncSelectedRowMap({});
    isWholeChecked.value = false;
    options?.callback();
  };

  const isSelectPlanVisible = computed(() => !props.selectSingle && !isOnlyOnePage.value && props.showSelectAllPage);

  const selectColumn = defineComponent({
    setup() {
      return () => (
        <TableColumn
          colKey='row-select'
          fixed='left'
          resizable={false}
          width={isSelectPlanVisible.value ? 60 : 32}>
          {{
            default: ({ row }: { row: any }) => {
              const selectDisabled = props.disableSelectMethod ? props.disableSelectMethod(row) : false;
              const slotNodes = selectDisabled && slots.disableSelectTip ? slots.disableSelectTip({ row }) : undefined;
              const validTipNodes = Array.isArray(slotNodes)
                ? slotNodes.filter((node) => node && node.type !== Comment)
                : slotNodes;
              const hasCustomTip = Array.isArray(validTipNodes) ? validTipNodes.length > 0 : Boolean(validTipNodes);
              // 开启行点击选中时，勾选框自身的点击不能再冒泡到行，否则两次切换互相抵消
              const stopRowClick = props.rowClickSelectable ? (e: Event) => e.stopPropagation() : undefined;
              const selectControl = props.selectSingle ? (
                <Radio
                  disabled={Boolean(selectDisabled)}
                  label={() => true}
                  modelValue={Boolean(selectedRowMap[_.get(row, props.rowKey)])}
                  style='width: 16px; height: 16px;line-height: 0;display: block;'
                  onChange={() => handleSelect(row)}
                />
              ) : (
                <Checkbox
                  disabled={Boolean(selectDisabled)}
                  modelValue={Boolean(selectedRowMap[_.get(row, props.rowKey)])}
                  style='width: 16px; height: 16px;'
                  onChange={() => handleSelect(row)}
                />
              );

              if (hasCustomTip) {
                return (
                  <Popover
                    v-slots={{
                      content: () => validTipNodes,
                      default: () => <span onClick={stopRowClick}>{selectControl}</span>,
                    }}
                    offset={8}
                    placement='top'
                    popover-delay={[300, 100]}
                    theme='dark db-table-disable-select-tip'
                    trigger='hover'
                  />
                );
              }

              return (
                <span
                  v-bk-tooltips={{
                    content: _.isString(selectDisabled) ? selectDisabled : t('禁止选择'),
                    disabled: !selectDisabled,
                  }}
                  onClick={stopRowClick}>
                  {selectControl}
                </span>
              );
            },
            title: () =>
              !props.selectSingle && (
                <div class='db-table-select-cell'>
                  {isWholeChecked.value ? (
                    <div
                      class='db-table-whole-check'
                      onClick={handleClearWholeSelect}
                    />
                  ) : (
                    <>
                      {isCurrentPageAllSelected.value ? (
                        <Checkbox
                          key='page'
                          modelValue={true}
                          style='width: 16px;'
                          onChange={handleTogglePageSelect}
                        />
                      ) : (
                        <Checkbox
                          key='all'
                          style='width: 16px;'
                          onChange={handleWholeSelect}
                        />
                      )}
                    </>
                  )}
                  {isSelectPlanVisible.value && (
                    <Popover
                      v-slots={{
                        content: () => (
                          <div class='db-table-select-plan'>
                            <div
                              class={`plan-item ${isCurrentPageAllSelected.value ? 'is-selected' : ''}`}
                              onClick={() => handleTogglePageSelect(true)}>
                              {t('本页全选')}
                            </div>
                            <div
                              class={`plan-item ${isWholeChecked.value ? 'is-selected' : ''}`}
                              onClick={handleWholeSelect}>
                              {t('跨页全选')}
                            </div>
                          </div>
                        ),
                        default: () => (
                          <DbIcon
                            class='select-menu-flag'
                            type='down-big'
                          />
                        ),
                      }}
                      arrow={false}
                      click-content-auto-hide={true}
                      placement='bottom-start'
                      theme='light db-table-select-menu'
                      trigger='click'
                    />
                  )}
                </div>
              ),
          }}
        </TableColumn>
      );
    },
  });

  return {
    handleClearWholeSelect,
    handleSelect,
    isWholeChecked,
    rebuildSelectedRowMap,
    selectColumn,
    selectedRowMap,
  };
};
