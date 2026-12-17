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
  <div
    class="dbm-popover-copy"
    role="table-cell-operation">
    <DbIcon
      ref="copyRootRef"
      :class="{ 'is-active': isActive }"
      style="font-size: 16px"
      type="copy" />
    <div style="display: none">
      <div
        ref="popRef"
        class="dbm-popover-copy-panel">
        <slot />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
  import tippy, { type Instance, type SingleTarget } from 'tippy.js';

  type Emits = (e: 'toogle-show', value: boolean) => void;

  const emits = defineEmits<Emits>();

  let tippyIns: Instance;
  let triggerEl: HTMLElement | null = null;
  const isActive = ref(false);
  const copyRootRef = ref();
  const popRef = ref();

  // 首次触发时才创建实例并立即展示：表格里每个单元格都有一份，避免挂载时为几百个图标各建一个 tippy 实例
  const createTippyIns = () => {
    if (tippyIns) {
      return;
    }

    tippyIns = tippy(copyRootRef.value.$el as SingleTarget, {
      allowHTML: true,
      appendTo: () => document.body,
      content: popRef.value,
      delay: [200, 0],
      hideOnClick: true,
      interactive: true,
      maxWidth: 'none',
      onHide() {
        isActive.value = false;
        emits('toogle-show', false);
      },
      onShow() {
        isActive.value = true;
        emits('toogle-show', true);
      },
      placement: 'top',
      showOnCreate: true,
      theme: 'light',
      trigger: 'mouseenter click',
      zIndex: 999,
    });
  };

  onMounted(() => {
    // 监听器先于 tippy 自身的监听器注册，创建出的实例不会重复响应这一次事件
    triggerEl = copyRootRef.value.$el as HTMLElement;
    triggerEl.addEventListener('mouseenter', createTippyIns);
    triggerEl.addEventListener('click', createTippyIns);
  });

  onBeforeUnmount(() => {
    triggerEl?.removeEventListener('mouseenter', createTippyIns);
    triggerEl?.removeEventListener('click', createTippyIns);
    triggerEl = null;

    if (tippyIns) {
      tippyIns.hide();
      tippyIns.unmount();
      tippyIns.destroy();
    }
  });
</script>

<style lang="less">
  .dbm-popover-copy {
    display: inline-block;
    color: #3a84ff;

    .is-active {
      display: inline-block !important;
    }
  }

  .dbm-popover-copy-panel {
    padding: 5px 9px;

    & > * {
      position: relative;
      display: inline-block;
      padding: 0 4px;
      font-size: 12px;
      line-height: 24px;
      color: #3a84ff;
      vertical-align: middle;
      cursor: pointer;
      border-radius: 2px;

      &:hover {
        background-color: #f0f1f5;
      }

      &:nth-child(n + 2) {
        margin-left: 9px;

        &::before {
          position: absolute;
          top: 3px;
          left: -5px;
          display: inline-block;
          width: 1px;
          height: 18px;
          vertical-align: middle;
          background-color: #f0f1f5;
          content: '';
        }
      }
    }
  }
</style>
