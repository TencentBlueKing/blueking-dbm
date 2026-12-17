<template>
  <BkPopConfirm
    :is-show="isShow"
    trigger="manual"
    :width="width"
    @after-show="handleAfterShow"
    @cancel="() => (isShow = false)"
    @confirm="handleConfirm">
    <span>
      <slot />
    </span>
    <template #content>
      <div class="batch-edit-column-select">
        <div class="main-title">{{ titlePrefixTypeMap[titlePrefixType] }}{{ title }}</div>
        <slot name="content">
          <div>
            <div
              class="title-spot edit-title"
              style="font-weight: normal">
              {{ title }} <span class="required" />
            </div>
            <DbSelect
              v-if="type === 'select'"
              :clearable="false"
              filterable
              v-bind="{ ...attrs, ...props }"
              :model-value="localValue"
              @change="handleChange">
              <template
                v-if="slots.allOptionIcon"
                #allOptionIcon>
                <slot name="allOptionIcon" />
              </template>
              <template
                v-if="slots.tagRender"
                #tagRender="{ label, value }">
                <slot
                  :label="label"
                  name="tagRender"
                  :value="value" />
              </template>
              <template
                v-for="item in dataList"
                :key="item.label">
                <DbOptionGroup
                  v-if="'children' in item"
                  :label="item.label">
                  <DbOption
                    v-for="child in item.children"
                    :key="child.value"
                    :label="child.label"
                    :value="child.value" />
                </DbOptionGroup>
                <DbOption
                  v-else
                  :label="item.label"
                  :value="item.value" />
              </template>
            </DbSelect>
            <DbInput
              v-else-if="type === 'textarea'"
              v-bind="{ ...attrs, ...props }"
              ref="inputRef"
              v-model="localValue"
              :placeholder="placeholder"
              :rows="5"
              type="textarea"
              @change="handleChange" />
            <DbInput
              v-else-if="type === 'input'"
              v-bind="{ ...attrs, ...props }"
              :model-value="localValue"
              type="text"
              @change="handleChange" />
            <DbInput
              v-else-if="type === 'number-input'"
              v-bind="{ ...attrs, ...props }"
              :allow-empty-value="false"
              :model-value="localValue"
              type="number"
              @change="handleChange" />
            <DbTagInput
              v-else-if="type === 'taginput'"
              v-bind="{ ...attrs, ...props }"
              allow-create
              :model-value="localValue"
              :multiple="!single"
              :split-fn="tagInputSplitFn"
              @change="handleChange" />
            <BkDatePicker
              v-else-if="type === 'datetime'"
              v-bind="{ ...attrs, ...props }"
              :clearable="false"
              :disabled-date="disableFn"
              :model-value="localValue"
              style="width: 100%"
              type="datetime"
              @change="handleChange">
            </BkDatePicker>
          </div>
        </slot>
      </div>
    </template>
  </BkPopConfirm>
</template>

<script setup lang="ts">
  import { type UnwrapRef, useAttrs, watch } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { batchSplitRegex } from '@common/regex';

  interface SelectOption {
    label: string;
    value: string | number;
  }

  interface SelectOptionGroup {
    children: SelectOption[];
    label: string;
  }

  interface Props {
    dataList?: (SelectOptionGroup | SelectOption)[];
    disableFn?: (date?: Date | number) => boolean;
    placeholder?: string;
    single?: boolean;
    title: string;
    titlePrefixType?: 'edit' | 'entry' | 'select';
    type?: 'select' | 'textarea' | 'input' | 'taginput' | 'datetime' | 'number-input';
    validator?: () => Promise<boolean> | boolean;
    width?: number;
  }

  type Emits = (e: 'change', value: UnwrapRef<typeof localValue>) => void;

  const props = withDefaults(defineProps<Props>(), {
    dataList: () => [],
    disableFn: () => false,
    placeholder: '',
    single: false,
    titlePrefixType: 'edit',
    type: 'select',
    width: 395,
  });

  const emits = defineEmits<Emits>();

  const isShow = defineModel<boolean>({
    default: false,
  });
  const slots = useSlots();

  const { t } = useI18n();
  const attrs = useAttrs();

  const titlePrefixTypeMap = {
    edit: t('统一设置'),
    entry: t('批量录入'),
    select: t('批量选择'),
  };

  const inputRef = ref();
  const localValue = ref<any>(props.type === 'taginput' ? [] : '');

  // disableFn 是「哪些日期不可选」的谓词，只给 datetime 分支的 disabled-date 用；
  // 其余类型没有对应语义，不要拿它当控件的 disabled，否则调用方一传日期谓词就会把所有输入框禁掉
  const tagInputSplitFn = (value: string) => value.split(batchSplitRegex);

  watch(
    () => props.dataList,
    () => {
      localValue.value = '';
    },
  );

  const handleChange = (value: UnwrapRef<typeof localValue>) => {
    // DbInput 不再内置 trim：单行输入框的 @change 入参是原始值，这里还原旧 BkInput 的首尾空白处理；
    // 多行文本不能 trim，否则结尾换行会在失焦时被吞掉
    localValue.value = props.type === 'input' && typeof value === 'string' ? value.trim() : value;
  };

  const handleConfirm = async () => {
    // 校验拦截
    if (props.validator) {
      try {
        const valid = await props.validator();
        if (!valid) {
          return;
        }
      } catch {
        return;
      }
    }

    handleConfirmChange();
  };

  const handleConfirmChange = () => {
    emits('change', localValue.value);
    isShow.value = false;
  };

  const handleAfterShow = () => {
    if (props.type === 'textarea') {
      nextTick(() => {
        inputRef.value?.focus();
      });
    }
  };
</script>

<style lang="less">
  .batch-edit-column-select {
    margin-bottom: 30px;

    & + .bk-pop-confirm-footer {
      button {
        width: 60px;
      }
    }

    .main-title {
      margin-bottom: 20px;
      font-size: 16px;
      color: #313238;
    }

    .edit-title {
      margin-bottom: 6px;
    }

    .input-box {
      height: 32px;
    }

    .dbm-textarea {
      resize: none;
    }
  }
</style>
