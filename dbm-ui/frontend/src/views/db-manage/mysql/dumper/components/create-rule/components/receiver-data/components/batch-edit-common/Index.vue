<template>
  <BkPopConfirm
    trigger="click"
    width="330"
    @after-show="handleAfterShow"
    @confirm="handleConfirm">
    <slot />
    <template #content>
      <div class="dumper-batch-edit-common mb-12">
        <div class="main-title mb-12">
          {{ t('批量编辑') }}
        </div>
        <div
          class="title-spot edit-title"
          style="font-weight: normal">
          {{ config.title }} <span class="required" />
        </div>
        <DbInput
          v-if="isShowInput"
          ref="inputRef"
          v-model.trim="localValue"
          :allow-empty-value="false"
          class="input-box"
          :min="1"
          :placeholder="config.placeholder"
          :type="config.type" />
        <MultipleInput
          v-if="config.type === 'textarea'"
          ref="multipleInputRef" />
      </div>
    </template>
  </BkPopConfirm>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import MultipleInput from './MultipleInput.vue';

  interface Props {
    config: {
      placeholder: string;
      title: string;
      type: 'text' | 'number' | 'password' | 'textarea';
    };
  }

  type Emits = (e: 'data-change', value: string[], isBatch: boolean) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const inputRef = ref();
  const multipleInputRef = ref();
  const localValue = ref('');

  const isShowInput = computed(() => ['number', 'password', 'text'].includes(props.config.type));

  const handleConfirm = () => {
    if (props.config.type === 'textarea') {
      const data = multipleInputRef.value.getValue();
      if (data.length > 0) {
        emits('data-change', data, true);
      }
    } else {
      emits('data-change', [localValue.value], false);
    }
    localValue.value = '';
  };

  const handleAfterShow = () => {
    nextTick(() => {
      if (isShowInput.value) {
        inputRef.value?.focus();
        return;
      }

      multipleInputRef.value?.focus();
    });
  };
</script>

<style lang="less">
  .dumper-batch-edit-common {
    & + .bk-pop-confirm-footer {
      button {
        width: 72px;
      }
    }

    .main-title {
      font-size: 12px;
      font-weight: 700;
      color: #63656e;
    }

    .edit-title {
      margin-bottom: 6px;
    }

    .input-box {
      height: 32px;
    }
  }
</style>
