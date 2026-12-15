<template>
  <div class="text-overflow-layout">
    <div
      v-if="slots.prepend"
      class="layout-prepend">
      <slot name="prepend" />
    </div>
    <div
      ref="contentRef"
      v-bk-tooltips="{
        content: overflowTips,
        disabled: !overflowTips,
        extCls: 'text-overflow-layout-tooltips',
      }"
      class="layout-content">
      <div>
        <slot />
      </div>
    </div>
    <div
      v-if="slots.append"
      class="layout-append">
      <slot name="append" />
    </div>
  </div>
</template>
<script setup lang="ts">
  import { useResizeObserver } from '@vueuse/core';

  interface Props {
    content?: string;
  }

  const props = defineProps<Props>();

  const slots = defineSlots<
    Partial<{
      append(): any;
      default(): any;
      prepend(): any;
    }>
  >();

  const contentRef = ref<HTMLElement>();

  const overflowTips = ref('');

  // 直接读取文本节点已渲染的矩形判断溢出，不插入临时 DOM，避免在 ResizeObserver 回调里触发强制同步布局
  const checkContentOverflow = (contentEl: HTMLElement, boxWidth: number) => {
    const walker = document.createTreeWalker(contentEl, NodeFilter.SHOW_TEXT);
    let minLeft = Infinity;
    let maxRight = -Infinity;
    let textNode = walker.nextNode();
    while (textNode) {
      const text = textNode.textContent;
      const parentEl = textNode.parentElement;
      if (text?.trim() && parentEl) {
        const style = window.getComputedStyle(parentEl);
        if (style.display !== 'none' && style.visibility !== 'hidden') {
          const range = document.createRange();
          range.selectNodeContents(textNode);
          // DOMRectList 规范上只保证是 array-like，用 Array.from 而不是直接 for-of，不依赖运行时 Symbol.iterator
          for (const rect of Array.from(range.getClientRects())) {
            if (rect.width > 0) {
              minLeft = Math.min(minLeft, rect.left);
              maxRight = Math.max(maxRight, rect.right);
            }
          }
        }
      }
      textNode = walker.nextNode();
    }
    return maxRight - minLeft > boxWidth + 0.5;
  };

  useResizeObserver(contentRef, ([entry]) => {
    const contentEl = contentRef.value;
    if (!contentEl || !entry) {
      return;
    }
    // 宽度只从同一个 entry 取，不再读几何属性；contentRect 是 content-box，.layout-content 无 padding / border 时与 borderBoxSize 等价
    const boxWidth = entry.borderBoxSize?.[0]?.inlineSize ?? entry.contentRect.width;
    overflowTips.value = checkContentOverflow(contentEl, boxWidth) ? (props.content ?? contentEl.innerText) : '';
  });
</script>

<style lang="less">
  .text-overflow-layout {
    display: flex;
    overflow: hidden;
    align-items: center;

    .layout-prepend,
    .layout-content,
    .layout-append {
      display: flex;
      align-items: center;
    }

    .layout-content {
      overflow: hidden;
      flex: 0 1 auto;

      & * {
        display: block !important;
        width: 100%;
        overflow: hidden;
        line-height: inherit !important;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
    }
  }

  .text-overflow-layout-tooltips {
    z-index: 999999 !important;
  }

  .tippy-box.text-overflow-layout-tooltips {
    max-width: 600px;
  }

  .tippy-box.text-overflow-layout-tooltips > .tippy-content {
    overflow-wrap: anywhere;
  }
</style>
