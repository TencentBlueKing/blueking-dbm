<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
-->

<template>
  <div
    v-if="isShowResults"
    class="key-shard-query-result-page">
    <div class="mt-24 mb-12 key-shard-query-result-title">
      {{ t('查询结果') }}
    </div>
    <BkLoading
      v-if="isLoading"
      class="key-shard-query-loading-wrapper"
      loading
      mode="spin"
      :opacity="1"
      theme="primary" />
    <div v-else>
      <div class="key-shard-query-summary mb-12">
        <span>{{ t('共m条', [queryResult?.total || 0]) }}</span>
        <span>{{ t('耗时：m 秒', [(queryResult?.elapsed || 0).toFixed(3)]) }}</span>
        <span>
          {{ t('成功集群') }}：
          <span class="key-shard-query-success">{{ queryResult?.success_cluster_count || 0 }}</span>
        </span>
        <span>
          {{ t('失败集群') }}：
          <BkButton
            v-if="queryResult?.failed_cluster_count"
            class="key-shard-query-failed"
            text
            @click="isShowFailedClusters = true">
            {{ queryResult.failed_cluster_count }}
          </BkButton>
          <span v-else>0</span>
        </span>
        <BkButton
          v-bk-tooltips="{ content: t('暂无数据'), disabled: !!resultRows.length }"
          class="key-shard-query-export"
          :disabled="!resultRows.length"
          text
          theme="primary"
          @click="handleExport">
          {{ t('导出结果') }}
        </BkButton>
      </div>
      <PrimaryTable
        :data="resultRows"
        :empty="t('所有集群均未返回结果，请确认集群仍在管理范围内')"
        row-key="index">
        <TableColumn
          col-key="domain"
          ellipsis
          :min-width="280"
          :title="t('集群')" />
        <TableColumn
          col-key="key"
          ellipsis
          :min-width="280"
          title="Key" />
        <TableColumn
          col-key="master"
          :min-width="200"
          title="Master">
          <template #default="{ row }: { row: KeyShardQueryRow }">
            <span>{{ row.master }}</span>
            <DbIcon
              v-bk-tooltips="t('复制')"
              class="key-shard-query-copy ml-4"
              type="copy"
              @click="execCopy(row.master)" />
          </template>
        </TableColumn>
        <TableColumn
          col-key="slave"
          :min-width="200"
          title="Slave">
          <template #default="{ row }: { row: KeyShardQueryRow }">
            <span>{{ row.slave }}</span>
            <DbIcon
              v-if="row.slave !== '-'"
              v-bk-tooltips="t('复制')"
              class="key-shard-query-copy ml-4"
              type="copy"
              @click="execCopy(row.slave)" />
          </template>
        </TableColumn>
      </PrimaryTable>
    </div>
    <DbDialog
      v-model:is-show="isShowFailedClusters"
      :show-confirm="false"
      show-footer
      :show-leave-confirm="false"
      :title="t('失败集群清单')"
      :width="640">
      <PrimaryTable
        :data="failedClusterRows"
        row-key="domain">
        <TableColumn
          col-key="domain"
          :min-width="280"
          :title="t('集群')" />
      </PrimaryTable>
    </DbDialog>
  </div>
</template>

<script setup lang="ts">
  import dayjs from 'dayjs';
  import { useI18n } from 'vue-i18n';

  import type KeyShardQuery from '@services/model/redis/keyShardQuery';
  import type { KeyShardQueryRow } from '@services/model/redis/keyShardQuery';
  import { queryKeyShard } from '@services/source/redisToolbox';

  import { execCopy, exportExcelFile } from '@utils';

  const { t } = useI18n();

  const isShowResults = ref(false);
  const isShowFailedClusters = ref(false);
  const isLoading = ref(false);
  const queryResult = shallowRef<KeyShardQuery>();
  let queryRevision = 0;

  const resultRows = computed(() => queryResult.value?.results.map((row, index) => ({ ...row, index })) || []);
  const failedClusterRows = computed(() => queryResult.value?.failed_clusters.map((domain) => ({ domain })) || []);

  const reset = () => {
    queryRevision += 1;
    isShowResults.value = false;
    isShowFailedClusters.value = false;
    isLoading.value = false;
    queryResult.value = undefined;
  };

  const run = async (rows: { domain: string; keys: string[] }[]) => {
    queryRevision += 1;
    const revision = queryRevision;
    isShowResults.value = true;
    isShowFailedClusters.value = false;
    isLoading.value = true;
    queryResult.value = undefined;
    try {
      const result = await queryKeyShard({ rows });
      // 输入变更、重置或离开页面后，丢弃旧请求返回的数据。
      if (revision === queryRevision) {
        queryResult.value = result;
      }
    } finally {
      if (revision === queryRevision) {
        isLoading.value = false;
      }
    }
  };

  const handleExport = () => {
    if (!queryResult.value) {
      return;
    }
    // 导出列顺序与结果表一致，Key 始终作为文本写入。
    /* eslint-disable perfectionist/sort-objects */
    const rows = queryResult.value.results.map((row) => ({
      [t('集群')]: row.domain,
      Key: row.key,
      Master: row.master,
      Slave: row.slave,
    }));
    /* eslint-enable perfectionist/sort-objects */
    exportExcelFile(
      rows,
      Array.from({ length: 4 }, () => ({ width: 40 })),
      t('查询结果'),
      `${t('查询Key所在分片')}_${dayjs().format('YYYYMMDD')}.xlsx`,
    );
  };

  defineExpose({
    reset,
    run,
  });
</script>

<style lang="less" scoped>
  .key-shard-query-result-page {
    .key-shard-query-result-title {
      font-size: 14px;
      font-weight: 700;
      line-height: 22px;
      color: #313238;
    }

    .key-shard-query-loading-wrapper {
      display: flex;
      width: 100%;
      min-height: 400px;
      align-items: center;
      justify-content: center;
    }

    .key-shard-query-summary {
      display: flex;
      min-height: 40px;
      padding: 8px 16px;
      font-size: 12px;
      background: #f5f7fa;
      flex-wrap: wrap;
      align-items: center;
      gap: 16px;
    }

    .key-shard-query-success {
      color: #2dcb56;
    }

    .key-shard-query-failed {
      color: #ea3636;
    }

    .key-shard-query-export {
      margin-left: auto;
    }

    .key-shard-query-copy {
      color: #3a84ff;
      cursor: pointer;
      visibility: hidden;
    }

    :deep(tr:hover) {
      .key-shard-query-copy {
        visibility: visible;
      }
    }
  }
</style>
