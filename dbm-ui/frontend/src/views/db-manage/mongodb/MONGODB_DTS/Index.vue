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
  <SmartAction>
    <div class="mongo-dts-page db-toolbox">
      <BkAlert
        class="mb-16"
        theme="info"
        :title="
          t(
            'DTS 同步：在执行机上用 MongoShake 做源→目标全量+增量同步。默认从平台执行机池自动分配，也可指定已有执行机 ID；同步结束后自动释放执行机槽位。命名空间填库或库.表，不支持通配；留空表示同步除 admin、local、config 外的全部用户库表',
          )
        " />
      <DbForm
        ref="form"
        class="toolbox-form mt-16"
        form-type="vertical"
        :model="formData">
        <EditableTable
          :key="tableKey"
          ref="editableTable"
          class="mt-16 mb-16"
          :model="formData.tableData">
          <EditableRow
            v-for="(item, index) in formData.tableData"
            :key="index">
            <ClusterColumn
              v-model="item.source_cluster"
              field="source_cluster.master_domain"
              :label="t('源集群')"
              :min-width="280"
              :selected="selectedSources"
              @batch-edit="handleSourceBatchEdit" />
            <TargetClusterColumn
              v-model="item.target_cluster"
              :min-width="280"
              :selected="selectedTargets"
              :source-cluster="item.source_cluster"
              @batch-edit="handleTargetBatchEdit" />
            <NamespaceColumn
              v-model="item.namespaces"
              @batch-edit="handleNamespaceBatchEdit" />
            <EditableColumn
              field="stop_mode"
              :label="t('停止方式')"
              :min-width="140"
              required>
              <BkSelect
                v-model="item.stop_mode"
                :clearable="false">
                <BkOption
                  :label="t('追平自动停')"
                  value="auto" />
                <BkOption
                  :label="t('追平后人工确认停')"
                  value="manual" />
              </BkSelect>
            </EditableColumn>
            <EditableColumn
              field="exec_host_id"
              :label="t('执行机 ID')"
              :min-width="140"
              :required="false"
              :rules="execHostIdRules">
              <EditableInput
                v-model="item.exec_host_id"
                :placeholder="t('留空自动分配')"
                type="number" />
            </EditableColumn>
          </EditableRow>
        </EditableTable>
        <TicketPayload v-model="formData.payload" />
      </DbForm>
    </div>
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
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import MongodbModel from '@services/model/mongodb/mongodb';
  import type { Mongodb } from '@services/model/ticket/ticket';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { ClusterTypes, TicketTypes } from '@common/const';

  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';
  import ClusterColumn from '@views/db-manage/mongodb/common/toolbox-field/cluster-column/Index.vue';
  import TargetClusterColumn from '@views/db-manage/mongodb/MONGODB_DATA_MIGRATE/components/TargetClusterColumn.vue';
  import NamespaceColumn from '@views/db-manage/mongodb/MONGODB_DTS/components/NamespaceColumn.vue';

  import { random } from '@utils';

  interface IDataRow {
    exec_host_id: number | '';
    namespaces: string[];
    source_cluster: {
      cluster_type: ClusterTypes | string;
      cluster_type_name: string;
      id: number;
      master_domain: string;
    };
    stop_mode: 'auto' | 'manual';
    target_cluster: {
      cluster_type: ClusterTypes | string;
      cluster_type_name: string;
      id: number;
      master_domain: string;
    };
  }

  const createRowData = (values = {} as Partial<IDataRow>) => ({
    exec_host_id: values.exec_host_id ?? '',
    namespaces: values.namespaces || [],
    source_cluster: Object.assign(
      {
        cluster_type: '',
        cluster_type_name: '',
        id: 0,
        master_domain: '',
      },
      values.source_cluster,
    ),
    stop_mode: values.stop_mode || ('auto' as const),
    target_cluster: Object.assign(
      {
        cluster_type: '',
        cluster_type_name: '',
        id: 0,
        master_domain: '',
      },
      values.target_cluster,
    ),
  });

  const createDefaultFormData = () => ({
    payload: createTicketPayload(),
    tableData: [createRowData()],
  });

  const { t } = useI18n();

  const execHostIdRules = [
    {
      message: t('请输入正整数'),
      trigger: 'change',
      validator: (value: number | string) => {
        if (value === '' || value === null || value === undefined) {
          return true;
        }
        const execHostId = Number(value);
        return Number.isInteger(execHostId) && execHostId > 0;
      },
    },
  ];

  useTicketDetail<Mongodb.Dts>(TicketTypes.MONGODB_DTS, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const clusters = details?.clusters || {};
      const infos = details?.infos || [];
      Object.assign(formData, {
        payload: createTicketPayload(ticketDetail),
        tableData: infos.map((item) =>
          createRowData({
            exec_host_id: item.exec_host_id || '',
            namespaces: item.namespaces || [],
            source_cluster: {
              master_domain: clusters[item.source_cluster_id]?.immute_domain || '',
            } as IDataRow['source_cluster'],
            stop_mode: item.stop_mode || 'auto',
            target_cluster: {
              master_domain: clusters[item.target_cluster_id]?.immute_domain || '',
            } as IDataRow['target_cluster'],
          }),
        ),
      });
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    infos: Mongodb.Dts['infos'];
  }>(TicketTypes.MONGODB_DTS);

  const formRef = useTemplateRef('form');
  const editableTableRef = useTemplateRef('editableTable');

  const tableKey = ref(random());
  const formData = reactive(createDefaultFormData());

  const selectedSources = computed(() =>
    formData.tableData.filter((item) => item.source_cluster.id).map((item) => item.source_cluster),
  );
  const selectedTargets = computed(() =>
    formData.tableData.filter((item) => item.target_cluster.id).map((item) => item.target_cluster),
  );
  const selectedSourceMap = computed(() =>
    Object.fromEntries(selectedSources.value.map((cur) => [cur.master_domain, true])),
  );

  const handleSubmit = async () => {
    await formRef.value!.validate();
    editableTableRef.value!.validate().then(() => {
      createTicketRun({
        details: {
          infos: formData.tableData.map((tableRow) => {
            const info: Mongodb.Dts['infos'][number] = {
              namespaces: tableRow.namespaces,
              source_cluster_id: tableRow.source_cluster.id,
              source_connect_mode: 'secondaryPreferred',
              stop_mode: tableRow.stop_mode,
              target_cluster_id: tableRow.target_cluster.id,
            };
            if (String(tableRow.exec_host_id ?? '').trim() !== '') {
              info.exec_host_id = Number(tableRow.exec_host_id);
            }
            return info;
          }),
        },
        ...formData.payload,
      });
    });
  };

  const handleNamespaceBatchEdit = (value: string[]) => {
    formData.tableData.forEach((item, index) => {
      formData.tableData[index] = {
        ...item,
        namespaces: [...value],
      };
    });
  };

  const handleSourceBatchEdit = (clusterList: MongodbModel[]) => {
    const newList: IDataRow[] = [];
    clusterList.forEach((item) => {
      if (!selectedSourceMap.value[item.master_domain]) {
        newList.push(
          createRowData({
            source_cluster: {
              master_domain: item.master_domain,
            } as IDataRow['source_cluster'],
          }),
        );
      }
    });
    formData.tableData = [...(selectedSources.value.length ? formData.tableData : []), ...newList];
  };

  const handleTargetBatchEdit = (clusterList: MongodbModel[]) => {
    if (!clusterList.length) {
      return;
    }
    const firstEmpty = formData.tableData.find((item) => !item.target_cluster.id);
    const cluster = clusterList[0]!;
    if (firstEmpty) {
      firstEmpty.target_cluster = {
        cluster_type: cluster.cluster_type,
        cluster_type_name: cluster.cluster_type_name,
        id: cluster.id,
        master_domain: cluster.master_domain,
      };
      return;
    }
    formData.tableData.push(
      createRowData({
        target_cluster: {
          cluster_type: cluster.cluster_type,
          cluster_type_name: cluster.cluster_type_name,
          id: cluster.id,
          master_domain: cluster.master_domain,
        },
      }),
    );
  };

  const handleReset = () => {
    Object.assign(formData, createDefaultFormData());
  };
</script>

<style lang="less" scoped>
  .mongo-dts-page {
    padding-bottom: 20px;
  }
</style>
