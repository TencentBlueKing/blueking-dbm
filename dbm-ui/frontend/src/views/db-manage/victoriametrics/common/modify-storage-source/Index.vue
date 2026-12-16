<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->
<template>
  <DbDialog
    v-model:is-show="isShow"
    :esc-close="false"
    :quick-close="false"
    :title="t('修改存储来源集群')"
    width="560">
    <template v-if="isShow">
      <div v-bkloading="{ loading: isDetailLoading || isBoundLoading }">
        <DbForm
          ref="formRef"
          form-type="vertical"
          :model="formData">
          <StorageSourceSelector
            ref="storageSourceSelectorRef"
            v-model="formData.storage_cluster_ids"
            :biz-id="bizId"
            :k8s-cluster-name="k8sClusterName"
            property="storage_cluster_ids" />
        </DbForm>
      </div>
    </template>
    <template #footer>
      <BkButton
        class="mr-8 w-88"
        :disabled="!isChanged"
        :loading="isSubmitting"
        theme="primary"
        @click="handleSubmit">
        {{ t('提交') }}
      </BkButton>
      <BkButton
        class="ml-8 w-88"
        :disabled="isSubmitting"
        @click="handleCancel">
        {{ t('取消') }}
      </BkButton>
    </template>
  </DbDialog>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import {
    getVictoriametricsSelectBoundStorageClusters,
    getVictoriametricsSelectDetail,
  } from '@services/source/victoriametricsSelect';

  import { useCreateTicket } from '@hooks';

  import { TicketTypes } from '@common/const';

  import DbForm from '@components/db-form/index.vue';

  import StorageSourceSelector from '../storage-source-selector/Index.vue';

  interface Props {
    clusterData: {
      id: number;
    };
  }

  type Emits = (e: 'change') => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();
  const isShow = defineModel<boolean>('isShow', {
    default: false,
  });

  const { t } = useI18n();
  const bizId = window.PROJECT_CONFIG.BIZ_ID;

  const formRef = ref<InstanceType<typeof DbForm>>();
  const storageSourceSelectorRef = ref<InstanceType<typeof StorageSourceSelector>>();
  const formData = reactive({
    storage_cluster_ids: [] as number[],
  });
  const k8sClusterName = ref('');
  const initialStorageClusterIds = ref<number[]>([]);

  const isChanged = computed(() => {
    const { storage_cluster_ids: currentIds } = formData;
    const initialIds = initialStorageClusterIds.value;
    return currentIds.length !== initialIds.length || currentIds.some((clusterId) => !initialIds.includes(clusterId));
  });

  const { loading: isDetailLoading, runAsync: fetchClusterDetail } = useRequest(getVictoriametricsSelectDetail, {
    manual: true,
  });
  const { loading: isBoundLoading, runAsync: fetchBoundClusters } = useRequest(
    getVictoriametricsSelectBoundStorageClusters,
    { manual: true },
  );

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    cluster_id: number;
    storage_cluster_ids: number[];
  }>(TicketTypes.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE, {
    isToolbox: false,
    onSuccess() {
      isShow.value = false;
      emits('change');
    },
    successMessage: t('操作提交成功'),
  });

  watch(
    isShow,
    async (show) => {
      if (!show) {
        return;
      }
      initialStorageClusterIds.value = [];
      formData.storage_cluster_ids = [];
      k8sClusterName.value = '';
      try {
        const [detail, boundData] = await Promise.all([
          fetchClusterDetail({ id: props.clusterData.id }),
          fetchBoundClusters({
            bk_biz_id: bizId,
            query_cluster_id: props.clusterData.id,
          }),
        ]);
        k8sClusterName.value = detail.k8s_cluster_name;
        const storageClusterOptions = boundData.results.map((item) => ({
          id: item.id,
          name: item.cluster_name || item.immute_domain,
        }));
        initialStorageClusterIds.value = storageClusterOptions.map((item) => item.id);
        formData.storage_cluster_ids = [...initialStorageClusterIds.value];
        nextTick(() => {
          storageSourceSelectorRef.value?.fillInitialClusters(storageClusterOptions);
        });
      } catch {
        // 请求失败时保留空态，loading 由 useRequest 自动复位
      }
    },
    { immediate: true },
  );

  const handleSubmit = async () => {
    if (!isChanged.value) {
      return;
    }
    await formRef.value!.validate();
    createTicketRun({
      details: {
        cluster_id: props.clusterData.id,
        storage_cluster_ids: [...formData.storage_cluster_ids],
      },
    });
  };

  const handleCancel = () => {
    isShow.value = false;
  };
</script>
