<template>
  <BkRadioGroup
    v-model="modelValue"
    style="display: block">
    <BkRadio
      v-if="ticketList.every((item) => item.hasAction('TERMINATE_TICKET'))"
      label="TERMINATE"
      style="margin-left: 0">
      <DbTag
        theme="danger"
        type="stroke">
        {{ t('终止单据') }}
      </DbTag>
      <span class="ml-4">{{ t('终止后，单据将作废处理') }}</span>
    </BkRadio>
  </BkRadioGroup>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import TicketModel from '@services/model/ticket/ticket';

  defineProps<{
    ticketList: TicketModel<unknown>[];
  }>();

  const modelValue = defineModel<string>();

  const { t } = useI18n();

  setTimeout(() => {
    modelValue.value = 'TERMINATE';
  });
</script>
