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
    v-bkloading="{ loading: isLoading }"
    class="cluster-detail-dialog-mode">
    <template v-if="data">
      <DisplayBox
        cluster-detail-router-name="tendbsingleDetail"
        :data="data">
        <template v-if="data.isOnline">
          <AuthButton
            v-db-console="'mysql.singleClusterList.authorize'"
            action-id="mysql_authorize"
            class="ml-4"
            :permission="data.permission.mysql_authorize"
            :resource="data.id"
            size="small"
            @click="handleShowAuthorize">
            {{ t('授权') }}
          </AuthButton>
          <AuthRouterLink
            v-db-console="'mysql.singleClusterList.webconsole'"
            action-id="mysql_webconsole"
            class="ml-4"
            :permission="data.permission.mysql_webconsole"
            :resource="data.id"
            target="_blank"
            :to="{
              name: 'MySQLWebconsole',
              query: {
                clusterId: props.clusterId,
              },
            }">
            <BkButton
              :disabled="data.operationDisabled"
              size="small">
              Webconsole
            </BkButton>
          </AuthRouterLink>
          <AuthButton
            v-db-console="'mysql.singleClusterList.exportData'"
            action-id="mysql_dump_data"
            class="ml-4"
            :permission="data.permission.mysql_dump_data"
            :resource="data.id"
            size="small"
            @click="handleShowDataExportSlider">
            {{ t('导出数据') }}
          </AuthButton>
        </template>
        <MoreActionExtend v-db-console="'mysql.singleClusterList.moreOperation'">
          <template #trigger>
            <BkButton
              class="ml-4"
              size="small"
              style="padding: 0 6px">
              <DbIcon type="more" />
            </BkButton>
          </template>
          <div
            v-if="data.isOnline"
            v-db-console="'mysql.singleClusterList.disable'">
            <OperationBtnStatusTips :data="data">
              <AuthButton
                action-id="mysql_enable_disable"
                :disabled="Boolean(data.operationTicketId)"
                :permission="data.permission.mysql_enable_disable"
                :resource="data.id"
                text
                @click="handleDisableCluster([data])">
                {{ t('禁用') }}
              </AuthButton>
            </OperationBtnStatusTips>
          </div>
          <div
            v-else
            v-db-console="'mysql.singleClusterList.enable'">
            <OperationBtnStatusTips :data="data">
              <AuthButton
                action-id="mysql_enable_disable"
                :disabled="data.isStarting"
                :permission="data.permission.mysql_enable_disable"
                :resource="data.id"
                text
                @click="handleEnableCluster([data])">
                {{ t('启用') }}
              </AuthButton>
            </OperationBtnStatusTips>
          </div>
          <div v-db-console="'mysql.singleClusterList.delete'">
            <OperationBtnStatusTips :data="data">
              <AuthButton
                v-bk-tooltips="{
                  disabled: data.isOffline,
                  content: t('删除前需先禁用集群'),
                }"
                action-id="mysql_destroy"
                :disabled="data.isOnline || Boolean(data.operationTicketId)"
                :permission="data.permission.mysql_destroy"
                :resource="data.id"
                text
                @click="handleDeleteCluster([data])">
                {{ t('删除') }}
              </AuthButton>
            </OperationBtnStatusTips>
          </div>
          <ClusterDomainDnsRelation
            v-if="data.isOnline"
            :data="data" />
        </MoreActionExtend>
      </DisplayBox>
      <ActionPanel
        :cluster-data="data"
        :cluster-role-node-group="clusterRoleNodeGroup"
        :cluster-type="ClusterTypes.TENDBSINGLE">
        <template #infoContent>
          <ClusterStateInfo
            :cluster-type="ClusterTypes.TENDBSINGLE"
            :data="data">
            <BaseInfo
              :cluster-type="ClusterTypes.TENDBSINGLE"
              :data="data"
              @refresh="fetchDetailData">
              <template #moduleName>
                <ModuleNameInfo
                  :cluster-type="ClusterTypes.TENDBSINGLE"
                  :data="data" />
              </template>
            </BaseInfo>
          </ClusterStateInfo>
        </template>
      </ActionPanel>
      <ClusterAuthorize
        v-model="isAuthorizeShow"
        :account-type="AccountTypes.MYSQL"
        :cluster-types="[ClusterTypes.TENDBSINGLE]"
        :selected="[data]" />
    </template>
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import TendbsingleDetailModel from '@services/model/mysql/tendbsingle-detail';
  import { getTendbsingleDetail } from '@services/source/tendbsingle';

  import { AccountTypes, ClusterTypes, TicketTypes } from '@common/const';

  import MoreActionExtend from '@components/more-action-extend/Index.vue';

  import ClusterAuthorize from '@views/db-manage/common/cluster-authorize/Index.vue';
  import {
    ActionPanel,
    BaseInfo,
    BaseInfoField,
    ClusterStateInfo,
    DisplayBox,
  } from '@views/db-manage/common/cluster-details';
  import ClusterDomainDnsRelation from '@views/db-manage/common/cluster-domain-dns-relation/Index.vue';
  import { useOperateClusterBasic } from '@views/db-manage/common/hooks';
  import OperationBtnStatusTips from '@views/db-manage/common/OperationBtnStatusTips.vue';

  interface Props {
    clusterId: number;
  }

  type Emits = (e: 'change') => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { ModuleNameInfo } = BaseInfoField;

  const { t } = useI18n();
  const router = useRouter();

  const data = ref<TendbsingleDetailModel>();

  /** 集群授权 */
  const isAuthorizeShow = ref(false);

  const clusterRoleNodeGroup = computed(() => {
    return {
      Orphan: data.value?.masters || [],
    };
  });

  const { loading: isLoading, run: fetchClusterDetail } = useRequest(getTendbsingleDetail, {
    manual: true,
    onSuccess(result) {
      data.value = result;
    },
  });

  const fetchDetailData = () => {
    fetchClusterDetail({
      id: props.clusterId,
    });
  };

  const { handleDeleteCluster, handleDisableCluster, handleEnableCluster } = useOperateClusterBasic(
    ClusterTypes.TENDBSINGLE,
    {
      onSuccess: () => {
        fetchDetailData();
        emits('change');
      },
    },
  );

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

  const handleShowAuthorize = () => {
    isAuthorizeShow.value = true;
  };

  const handleShowDataExportSlider = () => {
    router.push({
      name: TicketTypes.MYSQL_DUMP_DATA,
      query: {
        clusterId: data.value?.id.toString() || '',
      },
    });
  };
</script>

<style lang="less">
  .cluster-detail-dialog-mode {
    height: 100%;
    min-height: 500px;
    background: #fff;
  }
</style>
