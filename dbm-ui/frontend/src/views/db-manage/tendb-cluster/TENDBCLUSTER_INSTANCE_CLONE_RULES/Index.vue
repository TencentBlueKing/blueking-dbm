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
  <SmartAction class="db-toolbox">
    <BkAlert
      class="mb-20"
      closable
      :title="t('DB 实例权限克隆：DB 实例 IP 替换时，克隆原实例的所有权限到新实例中')" />
    <BatchInput
      :config="batchInputConfig"
      @change="handleBatchInput" />
    <BkForm
      class="mt-16 mb-16 toolbox-form"
      form-type="vertical"
      :model="formData">
      <EditableTable
        :key="tableKey"
        ref="table"
        class="mb-20"
        :model="formData.tableData">
        <EditableRow
          v-for="(item, index) in formData.tableData"
          :key="index">
          <SourceColumn
            v-model:bk-cloud-id="item.bk_cloud_id"
            v-model:cluster-domain="item.cluster_domain"
            v-model:source="item.source"
            @batch-edit="handleBatchEdit" />
          <TargetColumn
            v-model="item.target"
            :source="item.source"
            :table-data="formData.tableData" />
          <OperationColumn
            v-model:table-data="formData.tableData"
            :create-row-method="createTableRow" />
        </EditableRow>
      </EditableTable>
      <TicketPayload v-model="formData.payload" />
    </BkForm>
    <template #action>
      <BkButton
        class="mr-8 w-88"
        :loading="isSubmitting || isPrechecking"
        theme="primary"
        @click="handleSubmit">
        {{ t('提交') }}
      </BkButton>
      <DbResetButton
        class="ml-8"
        :confirm-handler="handleReset"
        :disabled="isSubmitting || isPrechecking" />
    </template>
  </SmartAction>
</template>
<script lang="ts" setup>
  import { reactive, useTemplateRef } from 'vue';
  import { useI18n } from 'vue-i18n';

  import TendbClusterInstanceModel from '@services/model/tendbcluster/tendbcluster-instance';
  import type { TendbCluster } from '@services/model/ticket/ticket';
  import { precheckPermissionClone } from '@services/source/mysqlPermissionAuthorize';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { TicketTypes } from '@common/const';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import OperationColumn from '@views/db-manage/common/toolbox-field/column/operation-column/Index.vue';
  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';

  import { messageError, random } from '@utils';

  import SourceColumn from './components/SourceColumn.vue';
  import TargetColumn from './components/TargetColumn.vue';

  interface RowData {
    bk_cloud_id: number;
    cluster_domain: string;
    source: string;
    target: string;
  }

  const { t } = useI18n();
  const router = useRouter();

  const tableRef = useTemplateRef('table');
  const tableKey = ref(random());
  // 前置检查请求进行中，用于给提交按钮补上 loading/disabled
  const isPrechecking = ref(false);

  const batchInputConfig = [
    {
      case: '192.168.10.1:20000',
      key: 'source',
      label: t('源实例'),
    },
    {
      case: '192.168.10.2:20001,192.168.10.2:20002',
      key: 'target',
      label: t('新实例'),
    },
  ];

  const createTableRow = (data = {} as Partial<RowData>) => ({
    bk_cloud_id: data.bk_cloud_id || 0,
    cluster_domain: data.cluster_domain || '',
    source: data.source || '',
    target: data.target || '',
  });

  const defaultData = () => ({
    payload: createTicketPayload(),
    tableData: [createTableRow()],
  });

  const formData = reactive(defaultData());

  useTicketDetail<TendbCluster.InstanceCloneRules>(TicketTypes.TENDBCLUSTER_INSTANCE_CLONE_RULES, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      Object.assign(formData, {
        payload: createTicketPayload(ticketDetail),
        tableData: details.clone_data.map((item) =>
          // 带上 bk_cloud_id / cluster_domain：后端按 cluster_domain 反查集群鉴权，源实例重查前也能保持完整
          createTableRow({
            bk_cloud_id: item.bk_cloud_id,
            cluster_domain: item.cluster_domain,
            source: item.source,
            target: item.target,
          }),
        ),
      });
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    clone_data_list: Array<{
      message: string;
      source: string;
      target: Array<string> | string;
    }>;
    clone_type: string;
    clone_uid: string;
    message: string;
    pre_check: boolean;
  }>(TicketTypes.TENDBCLUSTER_INSTANCE_CLONE_RULES);

  const handleSubmit = () => {
    tableRef.value!.validate().then(async () => {
      // 前置检查是提单之前额外的一次异步请求，useCreateTicket 的 loading 覆盖不到这段，
      // 不单独置位的话按钮在等待期间既可点也不过 loading，连点会并发多次 pre_check_clone 并提多张单据
      isPrechecking.value = true;
      try {
        const precheckResult = await precheckPermissionClone({
          bizId: window.PROJECT_CONFIG.BIZ_ID,
          clone_cluster_type: 'tendbcluster',
          clone_list: formData.tableData,
          clone_type: 'instance',
        });
        if (!precheckResult.pre_check) {
          // 前置检查不通过时后端把逐行错误写在 clone_data_list[].message，需要展示出来，否则点提交毫无反馈
          const rowMessages = precheckResult.clone_data_list
            .map((item, index) => (item.message ? `${t('第 n 行', { n: index + 1 })}：${item.message}` : ''))
            .filter(Boolean);
          messageError(rowMessages.length > 0 ? rowMessages.join('；') : precheckResult.message, 5000);
          return;
        }
        createTicketRun({
          details: {
            ...precheckResult,
            clone_type: 'instance',
          },
          ...formData.payload,
        });
      } finally {
        isPrechecking.value = false;
      }
    });
  };

  const handleReset = () => {
    Object.assign(formData, defaultData());
  };

  const handleBatchEdit = (list: TendbClusterInstanceModel[]) => {
    const dataList = list.reduce<RowData[]>((acc, instance) => {
      acc.push(
        createTableRow({
          bk_cloud_id: instance.bk_cloud_id,
          source: instance.instance_address,
        }),
      );
      return acc;
    }, []);
    // 追加模式：选择器只回传本次勾选，不按已有对象过滤（重复由主键列校验提示），丢弃主键为空的行
    formData.tableData = [...formData.tableData.filter((item) => item.source), ...dataList];
  };

  const handleBatchInput = (data: Record<string, any>[], isClear: boolean) => {
    const dataList = data.map((item) =>
      createTableRow({
        source: item.source,
        target: item.target,
      }),
    );
    if (isClear) {
      tableKey.value = random();
      formData.tableData = [...dataList];
    } else {
      formData.tableData = [...(formData.tableData[0].source ? formData.tableData : []), ...dataList];
    }
  };

  defineExpose({
    routerBack() {
      router.push({
        name: 'TendbclusterToolboxIndex',
      });
    },
  });
</script>
