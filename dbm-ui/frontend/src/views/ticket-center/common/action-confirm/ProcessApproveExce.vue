<template>
  <DbPopconfirm
    :confirm-handler="handleApproval"
    placement="bottom"
    :title="t('单据执行确认')"
    trigger="click"
    :width="300">
    <slot />
    <template #content>
      <div>
        {{ t('操作：') }}
        <DbTag
          class="mr-4"
          theme="success"
          type="stroke">
          {{ t('确认执行') }}
        </DbTag>
        <span>{{ t('确认后，单据将进入下一步骤') }}</span>
      </div>
    </template>
  </DbPopconfirm>
</template>
<script setup lang="ts">
  import { ref } from 'vue';
  import { useI18n } from 'vue-i18n';

  import FlowMode from '@services/model/ticket/flow';
  import TicketModel from '@services/model/ticket/ticket';
  import { batchProcessTicket, batchProcessTodo, handleTicketActionError } from '@services/source/ticketFlow';

  import { useEventBus } from '@hooks';

  import { type RequestErrorBody, TICKET_MODIFY_ERROR_CODE } from '@views/ticket-center/common/ticket-modify/constants';

  import { messageSuccess } from '@utils';

  interface Props {
    data: TicketModel<unknown>;
    // 传入时只处理这条待办，否则按单据处理
    todoData?: FlowMode<unknown>['todos'][number];
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const approveFormMode = reactive({
    remark: '',
  });

  const eventBus = useEventBus();

  const isSubmitting = ref(false);

  // 确认执行遇内容版本冲突（单据已被他人重新编辑）：刷新详情与列表，不按旧版本继续执行
  // 后端批量处理待办会把所有待办异常包装为同一错误码（如重复处理、非处理人），不能按错误码改写提示，
  // 因此不接管请求层报错，由请求层展示后端原始信息，这里只做刷新
  const handleApprovalError = (error: unknown) => {
    if ((error as RequestErrorBody | undefined)?.code === TICKET_MODIFY_ERROR_CODE.CONTENT_CHANGED) {
      eventBus.emit('refreshTicketData');
      eventBus.emit('refreshTicketStatus');
    }
    return Promise.reject(error);
  };

  const handleApproval = () => {
    isSubmitting.value = true;

    return Promise.resolve()
      .then(() => {
        if (props.todoData) {
          return batchProcessTodo({
            action: 'APPROVE',
            operations: [
              {
                params: {
                  ...approveFormMode,
                  version: props.data.version,
                },
                todo_id: props.todoData.id,
              },
            ],
          });
        }
        return batchProcessTicket({
          action: 'APPROVE',
          params: {
            ...approveFormMode,
            versions: { [props.data.id]: props.data.version },
          },
          ticket_ids: [props.data.id],
        });
      })
      .then(() => {
        messageSuccess(t('操作成功'));
        eventBus.emit('refreshTicketStatus');
      })
      .catch(handleApprovalError)
      .catch(handleTicketActionError(eventBus.emit))
      .finally(() => {
        isSubmitting.value = false;
      });
  };
</script>
