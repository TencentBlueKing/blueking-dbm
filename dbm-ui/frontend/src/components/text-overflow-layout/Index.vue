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
        content: getOverflowTips,
        extCls: 'text-overflow-layout-tooltips',
        lazy: true,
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

  // 直接读取文本节点已渲染的矩形判断溢出，不插入临时 DOM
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

  // 溢出判断与文案都在鼠标移入时求值：列表每行每个单元格都不再常驻 ResizeObserver 与 tippy 实例，宽度变化后也不会残留过期的提示文案
  const getOverflowTips = () => {
    const contentEl = contentRef.value;
    if (!contentEl) {
      return '';
    }

    // .layout-content 无 padding / border，border-box 宽度即内容可用宽度
    const boxWidth = contentEl.getBoundingClientRect().width;
    return checkContentOverflow(contentEl, boxWidth) ? (props.content ?? contentEl.innerText) : '';
  };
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
