<template>
  <div
    ref="rootRef"
    class="text-overflow-layout">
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
  import _ from 'lodash';
  import { onBeforeUnmount, onMounted, ref } from 'vue';

  import { calcTextWidth } from '@utils';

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

  const rootRef = ref();
  const contentRef = ref<HTMLElement>();

  const overflowTips = ref('');

  onMounted(() => {
    const resizeObserver = new ResizeObserver(
      _.throttle(() => {
        const tips = props.content ?? contentRef.value!.innerText;
        const boxWidth = contentRef.value!.getBoundingClientRect().width;
        const textWidth = calcTextWidth(tips, contentRef.value);
        overflowTips.value = boxWidth < textWidth ? tips : '';
      }, 100),
    );
    resizeObserver.observe(rootRef.value);

    onBeforeUnmount(() => {
      resizeObserver.unobserve(rootRef.value);
      resizeObserver.disconnect();
    });
  });
</script>

<style lang="less">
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
</style>
