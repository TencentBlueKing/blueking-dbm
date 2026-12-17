<template>
  <div
    ref="root"
    class="bk-quick-search-value-tag-edit"
    :class="{
      'is-pop-menu-edit': isReadonly,
    }">
    <div style="position: absolute; z-index: -1; pointer-events: none; opacity: 0%">
      <!-- prettier-ignore -->
      <pre ref="calcTextWidth" style="display: block; padding: 0; margin: 0; font: inherit; visibility: hidden">{{ calcWidthText }}</pre>
    </div>
    <div :style="inputStyles">
      <div :style="placeholderStyles">{{ placeholderText }}</div>
      <textarea
        ref="editTextarea"
        v-model="latestEditValue"
        autocomplete="false"
        :name="config.name"
        :placeholder="isReadonly ? lastValueText : ''"
        spellcheck="false"
        :style="{
          'padding-bottom': isReadonly ? '' : `${valueTextSingleLineHeight}px`,
        }"
        @focus="handleFocus"
        @keydown="handleKeydown"
        @keyup="handleKeyup" />
      <div ref="valueMenuPopContent">
        <!-- 面板弹出后再渲染：提前渲染时，关键字输入框的自动聚焦会在节点被移入弹层时丢失 -->
        <ValueMenu
          v-if="isShowValueMenu"
          :config="config"
          :group-values="groupValues"
          :model-value="lastValue.values"
          @change="handleValueMenuChange" />
      </div>
    </div>
    <div
      v-if="isMultipleLineEdit || isSingleEdit"
      style="
        position: absolute;
        right: 0;
        bottom: 0;
        left: 0;
        padding-left: 4px;
        margin-left: -4px;
        color: #c4c6cc;
        white-space: nowrap;
        pointer-events: none;
        background: #fafbfd;
      ">
      <span v-if="isMultipleLineEdit">{{ t('支持输入多个值 ”Shift + Enter“ 换行，按”Enter“完成搜索') }}</span>
      <span v-if="isSingleEdit">{{ t('”Shift + Enter“ 换行，按”Enter“完成搜索') }}</span>
    </div>
  </div>
</template>
<script lang="ts">
  let singleEndEditCallback: (() => void) | null = null;
</script>
<script setup lang="ts">
  import _ from 'lodash';
  import type { CSSProperties } from 'vue';
  import { useI18n } from 'vue-i18n';

  import ValueMenu from '@components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/Index.vue';
  import { comType } from '@components/db-quick-search/bk-quick-search/constants';
  import useMenuPop, { hideAll } from '@components/db-quick-search/bk-quick-search/hooks/useMenuPop';
  import type { IValue, Props as ContextProps } from '@components/db-quick-search/bk-quick-search/Index.vue';
  import { BK_QUICK_SEARCH } from '@components/db-quick-search/bk-quick-search/Index.vue';
  import { calcNeedShowValueMenu } from '@components/db-quick-search/bk-quick-search/utils';

  export interface Props {
    config: ContextProps['data'][number];
    // 当前编辑的拆分标签所含的取值，供自定义面板定位到标签对应的分组；未拆分时等于整个搜索项的取值
    groupValues: IValue['values'];
    lastValue: IValue;
    lastValueText: string;
  }

  interface Emits {
    (e: 'change', value: IValue): void;
    (e: 'error', message: string): void;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const context = inject(BK_QUICK_SEARCH);

  const isReadonly = calcNeedShowValueMenu(props.config);
  const isMultipleLineEdit = props.config.type === comType.MULTIPLE_INPUT;
  const isSingleEdit = props.config.type === comType.INPUT;
  const valueTextSingleLineHeight = 22;

  const rootRef = useTemplateRef<HTMLElement>('root');
  const calcTextWidthRef = useTemplateRef<HTMLElement>('calcTextWidth');
  const editTextareaRef = useTemplateRef<HTMLTextAreaElement>('editTextarea');
  const popContentRef = useTemplateRef<HTMLElement>('valueMenuPopContent');

  const latestEditValue = ref(isReadonly ? '' : props.lastValue.values.map((item) => item.value).join('\n'));
  const inputStyles = ref({});

  const calcWidthText = computed(() =>
    props.lastValueText.length > latestEditValue.value.length ? props.lastValueText : latestEditValue.value,
  );
  const placeholderText = computed(() => {
    if (!isReadonly) {
      return `${latestEditValue.value}\u200B`;
    }
    return props.lastValueText.length > latestEditValue.value.length ? props.lastValueText : latestEditValue.value;
  });

  const placeholderStyles = computed<CSSProperties>(() => {
    return {
      maxHeight: isReadonly ? `${10 * valueTextSingleLineHeight}px` : 'unset',
      minHeight: `${valueTextSingleLineHeight}px`,
      overflow: 'hidden',
      paddingBottom: isReadonly ? 0 : `${valueTextSingleLineHeight}px`,
      visibility: 'hidden',
      whiteSpace: 'pre-wrap',
      wordBreak: 'break-all',
    };
  });

  const { isShow: isShowValueMenu, show: showValueMenu } = useMenuPop(editTextareaRef, popContentRef);

  const endEditCallback = () => {
    emits('change', props.lastValue);
  };

  // 计算输入框宽度，优先撑满
  const calcInputStyle = () => {
    setTimeout(() => {
      if (!calcTextWidthRef.value) {
        return;
      }
      inputStyles.value = {
        position: 'relative',
        width: isReadonly ? `${calcTextWidthRef.value.getBoundingClientRect().width}px` : '100%',
        'z-index': 1,
      };
    });
  };

  const handleKeydown = (event: KeyboardEvent) => {
    // 手动输入模式支持 Shift + Enter 换行
    if (['Enter', 'NumpadEnter'].includes(event.code) && event.shiftKey && !isReadonly) {
      return true;
    }
    // 不响应方向键，Enter
    if (['ArrowDown', 'ArrowUp', 'Enter', 'NumpadEnter'].includes(event.code) && !event.isComposing) {
      event.preventDefault();
    }
    // 需要通过选择面板选择值，textarea 不响应任何输入
    if (isReadonly) {
      event.preventDefault();
    }
    calcInputStyle();
  };

  const handleKeyup = (event: KeyboardEvent) => {
    if (isReadonly) {
      // 重置任何输入
      latestEditValue.value = '';
      return;
    }
    // 手动输入模式支持 Shift + Enter 换行，默认换行行为
    if (['Enter', 'NumpadEnter'].includes(event.code) && event.shiftKey) {
      return true;
    }
    setTimeout(() => {
      // enter 提交
      if (['Enter', 'NumpadEnter'].includes(event.code) && !event.isComposing) {
        event.preventDefault();

        // 输入值校验
        let errorMessage = '';
        if ((isMultipleLineEdit || isSingleEdit) && _.isFunction(props.config.validator)) {
          let result: boolean | string = true;
          if (isMultipleLineEdit) {
            const valueList = context!.pasteParseMethod(latestEditValue.value);
            for (const valueItem of valueList) {
              const valueItemResult = props.config.validator!(valueItem);
              if (valueItemResult !== true) {
                result = valueItemResult;
                break;
              }
            }
          } else if (isSingleEdit) {
            result = props.config.validator(latestEditValue.value);
          }

          if (result && _.isString(result)) {
            errorMessage = result;
          } else {
            errorMessage = result ? '' : t('格式不正确');
          }
          emits('error', errorMessage);
        }

        if (!errorMessage) {
          let values: IValue['values'] = [];

          if (latestEditValue.value) {
            values = [
              {
                label: latestEditValue.value,
                value: latestEditValue.value,
              },
            ];
            if (isMultipleLineEdit) {
              values = context!.pasteParseMethod(latestEditValue.value).map((item) => ({
                label: item,
                value: item,
              }));
            }
          }

          emits('change', {
            ...props.lastValue,
            values,
          });
        }
      }
    });
  };

  const handleValueMenuChange = (values: IValue['values']) => {
    emits('change', {
      ...props.lastValue,
      values,
    });
  };

  const handleFocus = () => {
    hideAll();
    if (isReadonly) {
      showValueMenu();
    }
  };

  // 退出编辑状态
  const handleOutsideClick = (event: Event) => {
    const eventPath = event.composedPath() as HTMLElement[];
    for (const target of eventPath) {
      // 如果点击的元素是已选择的 tag，则不开始选择
      // 已选择的 tag 的 role 属性为 search-value
      if (target === rootRef.value || /bk-quick-search-panel-theme/.test(target.dataset?.theme ?? '')) {
        return;
      }
    }
    endEditCallback();
  };

  onMounted(() => {
    calcInputStyle();
    if (singleEndEditCallback) {
      singleEndEditCallback();
    }
    singleEndEditCallback = endEditCallback;

    if (!isReadonly) {
      editTextareaRef.value!.selectionStart = 0;
      editTextareaRef.value!.selectionEnd = props.lastValueText.length;
    }
    // 切换编辑状态的的 click 事件这里也会监听到，加个延时，确保在非编辑状态下点击不会触发
    // 捕获阶段监听：搜索框 wrapper 的点击会 stopPropagation，冒泡阶段收不到搜索框内其它位置的点击
    setTimeout(() => {
      editTextareaRef.value!.focus();
      document.addEventListener('click', handleOutsideClick, true);
    });
  });
  onBeforeUnmount(() => {
    document.removeEventListener('click', handleOutsideClick, true);
    if (singleEndEditCallback === endEditCallback) {
      singleEndEditCallback = null;
    }
  });
</script>
<style lang="less">
  .bk-quick-search-value-tag-edit {
    position: relative;
    display: flex;
    width: auto;
    min-width: 30px;
    flex: 1;
    overflow: hidden;

    textarea {
      position: absolute;
      top: 0;
      left: 0;
      width: 100%;
      height: 100%;
      padding: 0;
      font-size: inherit;
      line-height: inherit;
      color: inherit;
      background: transparent;
      border: none;
      outline: none;
      resize: none;
    }
  }
</style>
