<template>
  <div class="bk-quick-search-value-panel">
    <ElConfigProvider :locale="elementLocale">
      <component
        :is="renderCom"
        :config="config"
        v-bind="renderComProps"
        :model-value="modelValue"
        @change="handleChange" />
    </ElConfigProvider>
    <div
      v-if="isNeedConfirmAndReset || isSupportQuickSelect"
      class="bk-quick-search-panel-footer">
      <div class="bk-quick-search-panel-submit-tips">
        <template v-if="isSupportQuickSelect">
          <div class="action-tips">
            <div class="tag">
              <DbIcon type="up-big" />
            </div>
            <div class="tag">
              <DbIcon type="down-big" />
            </div>
            <span>{{ t('移动光标') }}</span>
          </div>
          <div class="action-tips">
            <div class="tag">Enter</div>
            <span>{{ t('选中') }}</span>
          </div>
        </template>
        <div
          v-if="isNeedConfirmAndReset"
          class="action-tips">
          <div
            v-if="isMacOs"
            class="tag">
            Cmd + Enter
          </div>
          <div
            v-else
            class="tag">
            Ctrl + Enter
          </div>
          <span>{{ t('确定') }}</span>
        </div>
      </div>
      <template v-if="isNeedConfirmAndReset">
        <Button
          size="small"
          style="margin-right: 8px; margin-left: 24px"
          variant="outline"
          @click="handleReset">
          {{ t('重置') }}
        </Button>
        <Button
          size="small"
          @click="handleConfirm">
          {{ t('确定') }}
        </Button>
      </template>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { ElConfigProvider } from 'element-plus';
  import en from 'element-plus/es/locale/lang/en';
  import zhCn from 'element-plus/es/locale/lang/zh-cn';
  import { Button } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';

  import { comType } from '@components/db-quick-search/bk-quick-search/constants';
  import type { IValue, Props as ContextProps } from '@components/db-quick-search/bk-quick-search/Index.vue';

  import 'element-plus/dist/index.css';

  import Cascader from './components/Cascader.vue';
  import Custom from './components/Custom';
  import DatePicker from './components/DatePicker.vue';
  import DateRangePicker from './components/DateRangePicker.vue';
  import DatetimePicker from './components/DatetimePicker.vue';
  import DatetimeRangePicker from './components/DatetimeRangePicker.vue';
  import MultCascader from './components/MultCascader.vue';
  import MultSelect from './components/MultSelect.vue';
  import Select from './components/Select.vue';

  interface Props {
    config?: ContextProps['data'][number];
    // 当前编辑的拆分标签所含的取值，供自定义面板打开时定位到标签对应的分组；新建条件时为空
    groupValues?: IValue['values'];
  }

  type Emits = (e: 'change', value: IValue['values']) => void;

  const props = withDefaults(defineProps<Props>(), {
    config: undefined,
    groupValues: undefined,
  });
  const emits = defineEmits<Emits>();

  const modelValue = defineModel<IValue['values']>();

  const { locale, t } = useI18n();

  const elementLocale = computed(() => (locale.value === 'en' ? en : zhCn));

  const isMacOs = /Mac OS X ([\d_]+)/.test(navigator.userAgent);

  const renderCom = computed(() => {
    if (!props.config) {
      return null;
    }
    // 配置了自定义面板时优先使用（如集群「运行概况」的字段、取值两级面板），type 仍用于值的拆分与回显
    if (props.config.component) {
      return Custom;
    }
    if (!props.config.type || props.config.type === comType.INPUT || props.config.type === comType.MULTIPLE_INPUT) {
      return null;
    }

    const defaultComMap = {
      [comType.CASCADER]: Cascader,
      [comType.DATE]: DatePicker,
      [comType.DATE_RANGE]: DateRangePicker,
      [comType.DATETIME]: DatetimePicker,
      [comType.DATETIME_RANGE]: DatetimeRangePicker,
      [comType.MULTIPLE]: MultSelect,
      [comType.MULTIPLE_CASCADER]: MultCascader,
      [comType.SINGLE]: Select,
    } as const;

    return defaultComMap[props.config.type] || null;
  });

  const renderComProps = computed(() => {
    if (!props.config) {
      return {};
    }
    return {
      list: props.config.list || [],
      ...Object.assign({}, props.config.props || {}),
      // 自定义面板需要按分组标签定位当前字段，内置面板按已选值自行定位，不传这个参数
      ...(props.config.component ? { groupValues: props.groupValues } : {}),
    };
  });

  const isSupportQuickSelect = computed(() => {
    if (!props.config || !props.config.type) {
      return false;
    }
    return [comType.MULTIPLE, comType.SINGLE].includes(props.config.type as comType);
  });
  const isNeedConfirmAndReset = computed(() => {
    if (!props.config) {
      return false;
    }
    return props.config.type
      ? [comType.DATETIME, comType.DATETIME_RANGE, comType.MULTIPLE, comType.MULTIPLE_CASCADER].includes(
          props.config.type as comType,
        )
      : Boolean(props.config.showConfirmAndReset);
  });

  const handleChange = (value: IValue['values']) => {
    modelValue.value = value;
    if (isNeedConfirmAndReset.value) {
      return;
    }
    emits('change', value);
  };

  const handleReset = () => {
    modelValue.value = [];
  };

  const handleConfirm = () => {
    emits('change', modelValue.value || []);
  };

  const handleQuickConfirm = (event: KeyboardEvent) => {
    if (!isNeedConfirmAndReset.value) {
      return;
    }

    if (['Enter', 'NumpadEnter'].includes(event.code)) {
      if ((isMacOs && event.metaKey) || (!isMacOs && event.ctrlKey)) {
        handleConfirm();
      }
    }
  };

  onMounted(() => {
    document.body.addEventListener('keydown', handleQuickConfirm);
  });

  onBeforeUnmount(() => {
    document.body.removeEventListener('keydown', handleQuickConfirm);
  });
</script>
<style lang="less">
  .bk-quick-search-value-panel {
    --td-brand-color: #3f87ff;
    --td-brand-color-hover: #5594fa;
    --el-datepicker-active-color: #3f87ff;
    --el-datepicker-hover-text-color: #3f87ff;
    --el-color-primary: #3f87ff;

    padding: 0;
    font-size: 12px;

    .value-item {
      display: flex;
      height: 32px;
      padding: 0 16px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      pointer-events: auto;
      cursor: pointer;
      transition: all 0.1s;
      flex: 1 0 32px;
      align-items: center;
      justify-content: flex-start;

      &:hover {
        color: #3a84ff;
        background-color: #eaf3ff;
      }

      &.active {
        color: #3a84ff;
        background: #f4f6fa;
      }
    }
  }

  .bk-quick-search-value-panel-filter-box {
    padding: 8px 12px 0;

    .t-input {
      border: none;
      border-bottom: 1px solid #eaebf0;
      border-radius: 0;
      box-shadow: none;

      &.t-input--focused {
        border-color: var(--td-brand-color);
      }
    }
  }

  .bk-quick-search-value-wrapper {
    max-height: 280px;
    min-width: 230px;
    min-height: 32px;
    margin-top: 8px;
    overflow: auto;
    font-size: 12px;
    pointer-events: all;
  }

  .bk-quick-search-value-panel-filter-empty {
    padding: 8px 16px;
    margin-top: -30px;
    color: #63656e;
    text-align: center;
    flex: 1;
  }
</style>
