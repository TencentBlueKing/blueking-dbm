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
  <div>
    <SmartAction>
      <BkAlert
        class="mb-16"
        closable
        :title="t('仅支持内存版 Redis（TendisCache、RedisCluster、主从版），从 Slave 导出 RDB 后提取 Value。')" />
      <DbForm
        ref="form"
        class="mt-16 mb-24 toolbox-form"
        form-type="vertical"
        :model="formData">
        <BatchInput
          :config="batchInputConfig"
          @change="handleBatchInput" />
        <EditableTable
          :key="tableKey"
          ref="editableTable"
          class="mt-16 mb-24"
          :model="formData.tableData">
          <EditableRow
            v-for="(rowData, index) in formData.tableData"
            :key="index">
            <ClusterColumn
              v-model="rowData.cluster"
              :selected="selected"
              :tab-list-config="tabListConfig"
              @batch-edit="handleClusterBatchEdit" />
            <EditableColumn
              :label="t('架构版本')"
              readonly
              :width="300">
              <EditableBlock
                v-model="rowData.cluster.cluster_type_name"
                :placeholder="t('自动生成')">
              </EditableBlock>
            </EditableColumn>
            <KeyOperationColumn
              v-model="rowData.keys"
              field="keys"
              :label="t('精确 Key')"
              @batch-edit="handleBatchEdit">
            </KeyOperationColumn>
            <KeyOperationColumn
              v-model="rowData.white_regex"
              field="white_regex"
              :label="t('包含 Key')"
              @batch-edit="handleBatchEdit">
            </KeyOperationColumn>
            <KeyOperationColumn
              v-model="rowData.black_regex"
              field="black_regex"
              :label="t('排除 Key')"
              @batch-edit="handleBatchEdit">
            </KeyOperationColumn>
            <OperationColumn
              :create-row-method="createRowData"
              :table-data="formData.tableData" />
          </EditableRow>
        </EditableTable>
        <TicketPayload v-model="formData.payload" />
      </DbForm>
      <template #action>
        <BkButton
          class="w-88"
          :loading="isSubmitting"
          theme="primary"
          @click="handleSubmit">
          {{ t('提交') }}
        </BkButton>
        <DbResetButton
          class="ml-8"
          :confirm-handler="handleReset"
          :disabled="isSubmitting" />
      </template>
    </SmartAction>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import RedisModel from '@services/model/redis/redis';
  import { type Redis } from '@services/model/ticket/ticket';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { ClusterTypes, TicketTypes } from '@common/const';

  import { type TabItem } from '@components/cluster-selector/Index.vue';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';
  import ClusterColumn from '@views/db-manage/redis/common/toolbox-field/cluster-column/Index.vue';
  import KeyOperationColumn from '@views/db-manage/redis/common/toolbox-field/key-operation-column/Index.vue';

  import { random } from '@utils';

  const memoryClusterTypes = [
    ClusterTypes.PREDIXY_REDIS_CLUSTER,
    ClusterTypes.REDIS_INSTANCE,
    ClusterTypes.TWEMPROXY_REDIS_INSTANCE,
  ];

  interface IDataRow {
    black_regex: string;
    cluster: {
      bk_cloud_id: number;
      cluster_type: ClusterTypes | '';
      cluster_type_name: string;
      id: number;
      master_domain: string;
    };
    keys: string;
    white_regex: string;
  }

  const createRowData = (values = {} as Partial<IDataRow>) => ({
    black_regex: values.black_regex || '',
    cluster: Object.assign(
      {
        bk_cloud_id: 0,
        cluster_type: '' as ClusterTypes | '',
        cluster_type_name: '',
        id: 0,
        master_domain: '',
      },
      values.cluster,
    ),
    keys: values.keys || '',
    white_regex: values.white_regex || '',
  });

  const createDefaultFormData = () => ({
    payload: createTicketPayload(),
    tableData: [createRowData()],
  });

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();

  useTicketDetail<Redis.ValuesExtract>(TicketTypes.REDIS_VALUES_EXTRACT, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      Object.assign(formData, {
        payload: createTicketPayload(ticketDetail),
        tableData: details.rules.map((item) =>
          createRowData({
            black_regex: item.black_regex,
            cluster: {
              master_domain: item.domain,
            } as IDataRow['cluster'],
            keys: (item.keys || []).join('\n'),
            white_regex: item.white_regex,
          }),
        ),
      });
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    rules: {
      black_regex: string;
      cluster_id: number;
      domain: string;
      keys: string[];
      white_regex: string;
    }[];
  }>(TicketTypes.REDIS_VALUES_EXTRACT);

  const formRef = useTemplateRef('form');
  const editableTableRef = useTemplateRef('editableTable');

  const tableKey = ref(random());
  const formData = reactive(createDefaultFormData());

  const { masterDomain } = route.query as { masterDomain: string };
  if (masterDomain) {
    const domainList = masterDomain.split(',');
    Object.assign(formData, {
      tableData: domainList.map((domain) =>
        createRowData({
          cluster: {
            master_domain: domain,
          } as IDataRow['cluster'],
        }),
      ),
    });
  }

  const selected = computed(() =>
    formData.tableData.filter((item) => item.cluster.master_domain).map((item) => item.cluster),
  );

  const tabListConfig = {
    [ClusterTypes.REDIS]: {
      disabledRowConfig: [
        {
          handler: (data: RedisModel) =>
            data.operations.some((item) =>
              [TicketTypes.REDIS_DESTROY, TicketTypes.REDIS_INSTANCE_DESTROY].includes(item.ticket_type as TicketTypes),
            ),
          tip: t('集群删除中无法选择'),
        },
        {
          handler: (data: RedisModel) => !memoryClusterTypes.includes(data.cluster_type as ClusterTypes),
          tip: t('仅支持内存版 Redis'),
        },
      ],
    },
  } as unknown as Record<string, TabItem>;

  const batchInputConfig = [
    {
      case: 'redis.test.dba.db',
      key: 'domain',
      label: t('集群域名'),
    },
    {
      case: 'key1\\nkey2',
      key: 'keys',
      label: t('精确 Key'),
    },
    {
      case: 'key1\\nkey2',
      key: 'white_regex',
      label: t('包含 Key'),
    },
    {
      case: 'key1\\nkey2',
      key: 'black_regex',
      label: t('排除 Key'),
    },
  ];

  const handleBatchInput = (data: Record<string, string>[], isClear: boolean) => {
    const dataList = data.map((item) =>
      createRowData({
        black_regex: item.black_regex?.replaceAll('\\n', '\n') || '',
        cluster: {
          master_domain: item.domain || '',
        } as IDataRow['cluster'],
        keys: item.keys?.replaceAll('\\n', '\n') || '',
        white_regex: item.white_regex?.replaceAll('\\n', '\n') || '',
      }),
    );
    if (isClear) {
      tableKey.value = random();
      formData.tableData = [...dataList];
    } else {
      formData.tableData = [...(formData.tableData[0].cluster.id ? formData.tableData : []), ...dataList];
    }
  };

  const handleClusterBatchEdit = (clusterList: RedisModel[]) => {
    const newList: IDataRow[] = [];
    clusterList.forEach((item) => {
      newList.push(
        createRowData({
          cluster: {
            bk_cloud_id: item.bk_cloud_id,
            cluster_type: item.cluster_type,
            cluster_type_name: item.cluster_type_name,
            id: item.id,
            master_domain: item.master_domain,
          },
        }),
      );
    });
    formData.tableData = [...formData.tableData.filter((item) => item.cluster.master_domain), ...newList];
  };

  const handleBatchEdit = (value: string, field: string) => {
    formData.tableData.forEach((item) => {
      Object.assign(item, { [field]: value });
    });
  };

  const splitLines = (value: string) =>
    value
      .split('\n')
      .map((item) => item.trim())
      .filter(Boolean);

  const handleSubmit = async () => {
    await formRef.value!.validate();
    editableTableRef.value!.validate().then(() => {
      createTicketRun({
        details: {
          rules: formData.tableData.map((item) => ({
            black_regex: item.black_regex,
            cluster_id: item.cluster.id,
            domain: item.cluster.master_domain,
            keys: splitLines(item.keys),
            white_regex: item.white_regex,
          })),
        },
        ...formData.payload,
      });
    });
  };

  const handleReset = () => {
    Object.assign(formData, createDefaultFormData());
  };

  defineExpose({
    routerBack() {
      router.push({
        name: 'RedisToolboxIndex',
      });
    },
  });
</script>
