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
  <BkForm
    ref="dbFormRef"
    :form-type="formType"
    :model="model"
    v-bind="$attrs"
    @click.capture="handleUserChange">
    <slot />
  </BkForm>
</template>

<script setup lang="ts">
  import { cloneDeep, debounce, isEqual } from 'lodash';

  import { markSourceChanged, popoverInjectKey, popoverShowInjectKey, releaseSourceChanged } from '@utils';

  export interface Props {
    autoLabelWidth?: boolean;
    formType?: 'default' | 'vertical';
    model?: Record<string, any>;
    scrollAlignToTop?: boolean;
  }

  defineOptions({
    name: 'DbForm',
  });

  const props = withDefaults(defineProps<Props>(), {
    autoLabelWidth: false,
    formType: 'default',
    model: () => ({}),
    scrollAlignToTop: true,
  });

  const dbFormRef = ref();

  // 是否渲染在 DbSideslider / DbDialog 内
  const isInPopover = inject(popoverInjectKey, false);
  // 本表单在离开确认里的编辑来源：卸载时只撤销自己这一份，页面其它表单 / 表格的编辑状态不受影响
  const changeSource = Symbol('db-form');

  /** 用户主动操作变更表单 */
  const isUserChange = ref(false);
  // 用户第一次点击时的表单快照：重置/回填回快照、或仅重新赋值同值时不标脏
  let baselineModel: Record<string, any> | undefined;

  const handleUserChange = (event: MouseEvent) => {
    // 滚动表格等脚本派发的点击不算用户操作
    if (!event.isTrusted) {
      return;
    }
    if (!isUserChange.value) {
      baselineModel = cloneDeep(toRaw(props.model));
      isUserChange.value = true;
    }
  };

  watch(
    () => props.model,
    () => {
      if (!isUserChange.value || !baselineModel) {
        return;
      }
      if (isEqual(toRaw(props.model), baselineModel)) {
        releaseSourceChanged(changeSource);
        return;
      }
      // 弹层内的修改由弹层管理；页面上的修改在弹层打开期间（如弹层提交后回填）也要记到页面状态上
      markSourceChanged(changeSource, isInPopover);
    },
    { deep: true },
  );

  /**
   * 弹层内容不随关闭卸载时（render-directive 为 show），关闭时清掉本次的操作标记，下次打开时重置表单数据不算用户修改。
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

  const getCssStyle = (el: HTMLElement, prop: string) => window.getComputedStyle(el, null).getPropertyValue(prop);
  const calcLableWidth = () => {
    const formWrapper = dbFormRef.value?.$el as HTMLFormElement;
    if (formWrapper) {
      const labels: HTMLDivElement[] = Array.from(formWrapper.querySelectorAll('.bk-form-label'));
      const div = document.createElement('div');
      div.style.position = 'fixed';
      div.style.zIndex = '-99999';
      div.style.visibility = 'hidden';
      div.style.whiteSpace = 'nowrap';
      document.body.appendChild(div);

      let maxWidth = 150;
      for (const label of labels) {
        div.style.fontSize = getCssStyle(label, 'font-size') || '14px';
        div.style.fontWeight = getCssStyle(label, 'font-weight') || 'normal';
        div.textContent = label.textContent;
        const paddingRight = getCssStyle(label, 'padding-right') || '0';
        const width = getCssStyle(div, 'width');
        maxWidth = Math.max(maxWidth, parseFloat(width) + parseFloat(paddingRight));
      }
      document.body.removeChild(div);

      maxWidth = Math.ceil(maxWidth);

      for (const label of labels) {
        label.style.width = `${maxWidth}px`;
        const content = label.parentElement?.getElementsByClassName?.('bk-form-content')?.[0] as HTMLDivElement;
        if (content) {
          content.style.marginLeft = `${maxWidth}px`;
        }
      }
    }
  };

  onMounted(() => {
    if (props.autoLabelWidth) {
      calcLableWidth();

      const observer = new MutationObserver(debounce(calcLableWidth, 40));

      observer.observe(dbFormRef.value.$el, {
        childList: true,
        subtree: true,
      });

      onBeforeMount(() => {
        observer.disconnect();
      });
    }
  });

  onBeforeUnmount(() => {
    releaseSourceChanged(changeSource);
  });

  defineExpose({
    clearValidate: () => dbFormRef.value.clearValidate(),
    validate: (fields?: string | Array<string>) =>
      dbFormRef.value.validate(fields).catch((error: Error) => {
        const errorItemEl = dbFormRef.value.$el.querySelector('.bk-form-item.is-error');
        if (errorItemEl) {
          errorItemEl.scrollIntoView(props.scrollAlignToTop);
        }
        return Promise.reject(error);
      }),
  });
</script>
