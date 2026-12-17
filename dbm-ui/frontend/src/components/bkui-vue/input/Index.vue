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
    v-if="type === 'textarea'"
    v-bk-tooltips="tooltipsConfig"
    class="dbm-textarea"
    :class="{
      'is-disabled': disabled,
      'is-focused': isFocused,
      'is-readonly': readonly,
      'is-resizable': resize && !autosize,
    }">
    <textarea
      ref="inputRef"
      :disabled="disabled"
      :maxlength="overMaxLengthLimit ? undefined : maxlength"
      :placeholder="placeholder || t('请输入')"
      :readonly="readonly"
      :rows="rows"
      :value="modelValue"
      @blur="handleBlur"
      @change="handleChange"
      @compositionend="handleCompositionEnd"
      @compositionstart="handleCompositionStart"
      @focus="handleFocus"
      @input="handleInput"
      @keydown="handleKeydown"
      @keyup="handleKeyup"
      @paste="handlePaste" />
    <span
      v-if="showClear"
      class="dbm-textarea-clear-icon"
      :class="{ 'is-show-clear-only-hover': showClearOnlyHover }"
      @click="handleClear"
      @mousedown.prevent>
      <Close />
    </span>
    <span
      v-if="showCounter"
      class="dbm-textarea-max-length"
      :class="{ 'is-over-limit': isOverLimit }">
      <template v-if="overMaxLengthLimit">
        {{ remainingLength }}
      </template>
      <template v-else>
        {{ currentLength }} / <span>{{ maxlength }}</span>
      </template>
    </span>
  </div>
  <div
    v-else
    v-bk-tooltips="tooltipsConfig"
    class="dbm-input"
    :class="{
      'is-disabled': disabled,
      'is-focused': isFocused,
      'is-large': size === 'large',
      'is-readonly': readonly,
      'is-simplicity': behavior === 'simplicity',
      'is-small': size === 'small',
    }">
    <slot name="prefix">
      <div
        v-if="prefix"
        class="dbm-input-prefix-area">
        {{ prefix }}
      </div>
    </slot>
    <input
      ref="inputRef"
      class="dbm-input-text"
      :disabled="disabled"
      :maxlength="overMaxLengthLimit ? undefined : maxlength"
      :placeholder="placeholder || t('请输入')"
      :readonly="readonly"
      :type="nativeType"
      :value="modelValue"
      @blur="handleBlur"
      @change="handleChange"
      @compositionend="handleCompositionEnd"
      @compositionstart="handleCompositionStart"
      @focus="handleFocus"
      @input="handleInput"
      @keydown="handleKeydown"
      @keyup="handleKeyup"
      @paste="handlePaste" />
    <span
      v-if="showClear"
      class="dbm-input-suffix-icon dbm-input-clear-icon"
      :class="{ 'is-show-clear-only-hover': showClearOnlyHover }"
      @click="handleClear"
      @mousedown.prevent>
      <Close />
    </span>
    <span
      v-if="type === 'search'"
      class="dbm-input-suffix-icon"
      @click="handleSearch">
      <Search />
    </span>
    <span
      v-else-if="type === 'password'"
      class="dbm-input-suffix-icon"
      @click="handlePasswordVisibleChange">
      <Eye v-if="pwdVisible" />
      <Unvisible v-else />
    </span>
    <span
      v-if="showCounter"
      class="dbm-input-max-length"
      :class="{ 'is-over-limit': isOverLimit }">
      <template v-if="overMaxLengthLimit">
        {{ remainingLength }}
      </template>
      <template v-else>
        {{ currentLength }} / <span>{{ maxlength }}</span>
      </template>
    </span>
    <div
      v-if="type === 'number' && showControl"
      class="dbm-input-number-control">
      <span
        :class="{ 'is-disabled': maxDisabled }"
        @click="handleControlClick(1)"
        @mousedown.prevent>
        <DownSmall />
      </span>
      <span
        :class="{ 'is-disabled': minDisabled }"
        @click="handleControlClick(-1)"
        @mousedown.prevent>
        <DownSmall />
      </span>
    </div>
    <slot name="suffix">
      <div
        v-if="suffix"
        class="dbm-input-suffix-area">
        {{ suffix }}
      </div>
    </slot>
  </div>
</template>

<script setup lang="ts">
  import { Close, DownSmall, Eye, Search, Unvisible } from 'bkui-vue/lib/icon';
  import { useFormItem } from 'bkui-vue/lib/shared';
  import type { VNode } from 'vue';
  import { useI18n } from 'vue-i18n';

  interface Props {
    allowEmptyValue?: boolean;
    autosize?: boolean | { maxRows?: number; minRows?: number };
    behavior?: 'normal' | 'simplicity';
    clearable?: boolean;
    disabled?: boolean;
    max?: number;
    maxlength?: number;
    min?: number;
    overMaxLengthLimit?: boolean;
    placeholder?: string;
    precision?: number;
    prefix?: string;
    readonly?: boolean;
    resize?: boolean;
    rows?: number;
    showClearOnlyHover?: boolean;
    showControl?: boolean;
    showOverflowTooltips?: boolean;
    showWordLimit?: boolean;
    size?: 'small' | 'default' | 'large';
    step?: number;
    suffix?: string;
    type?: 'text' | 'number' | 'textarea' | 'search' | 'password';
    withValidate?: boolean;
  }

  defineOptions({
    name: 'Input',
  });

  const props = withDefaults(defineProps<Props>(), {
    allowEmptyValue: true,
    autosize: false,
    behavior: 'normal',
    clearable: false,
    disabled: false,
    max: Infinity,
    maxlength: undefined,
    min: -Infinity,
    overMaxLengthLimit: false,
    placeholder: '',
    precision: 0,
    prefix: '',
    readonly: false,
    resize: true,
    rows: 2,
    showClearOnlyHover: true,
    showControl: true,
    showOverflowTooltips: true,
    showWordLimit: false,
    size: 'default',
    step: 1,
    suffix: '',
    type: 'text',
    withValidate: true,
  });

  const emits = defineEmits<Emits>();

  defineSlots<{
    prefix?: () => VNode;
    suffix?: () => VNode;
  }>();

  const modelValue = defineModel<string | number>({
    default: '',
  });

  const formItem = useFormItem();

  const { t } = useI18n();

  watch(modelValue, () => {
    if (props.withValidate) {
      formItem?.validate?.('change');
    }
  });

  // value 声明为 any，与原 bk-input 运行时 emits 的类型表现对齐，避免业务侧处理器参数逆变报错
  interface Emits {
    (e: 'input' | 'change', value: any, event?: Event): void;
    (e: 'focus' | 'blur', event: FocusEvent): void;
    (e: 'clear'): void;
    (e: 'enter' | 'keydown' | 'keyup', value: any, event: KeyboardEvent): void;
    (e: 'paste', value: any, event: ClipboardEvent): void;
    (e: 'search', event: MouseEvent): void;
  }

  interface Exposes {
    blur(): void;
    focus(): void;
  }

  const inputRef = ref<HTMLInputElement | HTMLTextAreaElement>();
  const isFocused = ref(false);
  const isComposing = ref(false);
  const isOverflow = ref(false);
  const pwdVisible = ref(false);

  const nativeType = computed(() => (props.type === 'password' && pwdVisible.value ? 'text' : props.type));

  const currentLength = computed(() => String(modelValue.value ?? '').length);

  // overMaxLengthLimit 时计数器显示剩余可输入字数，超出为负数
  const remainingLength = computed(() => (props.maxlength ?? 0) - currentLength.value);

  const showClear = computed(() => props.clearable && !props.disabled && !props.readonly && !!modelValue.value);

  // 与 bk-input 对齐：textarea 设置 maxlength 即显示字数统计，其他类型需开启 showWordLimit
  const showCounter = computed(
    () => (props.showWordLimit || props.type === 'textarea') && props.maxlength !== undefined,
  );

  const isOverLimit = computed(() => props.maxlength !== undefined && currentLength.value > props.maxlength);

  // 对齐 bk-input：达到字数上限的提示优先于溢出内容提示
  const tooltipsConfig = computed(() => {
    if (props.maxlength !== undefined && remainingLength.value === 0) {
      return { content: t('已达到字数上限') };
    }
    if (props.showOverflowTooltips && isOverflow.value && modelValue.value) {
      return { content: String(modelValue.value), sameWidth: true };
    }
    return { disabled: true };
  });

  // 到达边界才禁用箭头，未达边界时点击由 clampNumber 收敛到边界；空值按 0 处理，与 handleControlClick 一致
  const minDisabled = computed(() => props.disabled || props.readonly || Number(modelValue.value) <= props.min);

  const maxDisabled = computed(() => props.disabled || props.readonly || Number(modelValue.value) >= props.max);

  // 数字输入框空值处理：默认取 min（未设置 min 时为 0），allowEmptyValue 时允许为空
  const getNumberEmptyValue = () => {
    if (props.allowEmptyValue) {
      return '';
    }
    return props.min !== -Infinity ? props.min : 0;
  };

  const toPrecision = (num: number) => Number(num.toFixed(props.precision));

  const clampNumber = (value: string) => {
    if (value === '') {
      return getNumberEmptyValue();
    }
    const num = Number(value);
    if (Number.isNaN(num)) {
      return getNumberEmptyValue();
    }
    return Math.min(Math.max(toPrecision(num), props.min), props.max);
  };

  const getInputValue = (event: Event) => (event.target as HTMLInputElement).value;

  // 修正后的值与 modelValue 相同时 vue 不会更新 DOM，需手动同步避免输入框显示与实际值不一致
  const syncNativeValue = (value: string | number) => {
    if (inputRef.value) {
      inputRef.value.value = String(value);
    }
  };

  // autosize：先还原为 auto 取得真实内容高度（border-box 下 scrollHeight 含 padding，即为应设高度），再按 min/maxRows 钳制
  const resizeTextarea = () => {
    nextTick(() => {
      const textarea = inputRef.value as HTMLTextAreaElement | undefined;
      if (!textarea || props.type !== 'textarea') {
        return;
      }
      if (!props.autosize) {
        textarea.style.height = '';
        textarea.style.overflowY = '';
        return;
      }
      // 隐藏时 scrollHeight 为 0 且无意义，跳过计算，显示后由 ResizeObserver 触发重算
      if (textarea.offsetParent === null) {
        return;
      }
      textarea.style.height = 'auto';
      let height = textarea.scrollHeight;
      let overflowY = 'hidden';
      if (typeof props.autosize === 'object') {
        const { maxRows, minRows } = props.autosize;
        const { lineHeight, paddingBottom, paddingTop } = window.getComputedStyle(textarea);
        const rowHeight = parseFloat(lineHeight);
        const verticalPadding = parseFloat(paddingTop) + parseFloat(paddingBottom);
        if (minRows) {
          height = Math.max(height, rowHeight * minRows + verticalPadding);
        }
        if (maxRows) {
          const maxHeight = rowHeight * maxRows + verticalPadding;
          if (height > maxHeight) {
            height = maxHeight;
            overflowY = 'auto';
          }
        }
      }
      textarea.style.height = `${height}px`;
      textarea.style.overflowY = overflowY;
    });
  };

  // 内容溢出检测（+2 容错对齐 bk-input），结果用于溢出 tooltip
  const detectOverflow = () => {
    nextTick(() => {
      if (inputRef.value) {
        isOverflow.value = inputRef.value.scrollWidth > inputRef.value.clientWidth + 2;
      }
    });
  };

  let resizeObserver: ResizeObserver | null = null;

  onMounted(() => {
    resizeTextarea();
    detectOverflow();
    if (inputRef.value) {
      resizeObserver = new ResizeObserver(() => {
        resizeTextarea();
        detectOverflow();
      });
      resizeObserver.observe(inputRef.value);
    }
  });

  onBeforeUnmount(() => {
    resizeObserver?.disconnect();
  });

  watch(modelValue, () => {
    resizeTextarea();
    detectOverflow();
  });

  watch(() => props.autosize, resizeTextarea);

  const handleInput = (event: Event) => {
    if (isComposing.value) {
      return;
    }
    const rawValue = getInputValue(event);
    let value: string | number = rawValue;
    if (props.type === 'number') {
      // 输入中的 '-' 等不完整数字，原生 value 同样为 ''，不能回写 DOM，否则会吞掉用户正在输入的内容
      if (rawValue === '') {
        value = getNumberEmptyValue();
      } else {
        value = toPrecision(Number(rawValue));
      }
    }
    modelValue.value = value;
    emits('input', value, event);
    // trim 后值不变时（如末尾只输入换行）watch 不会触发，需手动重算高度与溢出状态
    resizeTextarea();
    detectOverflow();
  };

  const handleChange = (event: Event) => {
    const rawValue = getInputValue(event);
    let value: string | number = rawValue;
    if (props.type === 'number') {
      value = clampNumber(rawValue);
      syncNativeValue(value);
    }
    modelValue.value = value;
    emits('change', value, event);
  };

  const handleFocus = (event: FocusEvent) => {
    isFocused.value = true;
    emits('focus', event);
  };

  const handleBlur = (event: FocusEvent) => {
    isFocused.value = false;
    emits('blur', event);
    if (props.withValidate) {
      formItem?.validate?.('blur');
    }
  };

  const handleClear = () => {
    if (props.disabled) {
      return;
    }
    const value = props.type === 'number' ? getNumberEmptyValue() : '';
    modelValue.value = value;
    syncNativeValue(value);
    emits('input', value);
    emits('change', value);
    emits('clear');
  };

  const handleKeydown = (event: KeyboardEvent) => {
    // 跳过输入法组合过程，避免确认候选词的回车被当成提交
    if (isComposing.value || event.isComposing) {
      return;
    }
    const rawValue = getInputValue(event);
    emits('keydown', rawValue, event);
    if (event.key === 'Enter') {
      const value = props.type === 'number' ? clampNumber(rawValue) : rawValue;
      modelValue.value = value;
      emits('enter', value, event);
    }
  };

  const handleKeyup = (event: KeyboardEvent) => {
    if (isComposing.value || event.isComposing) {
      return;
    }
    emits('keyup', getInputValue(event), event);
  };

  const handlePaste = (event: ClipboardEvent) => {
    emits('paste', getInputValue(event), event);
  };

  const handleSearch = (event: MouseEvent) => {
    if (props.disabled) {
      return;
    }
    emits('search', event);
  };

  const handlePasswordVisibleChange = () => {
    pwdVisible.value = !pwdVisible.value;
  };

  const handleCompositionStart = () => {
    isComposing.value = true;
  };

  const handleCompositionEnd = (event: Event) => {
    isComposing.value = false;
    handleInput(event);
  };

  const handleControlClick = (direction: 1 | -1) => {
    if (direction === 1 ? maxDisabled.value : minDisabled.value) {
      return;
    }
    const current = Number(modelValue.value) || 0;
    const value = clampNumber(String(current + direction * props.step));
    modelValue.value = value;
    emits('change', value);
  };

  defineExpose<Exposes>({
    blur() {
      inputRef.value?.blur();
    },
    focus() {
      inputRef.value?.focus();
    },
  });
</script>

<style lang="less">
  .dbm-input,
  .dbm-textarea {
    display: inline-flex;
    width: 100%;
    font-size: 12px;
    color: #63656e;
    background-color: #fff;
    border: 1px solid #c4c6cc;
    border-radius: 2px;
    box-sizing: border-box;
    transition: all 0.3s;

    ::placeholder {
      font-size: 12px;
      color: #c4c6cc;
    }

    &.is-disabled,
    &.is-readonly {
      background-color: #fafbfd;
      border-color: #dcdee5;

      input,
      textarea {
        color: #979ba5;
        cursor: not-allowed;
        background-color: #fafbfd;
      }
    }

    &.is-readonly {
      input,
      textarea {
        cursor: auto;
      }
    }
  }

  .dbm-input {
    align-items: stretch;
    height: 32px;

    &:hover:not(.is-disabled) {
      border-color: #979ba5;

      .is-show-clear-only-hover {
        display: flex;
      }
    }

    &.is-focused:not(.is-readonly) {
      border-color: #3a84ff;
      outline: 0;
      box-shadow: 0 0 3px 0 #a3c5fd;

      &.is-simplicity {
        border-color: transparent;
        border-bottom-color: #3a84ff;
        box-shadow: none;
      }
    }

    &.is-simplicity {
      background-color: transparent;
      border-color: transparent;
      border-bottom-color: #c4c6cc;

      &:hover:not(.is-disabled) {
        background-color: #f5f7fa;
        border-color: transparent;
        border-bottom-color: #979ba5;
        box-shadow: none;

        .dbm-input-text,
        .dbm-input-suffix-icon {
          background-color: #f5f7fa;
        }
      }
    }

    &.is-small {
      height: 26px;
    }

    &.is-large {
      height: 40px;
      font-size: 14px;

      ::placeholder {
        font-size: 14px;
      }
    }

    .dbm-input-text {
      flex: 1;
      width: 100%;
      padding: 0 8px;
      overflow: hidden;
      line-height: 1;
      color: #63656e;
      text-overflow: ellipsis;
      white-space: nowrap;
      background-color: #fff;
      background-image: none;
      border: none;
      border-radius: 2px;
      outline: none;
      box-sizing: border-box;
      transition: all 0.3s;

      &[type='search']::-webkit-search-decoration,
      &[type='search']::-webkit-search-cancel-button {
        appearance: none;
      }

      &[type='number']::-webkit-inner-spin-button,
      &[type='number']::-webkit-outer-spin-button {
        margin: 0;
        appearance: none;
      }
    }

    .dbm-input-prefix-area,
    .dbm-input-suffix-area {
      display: flex;
      padding: 0 8px;
      color: #63656e;
      background-color: #f5f7fa;
      border-right: 1px solid #c4c6cc;
      align-items: center;
    }

    .dbm-input-suffix-area {
      border: 0;
      border-left: 1px solid #c4c6cc;
    }

    .dbm-input-suffix-icon {
      display: flex;
      height: 100%;
      padding-right: 8px;
      font-size: 14px;
      color: #c4c6cc;
      cursor: pointer;
      background-color: #fff;
      flex-shrink: 0;
      align-items: center;
      align-self: center;

      &:hover {
        color: #979ba5;
      }

      &.is-show-clear-only-hover {
        display: none;
      }
    }

    .dbm-input-max-length {
      padding-right: 8px;
      font-size: 12px;
      transform: scale(0.8);
      align-self: center;

      &.is-over-limit {
        color: #ea3636;
      }

      span {
        color: #979ba5;
      }
    }

    .dbm-input-number-control {
      display: flex;
      width: 26px;
      height: 100%;
      padding: 4px 0;
      user-select: none;
      flex-direction: column;
      align-items: center;

      // 图标组件自身渲染为 span，必须限定直接子元素，否则内层图标会覆盖箭头的禁用色与光标
      > span {
        display: flex;
        overflow: hidden;
        line-height: 1;
        color: #979ba5;
        text-align: center;
        cursor: pointer;
        background-color: #f5f7fa;
        flex: 1;
        align-items: center;

        &.is-disabled {
          color: #c4c6cc;
          cursor: not-allowed;
        }

        &:not(.is-disabled):hover {
          background-color: #eaebf0;
        }
      }

      svg {
        font-size: 14px;
      }

      > span:first-child {
        transform: rotate(180deg);
      }
    }
  }

  .dbm-textarea {
    position: relative;
    overflow: hidden;
    line-height: 20px;
    flex-direction: column;

    &.is-focused:not(.is-readonly) {
      border-color: #3a84ff;
      outline: 0;
      box-shadow: 0 0 3px 0 #a3c5fd;
    }

    &:hover:not(.is-disabled) {
      border-color: #979ba5;

      .is-show-clear-only-hover {
        display: flex;
      }
    }

    &.is-resizable {
      resize: vertical;

      > textarea {
        flex: 1;
      }
    }

    > textarea {
      width: 100%;
      padding: 5px 10px;
      line-height: 1.5;
      text-align: left;
      border: 0;
      border-radius: 2px;
      outline: none;
      resize: none;
    }

    .dbm-textarea-clear-icon {
      position: absolute;
      top: 7px;
      right: 8px;
      display: flex;
      padding-right: 8px;
      font-size: 14px;
      color: #c4c6cc;
      cursor: pointer;
      background-color: #fff;

      &:hover {
        color: #979ba5;
      }

      &.is-show-clear-only-hover {
        display: none;
      }
    }

    .dbm-textarea-max-length {
      padding-right: 8px;
      margin: 0;
      margin-left: auto;
      font-size: 12px;
      text-align: right;
      transform: scale(0.8);
      justify-content: flex-end;

      &.is-over-limit {
        color: #ea3636;
      }

      span {
        color: #979ba5;
      }
    }
  }
</style>
