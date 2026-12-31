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

<template>
  <div
    class="bk-editable-table"
    @click.capture="handleUserChange">
    <div
      ref="table"
      class="bk-editable-table-wrapper"
      @scroll="handleContentScroll">
      <table>
        <RenderHeader
          :column-list="columnList"
          :column-size-config="columnSizeConfig"
          @mousedown="handleMouseDown"
          @mouseleave="handleMouseLeave"
          @mousemove="handleMouseMove" />
        <tbody class="bk-editable-table-body">
          <slot />
        </tbody>
      </table>
      <div
        v-if="slots.empty"
        class="bk-editable-table-empty">
        <slot name="empty" />
      </div>
    </div>
    <div class="bk-editable-table-fixed-wrapper">
      <div
        class="bk-editable-table-fixed-left"
        :style="leftFixedStyles" />
      <div
        class="bk-editable-table-fixed-right"
        :style="rightFixedStyles" />
    </div>
    <div
      ref="resizePlaceholder"
      class="bk-editable-column-resize" />

    <div class="bk-edit-table-scroll">
      <div
        ref="scrollX"
        class="bk-edit-table-scroll-x"
        :class="{
          'is-show': isShowScrollX,
        }"
        @scroll="handleScrollX">
        <div
          class="bk-edit-table-scroll-x-inner"
          :style="{
            width: tableWidth === 'auto' ? 'auto' : `${tableWidth}px`,
          }">
          &nbsp;
        </div>
        &nbsp;
      </div>
    </div>
  </div>
</template>
<script lang="ts">
  import _ from 'lodash';
  import type { ComponentInternalInstance, InjectionKey, Ref, VNode } from 'vue';

  import { useEventBus } from '@hooks';

  import { markSourceChanged, popoverInjectKey, popoverShowInjectKey, releaseSourceChanged } from '@utils';

  import Column, { type IColumnElement, type IContext as IColumnContext } from './Column.vue';
  import RenderHeader from './component/render-header/Index.vue';
  import Block from './edit/Block.vue';
  import DatePicker from './edit/DatePicker.vue';
  import Input from './edit/Input.vue';
  import Select from './edit/Select.vue';
  import TagInput from './edit/TagInput.vue';
  import Textarea from './edit/Textarea.vue';
  import TimePicker from './edit/TimePicker.vue';
  import useResize from './hooks/use-resize';
  import useRowspan, { type IRowspanTask } from './hooks/use-rowspan';
  import useScroll from './hooks/use-scroll';
  import Row from './Row.vue';
  import { type IRule } from './types';
  import useColumn from './useColumn';
  import useTable from './useTable';

  /* eslint-disable vue/no-unused-properties */
  export interface Props {
    model: Record<string, any>[];
    rules?: Record<string, IRule[]>;
    validateDelay?: number;
  }

  export type Emits = (e: 'validate', property: string, result: boolean, message: string) => boolean;

  export interface Slots {
    default: () => VNode;
    empty?(): VNode;
  }

  export interface Expose {
    clearValidate: () => void;
    validate: () => Promise<boolean>;
    validateByColumnIndex: (row: number | number[]) => Promise<boolean>;
    validateByField: (field: string | string[], rowIndex?: number | number[]) => Promise<boolean>;
    validateByRowIndex: (row: number | number[]) => Promise<boolean>;
    viewError: (errorList: { errors: string; field: string; row_key: string | number }[]) => void;
  }

  export const tableInjectKey: InjectionKey<
    {
      columnSizeConfig: Ref<Record<string, { renderWidth: number }>>;
      emits: Emits;
      fixedLeft: Ref<boolean>;
      fixedRight: Ref<boolean>;
      getAllColumnList: () => IColumnContext[][];
      getColumnRelateRowIndexByInstance: (columnInstance: ComponentInternalInstance) => number;
      props: Props;
      pushRowspanTask: (task: IRowspanTask) => void;
      registerRow: (rowColumnList: IColumnContext[], rowElement: HTMLElement) => void;
      removeRowspanTask: (run: IRowspanTask['run']) => void;
      runRowspanTask: () => void;
      unregisterRow: (rowColumnList: IColumnContext[]) => void;
      updateRow: () => void;
    } & Expose
  > = Symbol.for('bk-editable-table');

  export { Block, Column, DatePicker, Input, Row, Select, TagInput, Textarea, TimePicker, useColumn, useTable };

  export const getColumnCount = (() => {
    let count = 0;
    return () => count++;
  })();
</script>
<script setup lang="ts">
  defineOptions({
    name: 'EditableTable',
  });

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const slots = defineSlots<Slots>();

  const eventBus = useEventBus();

  const tableRef = useTemplateRef<HTMLElement>('table');
  const scrollXRef = useTemplateRef<HTMLElement>('scrollX');
  const resizePlaceholderRef = useTemplateRef<HTMLElement>('resizePlaceholder');
  const tableWidth = ref<'auto' | number>('auto');

  const columnList = shallowRef<IColumnContext[]>([]);
  const rowList = shallowRef<IColumnContext[][]>([]);

  const isShowScrollX = ref(true);
  const isUserChange = ref(false);
  // 用户第一次点击时的表格快照：重置/回填回快照、或仅重新赋值同值时不标脏
  let baselineModel: Record<string, any>[] | undefined;
  // 本表格在离开确认里的编辑来源：卸载时只撤销自己这一份，页面其它表单 / 表格的编辑状态不受影响
  const changeSource = Symbol('editable-table');
  // 是否渲染在 DbSideslider / DbDialog 内
  const isInPopover = inject(popoverInjectKey, false);

  const { columnSizeConfig, handleMouseDown, handleMouseLeave, handleMouseMove } = useResize(
    tableRef,
    resizePlaceholderRef,
    columnList,
  );
  const { fixedLeft, fixedRight, initalScroll, leftFixedStyles, rightFixedStyles } = useScroll(tableRef);
  const { pushRowspanTask, removeRowspanTask, runRowspanTask } = useRowspan();

  watch(
    columnSizeConfig,
    () => {
      nextTick(() => {
        if (!tableRef.value) {
          return;
        }
        tableWidth.value = tableRef.value.scrollWidth;
        scrollXRef.value!.scrollLeft = tableRef.value!.scrollLeft;
        // 重新计算滚动显示状态
        isShowScrollX.value = false;
        setTimeout(() => {
          if (scrollXRef.value) {
            isShowScrollX.value = scrollXRef.value.offsetWidth + 2 < scrollXRef.value.scrollWidth;
          }
        });
        initalScroll();
      });
    },
    {
      deep: true,
      immediate: true,
    },
  );

  watch(
    () => props.model,
    () => {
      if (isUserChange.value) {
        if (baselineModel && _.isEqual(toRaw(props.model), baselineModel)) {
          releaseSourceChanged(changeSource);
        } else {
          // 弹层内的修改由弹层管理；页面上的修改在弹层打开期间（如弹层提交后回填）也要记到页面状态上
          markSourceChanged(changeSource, isInPopover);
        }
      }
      eventBus.emit('editable-table-model-change');
    },
    {
      deep: true,
    },
  );

  const handleUserChange = (event: MouseEvent) => {
    // 滚动时会调用 table.click() 收起浮层，这类脚本派发的点击不算用户操作
    if (!event.isTrusted) {
      return;
    }
    if (!isUserChange.value) {
      baselineModel = _.cloneDeep(toRaw(props.model));
      isUserChange.value = true;
    }
  };

  // 已注册行对应的 tr，用于按 DOM 先后关系确定行序
  const rowElementMap = new WeakMap<IColumnContext[], HTMLElement>();

  // 行的注册顺序不一定与 DOM 顺序一致（整表替换时 Vue 从后往前挂载新行），按 DOM 先后关系插入保证行序正确。
  // 不能直接拿 DOM 下标当插入位置：逆序挂载时已注册的行数少于 DOM 中的行数，下标会越界追加到末尾
  /**
   * 弹层内容不随关闭卸载时（render-directive 为 show），关闭时清掉本次的操作标记，下次打开时重置表格数据不算用户修改。
   * 不放在打开时清：调用方打开时重置数据的 watch 先于弹层 props 更新执行，那时标记还没清
   */
  const popoverShow = inject(popoverShowInjectKey, undefined);
  if (popoverShow) {
    watch(popoverShow, (isShow) => {
      if (!isShow) {
        isUserChange.value = false;
        baselineModel = undefined;
        releaseSourceChanged(changeSource);
      }
    });
  }

  // 行的注册顺序不一定与 DOM 顺序一致，按 DOM 位置插入保证行序正确
  const registerRow = (rowColumnList: IColumnContext[], rowElement: HTMLElement) => {
    rowElementMap.set(rowColumnList, rowElement);
    const latestRowList = [...rowList.value];
    // 找到第一个排在新行之后的已注册行
    const index = latestRowList.findIndex((item) => {
      const itemEl = rowElementMap.get(item);
      return Boolean(itemEl && rowElement.compareDocumentPosition(itemEl) & Node.DOCUMENT_POSITION_FOLLOWING);
    });
    if (index > -1) {
      latestRowList.splice(index, 0, rowColumnList);
    } else {
      latestRowList.push(rowColumnList);
    }
    rowList.value = latestRowList;
  };

  const updateRow = _.throttle(() => {
    columnList.value = rowList.value.length > 0 ? [...rowList.value[0]!] : [];
  }, 20);

  const unregisterRow = (rowColumnList: IColumnContext[]) => {
    rowList.value = rowList.value.filter((row) => row !== rowColumnList);
    // 删行可能只是原地 splice model，不会触发 Column 的重算；
    // runRowspanTask 延后到本轮渲染结束后执行，届时整行的列已卸载完成
    runRowspanTask();
  };

  const getColumnRelateRowIndexByInstance = (columnInstance: ComponentInternalInstance) =>
    _.findIndex(rowList.value, (rowColumnList) =>
      _.some(rowColumnList, (column) => column.instance === columnInstance),
    );

  const handleScrollX = _.throttle((event: Event) => {
    tableRef.value!.scrollLeft = (event.target as Element)!.scrollLeft;
  }, 30);

  const handleContentScroll = _.throttle((event: Event) => {
    scrollXRef.value!.scrollLeft = (event.target as Element)!.scrollLeft;
    tableRef.value?.click();
  }, 30);

  // 与 DbForm 的验证协议保持一致：任一单元格验证不通过时 reject，全部通过 resolve(true)
  const validateColumnList = (validateColumn: IColumnContext[]) =>
    Promise.all(validateColumn.map((column) => column.validate())).then(() => true);

  const validate = () => validateColumnList(_.flatten(rowList.value));

  const validateByRowIndex = (rowIndex: number | number[]) => {
    const rowIndexList = Array.isArray(rowIndex) ? rowIndex : [rowIndex];

    const columnList = rowIndexList.reduce<IColumnContext[]>((result, index) => {
      result.push(...(rowList.value[index] || []));
      return result;
    }, []);

    return validateColumnList(columnList);
  };

  const validateByColumnIndex = (columnIndex: number | number[]) => {
    const columnIndexList = Array.isArray(columnIndex) ? columnIndex : [columnIndex];

    const columnList = rowList.value.reduce<IColumnContext[]>((result, rowItem) => {
      columnIndexList.forEach((index) => {
        const column = rowItem[index];
        if (column) {
          result.push(column);
        }
      });
      return result;
    }, []);

    return validateColumnList(columnList);
  };

  // rowIndex 可选：只校验指定行的这些字段，不传时校验整列
  const validateByField = (field: string | string[], rowIndex?: number | number[]) => {
    const fieldList = Array.isArray(field) ? field : [field];
    const rowIndexList = rowIndex === undefined ? undefined : _.castArray(rowIndex);

    const columnList = rowList.value.reduce<IColumnContext[]>((result, rowItem, index) => {
      if (rowIndexList && !rowIndexList.includes(index)) {
        return result;
      }
      fieldList.forEach((field) => {
        rowItem.forEach((column) => {
          if (column.props.field && column.props.field === field) {
            result.push(column);
          }
        });
      });
      return result;
    }, []);

    return validateColumnList(columnList);
  };

  const clearValidate = () => {
    _.flatten(rowList.value).forEach((column) => column.clearValidate());
  };

  // 批量录入填充表格数据后触发整表校验，等数据回填、行重新注册完成后再执行
  eventBus.on('editable-table-validate', () => {
    setTimeout(() => {
      // 校验不通过 reject(false)，此处仅用于展示错误态，无需处理
      validate().catch(() => {});
    }, 200);
  });

  const viewError = (errorList: Parameters<Expose['viewError']>[0]) => {
    // 展示新的错误前清理上一次遗留的错误态
    clearValidate();
    // 后端校验无法保证 row index 的正确性，需要通过 row key 来标记每一行数据
    // 优先通过 props.model 将 row key 转换成 row index，同一行可能有多个字段的错误
    const errorRowKeyMap = _.groupBy(errorList, 'row_key');
    const errorRowIndexMap = props.model.reduce<Record<string, typeof errorList>>((result, item, index) => {
      if (item?.row_key && errorRowKeyMap[item.row_key]) {
        Object.assign(result, {
          [index]: errorRowKeyMap[item.row_key],
        });
      }
      return result;
    }, {});
    const allRowList = Array.from(tableRef.value!.querySelectorAll('tbody.bk-editable-table-body > tr') || []);

    Object.keys(errorRowIndexMap).forEach((rowIndex) => {
      const rowEle = allRowList[Number(rowIndex)];
      if (!rowEle) {
        return;
      }
      Array.from(rowEle.querySelectorAll('td.bk-editable-table-body-column') || []).forEach((tdEle) => {
        // eslint-disable-next-line no-underscore-dangle
        const getColumnInstance = (tdEle as IColumnElement).__getCurrentInstance__;
        if (!_.isFunction(getColumnInstance)) {
          return;
        }
        const columnInstance = getColumnInstance();
        if (!columnInstance) {
          return;
        }
        // 单元格按 idMark 匹配，不匹配的字段错误会被忽略
        errorRowIndexMap[rowIndex]!.forEach((errorInfo) => {
          columnInstance.exposeProxy?.viewError(errorInfo.errors, errorInfo.field);
        });
      });
    });
  };

  provide(tableInjectKey, {
    clearValidate,
    columnSizeConfig,
    emits,
    fixedLeft,
    fixedRight,
    getAllColumnList: () => rowList.value,
    getColumnRelateRowIndexByInstance,
    props,
    pushRowspanTask,
    registerRow,
    removeRowspanTask,
    runRowspanTask,
    unregisterRow,
    updateRow,
    validate,
    validateByColumnIndex,
    validateByField,
    validateByRowIndex,
    viewError,
  });

  onBeforeUnmount(() => {
    // 节流的末次调用会在卸载后访问已置空的 ref
    handleScrollX.cancel();
    handleContentScroll.cancel();
    releaseSourceChanged(changeSource);
  });

  defineExpose<Expose>({
    clearValidate,
    validate,
    validateByColumnIndex,
    validateByField,
    validateByRowIndex,
    viewError,
  });
</script>
<style lang="less">
  .bk-editable-table {
    --table-scroll-z-index: 200;
    --table-fixed-wrapper-z-index: 300;
    --table-border-color: #c4c6cc;
    --column-head-backgroud-color: #f0f1f5;
    --column-head-hover-backgroud-color: #eaebf0;
    --column-background-color: #fff;

    position: relative;
    transform: translate(0);

    &::before {
      position: absolute;
      z-index: 9;
      pointer-events: none;
      border-right: 1px solid var(--table-border-color);
      border-left: 1px solid var(--table-border-color);
      content: '';
      inset: 0;
    }

    .bk-editable-table-wrapper {
      overflow: scroll hidden;

      &::-webkit-scrollbar {
        width: 0;
        height: 0;
      }

      .bk-editable-table-empty {
        display: flex;
        justify-content: center;
        align-items: center;
      }
    }

    table {
      width: 100%;
      text-align: left;
      table-layout: fixed;
    }

    tbody {
      tr {
        td {
          &::before {
            top: -1px;
          }
        }
      }
    }

    th,
    td {
      position: relative;
      z-index: 0;
      font-size: 12px;
      font-weight: normal;

      &::before {
        position: absolute;
        z-index: 99999;
        pointer-events: none;
        border: 1px solid var(--table-border-color);
        content: '';
        inset: 0;
      }

      &:nth-child(n + 2) {
        &::before {
          left: -1px;
        }
      }

      &.fixed-left-column {
        position: sticky;
        left: 0;
      }

      &.fixed-right-column {
        position: sticky;
        right: 0;
      }
    }

    th {
      padding: 0 10px;
      color: #313238;
      background-color: var(--column-head-backgroud-color);

      &.fixed-left-column,
      &.fixed-right-column {
        z-index: 9;
        background-color: var(--column-head-backgroud-color);
      }

      &:hover {
        background-color: var(--column-head-hover-backgroud-color);
      }
    }

    td {
      padding: 0;
      background: var(--column-background-color);
    }

    &:hover {
      .bk-edit-table-scroll-x {
        opacity: 100%;
      }
    }
  }

  .bk-editable-table-fixed-wrapper {
    position: absolute;
    overflow: hidden;
    pointer-events: none;
    inset: 0;
  }

  .bk-editable-table-fixed-left {
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: var(--table-fixed-wrapper-z-index);
    overflow-x: hidden;
    pointer-events: none;
    box-shadow: 8px 0 10px -5px rgb(0 0 0 / 12%);
  }

  .bk-editable-table-fixed-right {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: var(--table-fixed-wrapper-z-index);
    pointer-events: none;
    box-shadow: -8px 0 10px -5px rgb(0 0 0 / 12%);
  }

  .bk-editable-column-resize {
    position: absolute;
    top: 0;
    bottom: 0;
    display: none;
    width: 1px;
    background: #dfe0e5;
  }

  .bk-edit-table-scroll-x {
    position: absolute;
    right: 1px;
    bottom: 0;
    left: 1px;
    z-index: var(--table-scroll-z-index);
    height: 14px;
    overflow: scroll hidden;
    cursor: pointer;
    opacity: 0%;
    visibility: hidden;
    transition: 0.15s;

    &.is-show {
      visibility: visible;
    }

    &::-webkit-scrollbar {
      height: 3px;
      transition: 0.15s;
    }

    &::-webkit-scrollbar-thumb {
      background-color: rgb(151 155 165 / 80%);
      border-radius: 2px;
    }

    &:hover {
      &::-webkit-scrollbar {
        height: 14px;
      }

      &::-webkit-scrollbar-thumb {
        background-color: rgb(151 155 165 / 90%);
        border-radius: 7px;
      }
    }
  }
</style>
