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
  <SmartAction class="db-toolbox">
    <BkAlert
      class="mb-20"
      closable
      theme="info"
      :title="t('按集群拓扑定位 Key 归属的分片，返回该分片的 Master 与 Slave。')" />
    <BatchInput
      :config="batchInputConfig"
      @change="handleBatchInput" />
    <DbForm
      ref="formRef"
      class="mt-16 mb-16 toolbox-form"
      form-type="vertical"
      :model="formData">
      <EditableTable
        :key="tableKey"
        ref="tableRef"
        class="mt-20 mb-20"
        :model="formData.tableData"
        :rules="tableRules">
        <EditableRow
          v-for="(rowData, index) in formData.tableData"
          :key="index">
          <ClusterColumn
            v-model="rowData.cluster"
            :label="t('集群')"
            :selected="selected"
            @batch-edit="handleClusterBatchEdit" />
          <EditableColumn
            :label="t('集群架构')"
            :min-width="180"
            readonly>
            <EditableBlock
              v-model="rowData.cluster.cluster_type_name"
              :placeholder="t('自动生成')" />
          </EditableColumn>
          <KeyColumn
            v-model="rowData.keys"
            @batch-edit="handleKeyBatchEdit" />
          <OperationColumn
            v-model:table-data="formData.tableData"
            :create-row-method="createRowData" />
        </EditableRow>
      </EditableTable>
    </DbForm>
    <template #action>
      <AuthButton
        :key="selected[0]?.id || 0"
        v-bk-tooltips="{ content: t('请填写集群及每行至少一个 Key'), disabled: queryAvailable }"
        action-id="redis_manage"
        :biz-id="bkBizId"
        class="mr-8 w-88"
        :disabled="!queryAvailable"
        :loading="isQuerying"
        :permission="selected[0]?.id ? 'normal' : true"
        :resource="selected[0]?.id || ''"
        theme="primary"
        @click="handleQuery">
        {{ t('查询') }}
      </AuthButton>
      <DbResetButton
        class="ml-8"
        :confirm-handler="handleReset" />
    </template>
  </SmartAction>
  <QueryResult ref="queryResultRef" />
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import type RedisModel from '@services/model/redis/redis';
  import type { filterClusters } from '@services/source/dbbase';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import ClusterColumn from '@views/db-manage/redis/common/toolbox-field/cluster-column/Index.vue';
  import KeyColumn, { splitKeys } from '@views/db-manage/redis/key-shard-query/components/KeyColumn.vue';
  import QueryResult from '@views/db-manage/redis/key-shard-query/components/QueryResult.vue';

  import { random } from '@utils';

  interface IDataRow {
    cluster: { cluster_type_name?: string } & Partial<ServiceReturnType<typeof filterClusters>[number]>;
    keys: string[];
  }

  const createRowData = (values: Partial<IDataRow> = {}): IDataRow => ({
    cluster: { id: 0, master_domain: '', ...values.cluster },
    keys: [...(values.keys || [])],
  });

  const { t } = useI18n();
  const router = useRouter();
  const bkBizId = window.PROJECT_CONFIG.BIZ_ID;
  const formRef = useTemplateRef('formRef');
  const tableRef = useTemplateRef('tableRef');
  const queryResultRef = ref<InstanceType<typeof QueryResult>>();

  const formData = reactive({ tableData: [createRowData()] });
  const tableKey = ref(random());
  const isQuerying = ref(false);

  const batchInputConfig = [
    {
      case: 'tendisplus-prod-01.dba.db',
      key: 'domain',
      label: t('集群'),
    },
    {
      case: 'user:rank:10086,session:token:abc',
      key: 'keys',
      label: 'Key',
    },
  ];

  const selected = computed(() =>
    formData.tableData
      .filter((row) => row.cluster.master_domain)
      .map((row) => ({
        cluster_type: row.cluster.cluster_type || '',
        id: row.cluster.id || 0,
        master_domain: row.cluster.master_domain || '',
      })),
  );
  const queryAvailable = computed(() =>
    formData.tableData.every((row) => row.cluster.master_domain && row.keys.length),
  );

  const tableRules = {
    'cluster.master_domain': [
      {
        message: t('最多查询 20 个集群'),
        trigger: 'change',
        validator: () => formData.tableData.length <= 20,
      },
      {
        message: t('集群域名最长 255 个字符'),
        trigger: 'change',
        validator: (domain: string) => Array.from(domain).length <= 255,
      },
    ],
    keys: [
      {
        message: t('所有集群的 Key 数量合计最多 100 个'),
        trigger: 'change',
        validator: () => formData.tableData.reduce((count, row) => count + row.keys.length, 0) <= 100,
      },
    ],
  };

  // 只监听实际录入值，架构等异步反查信息回填不会令有效查询作废。
  watch(
    () => JSON.stringify(formData.tableData.map((row) => [row.cluster.master_domain, row.keys])),
    () => {
      queryResultRef.value?.reset();
    },
    { flush: 'sync' },
  );

  const replaceRows = (rows: IDataRow[]) => {
    formData.tableData = rows.length ? rows : [createRowData()];
    tableKey.value = random();
  };

  const handleBatchInput = (data: Record<string, string>[], isClear: boolean) => {
    const rows = data.map((item) => ({
      domain: item.domain || '',
      keys: splitKeys(item.keys || ''),
    }));
    const currentRows = isClear ? [] : formData.tableData.filter((row) => row.cluster.master_domain);
    const domains = new Set(currentRows.map((row) => row.cluster.master_domain));
    const newRows: IDataRow[] = [];
    rows.forEach((row) => {
      if (row.domain && !domains.has(row.domain)) {
        domains.add(row.domain);
        newRows.push(createRowData({ cluster: { master_domain: row.domain }, keys: row.keys }));
      }
    });
    replaceRows([...currentRows, ...newRows]);
  };

  const handleClusterBatchEdit = (clusters: RedisModel[]) => {
    const currentRows = formData.tableData.filter((row) => row.cluster.master_domain);
    const domains = new Set(currentRows.map((row) => row.cluster.master_domain));
    const newRows = clusters
      .filter((cluster) => {
        if (domains.has(cluster.master_domain)) {
          return false;
        }
        domains.add(cluster.master_domain);
        return true;
      })
      .map((cluster) => createRowData({ cluster }));
    replaceRows([...currentRows, ...newRows]);
  };

  const handleKeyBatchEdit = (keys: string[]) => {
    formData.tableData.forEach((row) => {
      if (row.cluster.master_domain) {
        Object.assign(row, { keys: [...keys] });
      }
    });
  };

  const handleQuery = async () => {
    if (isQuerying.value) {
      return;
    }
    isQuerying.value = true;
    queryResultRef.value?.reset();
    try {
      await nextTick();
      await formRef.value!.validate();
      await tableRef.value!.validate();
      await queryResultRef.value?.run(
        formData.tableData.map((row) => ({
          domain: row.cluster.master_domain!,
          keys: [...row.keys],
        })),
      );
    } catch {
      // 表单错误留在单元格；接口错误和 IAM 申请由请求层处理。
    } finally {
      isQuerying.value = false;
    }
  };

  const handleReset = () => {
    queryResultRef.value?.reset();
    replaceRows([createRowData()]);
  };

  defineExpose({
    routerBack() {
      router.push({ name: 'RedisToolboxIndex' });
    },
  });
</script>
