<template>
  <div
    ref="root"
    class="cluster-list-column-operation-btn"
    :class="{
      'is-active': isActive,
    }">
    <DbIcon type="more" />
    <div
      ref="popMenu"
      class="wrapper"
      @click="handleHide">
      <slot
        v-if="isShowPopMenu"
        name="default" />
    </div>
  </div>
</template>
<script lang="ts">
  // 只用到 hide()，不引入 tippy 类型，避免和 <script setup> 里的同名导入重复声明
  type MenuInstance = { hide: () => void };

  // 当前处于展开状态的菜单实例，用于一次性收起所有行的菜单（同一时刻只会有一个处于展开状态）
  const shownMenus = new Set<MenuInstance>();

  export const hideAllOperationMenus = () => {
    shownMenus.forEach((instance) => {
      instance.hide();
    });
  };
</script>
<script setup lang="ts">
  import tippy, { type Instance, type SingleTarget } from 'tippy.js';

  interface Slots {
    default: () => void;
  }

  type Emits = (e: 'show') => void;

  interface Exposes {
    hide: () => void;
  }

  const emits = defineEmits<Emits>();
  defineSlots<Slots>();

  let tippyIns: Instance;

  const rootRef = useTemplateRef('root');
  const popMenuRef = useTemplateRef('popMenu');
  const isActive = ref(false);
  const isShowPopMenu = ref(false);

  const handleHide = () => {
    tippyIns.hide();
  };

  onMounted(() => {
    tippyIns = tippy(rootRef.value as SingleTarget, {
      appendTo: () => document.body,
      arrow: true,
      content: popMenuRef.value as HTMLDivElement,
      hideOnClick: true,
      interactive: true,
      maxWidth: 'none',
      offset: [0, 12],
      onHidden() {
        isActive.value = false;
        // 收起后卸载菜单内容：操作列不再随列表刷新整体重建，菜单内容不能常驻在弹层里
        isShowPopMenu.value = false;
        shownMenus.delete(tippyIns);
      },
      onShow() {
        isActive.value = true;
        isShowPopMenu.value = true;
        shownMenus.add(tippyIns);
        emits('show');
      },
      placement: 'bottom-start',
      popperOptions: {
        modifiers: [
          {
            name: 'flip',
            options: {
              allowedAutoPlacements: ['top-start', 'top-end'],
              fallbackPlacements: ['top', 'bottom'],
            },
          },
        ],
        strategy: 'fixed',
      },
      theme: 'light cluster-list-column-operation-panel',
      trigger: 'click',
      zIndex: 9999,
    });
  });

  onBeforeUnmount(() => {
    if (tippyIns) {
      shownMenus.delete(tippyIns);
      tippyIns.hide();
      tippyIns.unmount();
      tippyIns.destroy();
    }
  });

  defineExpose<Exposes>({
    hide: handleHide,
  });
</script>
<style lang="less">
  .cluster-list-column-operation-btn {
    position: relative;
    display: flex;
    font-size: 18px;
    cursor: pointer;
    border-radius: 2px;
    justify-content: center;
    align-items: center;

    &:hover {
      color: #3a84ff;
    }

    &.is-active {
      color: #3a84ff;
    }
  }

  .tippy-box[data-theme~='cluster-list-column-operation-panel'] {
    .tippy-content {
      padding: 8px 0;
    }

    .wrapper {
      display: flex;
      flex-direction: column;

      & > * {
        display: block !important;

        & > * {
          display: block !important;
        }

        &:hover {
          background-color: #f5f7fa;

          a,
          .bk-button {
            color: #3a84ff;
          }
        }
      }
    }

    a,
    .bk-button,
    .auth-router-link-disabled {
      display: block;
      width: 100%;
      padding: 0 12px;
      font-size: 12px;
      line-height: 32px;
      color: #63656e;
      text-align: left;
    }

    .bk-button {
      &.is-disabled {
        color: #dcdee5 !important;
      }
    }

    a[disabled='true'] {
      color: #dcdee5 !important;
    }
  }
</style>
