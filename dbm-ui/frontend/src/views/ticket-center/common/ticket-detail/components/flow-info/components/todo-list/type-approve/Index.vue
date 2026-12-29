<template>
  <template v-if="data.type === FlowMode.TODO_TYPE_APPROVE">
    <Component
      :is="renderCom"
      :data="data"
      :flow-data="flowData"
      :modify-records="data.status === FlowMode.TODO_STATUS_TODO ? modifyRecords : undefined"
      :ticket-data="ticketData" />
  </template>
</template>
<script setup lang="ts">
  import FlowMode from '@services/model/ticket/flow';
  import type TicketModifyRecordModel from '@services/model/ticket/modify-record';
  import TicketModel from '@services/model/ticket/ticket';

  import StatusCommon from '../common';

  interface Props {
    data: FlowMode['todos'][number];
    flowData: FlowMode;
    modifyRecords?: TicketModifyRecordModel[];
    ticketData: TicketModel;
  }

  const props = defineProps<Props>();

  const renderCom = StatusCommon[props.data.status];
</script>
