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
    class="cluster-preview-dialog"
    :is-show="isShow"
    :title="title"
    width="80%"
    @closed="handleClose">
    <div class="cluster-preview-content">
      <DbQuickSearch
        v-model="searchSelectValue"
        class="mb-16"
        :data="searchSelectData"
        parse-url
        @change="handleChangeValues" />
      <BkLoading :loading="loading">
        <PrimaryTable
          :columns="columns"
          :data="mongoList?.results || []"
          :height="474">
          <template #empty>
            <EmptyStatus
              :is-anomalies="isAnomalies"
              :is-searching="Object.keys(searchSelectValue).length > 0"
              @clear-search="handleClearSearch"
              @refresh="fetchCluster" />
          </template>
        </PrimaryTable>
        <div
          v-if="pagination.count >= 10"
          class="table-footer">
          <DbPagination
            v-bind="pagination"
            :model-value="pagination.current"
            @change="handleChangePage"
            @limit-change="handeChangeLimit" />
        </div>
      </BkLoading>
    </div>
    <template #footer>
      <BkButton @click="handleClose">
        {{ t('关闭') }}
      </BkButton>
    </template>
  </DbDialog>
</template>

<script setup lang="tsx">
  import type { PrimaryTableCol } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getMongoList } from '@services/source/mongodb';

  import { useDefaultPagination } from '@hooks';

  import { isValidDomainSearchValue } from '@common/regex';

  import RenderClusterStatus from '@components/cluster-status/Index.vue';
  import EmptyStatus from '@components/empty-status/EmptyStatus.vue';

  interface Props {
    clusterIds?: number[];
    title: string;
  }

  const props = withDefaults(defineProps<Props>(), {
    clusterIds: () => [],
  });
  const isShow = defineModel<boolean>({
    required: true,
  });

  const { t } = useI18n();

  const columns: PrimaryTableCol[] = [
    {
      colKey: 'master_domain',
      ellipsis: true,
      title: t('域名'),
    },
    {
      colKey: 'cluster_name',
      ellipsis: true,
      title: t('集群'),
    },
    {
      cell: (_, { row }) => <RenderClusterStatus data={row.status} />,
      colKey: 'status',
      title: t('状态'),
    },
  ];

  const searchSelectData = [
    {
      id: 'domain',
      name: t('域名'),
      type: 'input' as const,
      validator: isValidDomainSearchValue,
    },
    {
      id: 'name',
      name: t('集群'),
      type: 'input' as const,
    },
  ];

  const isAnomalies = ref(false);
  const searchSelectValue = ref<Record<string, string>>({});
  const pagination = ref(useDefaultPagination());

  const {
    data: mongoList,
    loading,
    run: getMongoListRun,
  } = useRequest(getMongoList, {
    manual: true,
    onError() {
      pagination.value.count = 0;
      isAnomalies.value = true;
    },
    onSuccess(mongoList) {
      pagination.value.count = mongoList.count;
      isAnomalies.value = false;
    },
  });

  watch(isShow, (newVal) => {
    if (newVal) {
      handleChangePage(1);
    }
  });

  const fetchCluster = () => {
    getMongoListRun({
      cluster_ids: props.clusterIds.join(','),
      ...pagination.value.getFetchParams(),
      ...searchSelectValue.value,
    });
  };

  const handleChangePage = (value: number) => {
    pagination.value.current = value;
    fetchCluster();
  };

  const handeChangeLimit = (value: number) => {
    pagination.value.limit = value;
    handleChangePage(1);
  };

  const handleChangeValues = () => {
    nextTick(() => {
      handleChangePage(1);
    });
  };

  const handleClearSearch = () => {
    searchSelectValue.value = {};
    handleChangePage(1);
  };

  const handleClose = () => {
    isShow.value = false;
    searchSelectValue.value = {};
    pagination.value = useDefaultPagination();
  };
</script>

<style lang="less" scoped>
  .cluster-preview-dialog {
    width: 80%;
    max-width: 1600px;
    min-width: 1200px;
  }

  .cluster-preview-content {
    padding-bottom: 24px;

    .table-footer {
      display: flex;
      justify-content: flex-end;
      margin-top: 12px;
    }
  }
</style>
