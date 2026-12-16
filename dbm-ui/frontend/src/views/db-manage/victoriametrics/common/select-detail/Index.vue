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
  <div
    v-bkloading="{ loading: isLoading }"
    class="cluster-detail-dialog-mode">
    <template v-if="data">
      <DisplayBox
        cluster-detail-router-name="VictoriametricsSelectDetail"
        :data="data">
        <a
          v-if="data.isOnline"
          v-db-console="'victoriametrics.selectList.manage'"
          class="ml-4"
          :href="data.access_url"
          rel="noopener noreferrer"
          target="_blank">
          <BkButton size="small"> WebUI </BkButton>
        </a>
        <div class="ml-4">
          <OperationBtnStatusTips :data="data">
            <AuthButton
              v-bk-tooltips="{
                disabled: data.isClusterNormal,
                content: t('集群状态非正常，无法修改'),
                placement: 'right',
              }"
              action-id="k8s_victoriametrics_manage"
              :disabled="data.operationDisabled"
              :permission="data.permission.k8s_victoriametrics_manage"
              :resource="data.id"
              size="small"
              @click="handleModifyStorageSource(data)">
              {{ t('修改存储来源集群') }}
            </AuthButton>
          </OperationBtnStatusTips>
        </div>
        <div
          v-if="data.isOnline"
          v-db-console="'victoriametrics.selectList.disable'"
          class="ml-4">
          <OperationBtnStatusTips :data="data">
            <AuthButton
              action-id="k8s_vm_enable_disable"
              :disabled="Boolean(data.operationTicketId)"
              :permission="data.permission.k8s_vm_enable_disable"
              :resource="data.id"
              size="small"
              @click="handleDisableCluster([data])">
              {{ t('禁用') }}
            </AuthButton>
          </OperationBtnStatusTips>
        </div>
        <div
          v-if="data.isOnline"
          v-db-console="'victoriametrics.selectList.restart'"
          class="ml-4">
          <OperationBtnStatusTips :data="data">
            <AuthButton
              action-id="k8s_victoriametrics_manage"
              :disabled="data.isStarting"
              :permission="data.permission.k8s_victoriametrics_manage"
              :resource="data.id"
              size="small"
              @click="handleClusterRestart(data)">
              {{ t('重启') }}
            </AuthButton>
          </OperationBtnStatusTips>
        </div>
      </DisplayBox>
      <ActionPanel
        :cluster-data="data"
        :cluster-role-node-group="{}"
        :cluster-type="ClusterTypes.K8S_VICTORIAMETRICS_SELECT">
        <template #infoContent>
          <BaseInfo
            :cluster-type="ClusterTypes.K8S_VICTORIAMETRICS_SELECT"
            :data="data"
            @refresh="fetchDetailData">
            <template #queryEntry>
              <template v-if="data.SelectEntryDisplay">
                {{ data.SelectEntryDisplay }}
                <DbIcon
                  class="entry-copy-icon"
                  type="copy"
                  @click="handleCopy(data.SelectEntryDisplay)" />
              </template>
              <template v-else>--</template>
            </template>
            <template #storageSourceClusters>
              <div
                v-bkloading="{ loading: isLoading }"
                class="storage-source-clusters">
                <template v-if="storageClusters.length">
                  <div
                    v-for="item in storageClusters"
                    :key="item.id">
                    {{ item.cluster_name || item.immute_domain }}
                  </div>
                </template>
                <template v-if="unmatchedStorageNodes.length">
                  <div
                    v-for="node in unmatchedStorageNodes"
                    :key="node">
                    {{ node }}
                  </div>
                </template>
                <span v-if="!storageClusters.length && !unmatchedStorageNodes.length">--</span>
              </div>
            </template>
            <template #k8sClusterName>
              <K8SClusterName
                :cluster-type="ClusterTypes.K8S_VICTORIAMETRICS_SELECT"
                :data="data" />
            </template>
            <template #spec>
              <K8SSpec
                :cluster-type="ClusterTypes.K8S_VICTORIAMETRICS_SELECT"
                :data="data" />
            </template>
          </BaseInfo>
        </template>
        <template #instanceContent>
          <K8SInstanceList
            :cluster-data="data"
            :cluster-type="ClusterTypes.K8S_VICTORIAMETRICS_SELECT"
            role="vmselect"
            @refresh="handleRefresh" />
        </template>
      </ActionPanel>
      <ModifyStorageSource
        v-if="modifyClusterData"
        v-model:is-show="isShowModifyStorageSource"
        :cluster-data="modifyClusterData"
        @change="fetchDetailData" />
    </template>
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import VictoriametricsSelectDetailModel from '@services/model/victoriametrics/victoriametrics-select-detail';
  import { getVictoriametricsSelectDetail } from '@services/source/victoriametricsSelect';

  import { ClusterTypes } from '@common/const';

  import {
    ActionPanel,
    BaseInfo,
    DisplayBox,
    K8SClusterName,
    K8SInstanceList,
    K8SSpec,
  } from '@views/db-manage/common/cluster-details';
  import { useK8sClusterRestart, useOperateClusterBasic } from '@views/db-manage/common/hooks';
  import OperationBtnStatusTips from '@views/db-manage/common/OperationBtnStatusTips.vue';
  import ModifyStorageSource from '@views/db-manage/victoriametrics/common/modify-storage-source/Index.vue';

  import { execCopy } from '@utils';

  interface Props {
    clusterId: number;
  }

  type Emits = (e: 'change') => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const data = ref<VictoriametricsSelectDetailModel>();
  const isLoading = ref(false);
  const storageClusters = computed(() => data.value?.storage_clusters || []);
  const unmatchedStorageNodes = computed(() => data.value?.storage_nodes || []);
  const modifyClusterData = ref<{
    id: number;
    k8s_cluster_name: string;
  }>();
  const isShowModifyStorageSource = ref(false);

  const { run: fetchClusterDetail } = useRequest(getVictoriametricsSelectDetail, {
    manual: true,
    onAfter() {
      isLoading.value = false;
    },
    onSuccess(result) {
      data.value = result;
    },
    pollingInterval: 10 * 1000,
  });

  const fetchDetailData = () => {
    isLoading.value = true;
    fetchClusterDetail({
      id: props.clusterId,
    });
  };

  const handleModifyStorageSource = (clusterData: VictoriametricsSelectDetailModel) => {
    modifyClusterData.value = {
      id: clusterData.id,
      k8s_cluster_name: clusterData.k8s_cluster_name,
    };
    isShowModifyStorageSource.value = true;
  };

  const { handleDisableCluster } = useOperateClusterBasic(ClusterTypes.K8S_VICTORIAMETRICS, {
    onSuccess: () => {
      fetchDetailData();
      emits('change');
    },
  });

  const { handleClusterRestart } = useK8sClusterRestart(ClusterTypes.K8S_VICTORIAMETRICS, {
    onSuccess: () => {
      fetchDetailData();
      emits('change');
    },
  });

  watch(
    () => props.clusterId,
    () => {
      if (!props.clusterId) {
        return;
      }
      fetchDetailData();
    },
    {
      immediate: true,
    },
  );

  const handleRefresh = () => {
    fetchDetailData();
  };

  const handleCopy = (value: string) => {
    if (value) {
      execCopy(value);
    }
  };
</script>

<style lang="less">
  .cluster-detail-dialog-mode {
    height: 100%;
    min-height: 500px;
    background: #fff;

    .entry-copy-icon {
      margin-left: 6px;
      color: #3a84ff;
      cursor: pointer;
    }

    .storage-source-clusters {
      min-height: 20px;
    }
  }
</style>
