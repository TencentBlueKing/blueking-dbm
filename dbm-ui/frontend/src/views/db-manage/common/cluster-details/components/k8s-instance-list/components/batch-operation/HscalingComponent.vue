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
  <DbDialog
    ref="dialog"
    v-model:is-show="isShow"
    quick-close>
    <template #header>
      <div class="k8s-instance-list-hscaling-component-header">
        {{ t('水平扩容') }}
        <div class="header-divider ml-8 mr-8" />
        <div class="header-role">{{ role }}</div>
      </div>
    </template>
    <div class="k8s-instance-list-hscaling-component mt-24">
      <DbForm
        ref="form"
        label-width="0"
        :model="formData">
        <DbFormItem
          property="count"
          required>
          <div class="form-box">
            <div class="box-label">{{ t('节点数') }}</div>
            <div class="box-count">{{ count }}</div>
            <div class="box-arrow mr-24">
              <DbIcon type="arrow-right" />
            </div>
            <DbInput
              v-model="formData.count"
              :allow-empty-value="false"
              :max="limit.max"
              :min="min"
              style="width: 200px"
              type="number" />
          </div>
        </DbFormItem>
      </DbForm>
    </div>
    <template #footer>
      <BkButton
        class="mr-8"
        :disabled="isSubmittingDisabled"
        :loading="isSubmittingLoading"
        theme="primary"
        @click="handleConfirm">
        {{ t('确定') }}
      </BkButton>
      <BkButton
        :disabled="isSubmittingLoading"
        @click="handleCancel">
        {{ t('取消') }}
      </BkButton>
    </template>
  </DbDialog>
</template>

<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import { hscalingComponent } from '@services/source/kubernetesToolbox';

  import { useCreateTicketFeedback } from '@hooks';

  import { useUserProfile } from '@stores';

  interface Props {
    clusterData: {
      cluster_name: string;
      k8s_cluster_name: string;
      namespace: string;
    };
    count: number;
    role: string;
  }

  type Emits = (e: 'success') => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const isShow = defineModel<boolean>();

  const { t } = useI18n();
  const userProfile = useUserProfile();
  const { confirmDuplicateTicket, showTicketSuccessMessage } = useCreateTicketFeedback();

  const dialogRef = useTemplateRef('dialog');
  const formRef = useTemplateRef('form');

  const formData = ref({
    count: '' as number | '',
  });

  const isSubmittingLoading = ref(false);

  const min = computed(() => props.count + 1);

  const isSubmittingDisabled = computed(() => {
    const beforeCount = props.count;
    const { count: afterCount } = formData.value;

    return !afterCount || beforeCount >= afterCount;
  });

  const limit = computed(() => {
    const limitMap = {
      pd: {
        max: undefined,
      },
      qdrant: {
        max: 100,
      },
      surreal: {
        max: 100,
      },
      tikv: {
        max: 100,
      },
      vminsert: {
        max: 100,
      },
      vmselect: {
        max: 100,
      },
      vmstorage: {
        max: 100,
      },
    };
    return limitMap[props.role as keyof typeof limitMap];
  });

  const getHscalingParams = (ignoreDuplication = false) => {
    const { count } = formData.value;
    return {
      bk_username: userProfile.username,
      clusterName: props.clusterData.cluster_name,
      horizontalScaling: [
        {
          componentName: props.role,
          scaleOut: {
            replicaChanges: Number(count) - props.count,
          },
        },
      ],
      k8sClusterName: props.clusterData.k8s_cluster_name,
      namespace: props.clusterData.namespace,
      ...(ignoreDuplication ? { ignoreDuplication: true } : {}),
    };
  };

  const requestHscaling = async (ignoreDuplication = false) => {
    const response = await hscalingComponent(getHscalingParams(ignoreDuplication));
    isShow.value = false;
    // vmstorage 专用 flow 返回 ticket_id，展示带单据链接的成功提示；其余组件返回 success 事件，展示普通成功提示
    if ('ticket_id' in response) {
      showTicketSuccessMessage(response.ticket_id);
      return response;
    }
    emits('success');
    return response;
  };

  const handleSubmit = async () => {
    try {
      isSubmittingLoading.value = true;
      await requestHscaling();
    } catch (error) {
      const { code, data } = error as {
        code: number;
        data?: {
          duplicate_ticket_id?: number;
        };
      } & Error;
      if (code !== 8704005 || !data?.duplicate_ticket_id) {
        return;
      }

      await confirmDuplicateTicket(data.duplicate_ticket_id, async () => {
        const response = await requestHscaling(true);
        return 'ticket_id' in response ? response.ticket_id : undefined;
      });
    } finally {
      isSubmittingLoading.value = false;
    }
  };

  watch(isShow, () => {
    if (isShow.value) {
      formData.value = {
        count: '',
      };

      formRef.value?.clearValidate();
    }
  });

  const handleConfirm = async () => {
    await formRef.value!.validate();

    await handleSubmit();
  };

  // 点取消按钮：内容编辑过先弹离开确认
  const handleCancel = async () => {
    if (await dialogRef.value!.beforeClose()) {
      isShow.value = false;
    }
  };
</script>

<style lang="less">
  .k8s-instance-list-hscaling-component-header {
    display: flex;
    align-items: center;

    .header-divider {
      width: 1px;
      height: 12px;
      background: #dcdee5;
    }

    .header-role {
      font-size: 14px;
      color: #979ba5;
    }
  }

  .k8s-instance-list-hscaling-component {
    .form-box {
      display: flex;
      padding: 8px;
      justify-content: space-between;
      align-items: center;
      background-color: #f5f7fa;

      .box-label {
        width: 60px;
        font-size: 14px;
        font-weight: bolder;
        color: #313238;
      }

      .box-count {
        width: 60px;
        font-size: 12px;
      }

      .box-arrow {
        width: 24px;
        height: 24px;
        font-size: 16px;
        line-height: 24px;
        color: #979ba5;
        text-align: center;
        background-color: #d8d8d8;
        border-radius: 999px;
      }
    }

    .bk-form-error {
      left: 224px;
    }
  }
</style>
