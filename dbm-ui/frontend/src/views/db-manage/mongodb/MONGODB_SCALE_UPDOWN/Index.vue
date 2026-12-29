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
    <div class="master-failover-page">
      <BkAlert
        class="mb-16"
        closable
        theme="info"
        :title="t('集群容量变更：提供MongoDB集群容量变更功能实现集群的扩容或缩容（集群分片数不变）')" />
      <BatchInput
        :config="batchInputConfig"
        @change="handleBatchInput" />
      <DbForm
        ref="form"
        class="toolbox-form"
        form-type="vertical"
        :model="formData"
        style="margin-top: 16px">
        <EditableTable
          :key="tableKey"
          ref="editableTable"
          class="mt-16 mb-16"
          :model="formData.tableData">
          <EditableRow
            v-for="(item, index) in formData.tableData"
            :key="index">
            <ClusterColumn
              v-model="item.cluster"
              :selected="selected"
              @batch-edit="handleClusterBatchEdit" />
            <CurrentCapacityColumn v-model="item.cluster" />
            <TargetCapacityColumn
              v-model="item.target_capacity"
              :cluster="item.cluster" />
            <ResourceTagColumn
              v-model="item.labels"
              @batch-edit="handleBatchEdit" />
            <AvailableResourceColumn
              :params="{
                city: item.cluster.region,
                bk_cloud_zone_list: item.cluster.cluster_cloud_zones || undefined,
                for_bizs: [currentBizId, 0],
                resource_types: [DBTypes.MONGODB, 'PUBLIC'],
                spec_id: item.target_capacity.resource_spec.mongodb.spec_id,
                labels: item.labels.map((item) => item.id).join(','),
              }" />
            <OperationColumn
              :create-row-method="createRowData"
              :table-data="formData.tableData" />
          </EditableRow>
        </EditableTable>
        <BkCheckbox
          v-model="formData.replace_primary_confirm"
          v-bk-tooltips="t('取消勾选后只跳过 Primary 切换前的人工确认，主备切换仍会执行')"
          class="mb-16">
          {{ t('替换primary前人工确认') }}
        </BkCheckbox>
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

<script setup lang="tsx">
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import MongodbModel from '@services/model/mongodb/mongodb';
  import type { Mongodb } from '@services/model/ticket/ticket';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { ClusterTypes, DBTypes, TicketTypes } from '@common/const';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import AvailableResourceColumn from '@views/db-manage/common/toolbox-field/column/available-resource-column/Index.vue';
  import ResourceTagColumn from '@views/db-manage/common/toolbox-field/column/resource-tag-column/Index.vue';
  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';
  import ClusterColumn from '@views/db-manage/mongodb/common/toolbox-field/cluster-column/Index.vue';

  import { random } from '@utils';

  import CurrentCapacityColumn from './components/CurrentCapacityColumn.vue';
  import TargetCapacityColumn from './components/target-capacity-column/Index.vue';

  export interface IDataRow {
    cluster: {
      bk_biz_id: number;
      bk_cloud_id: number;
      cluster_cloud_zones: string[];
      cluster_name: string;
      cluster_type: ClusterTypes;
      disaster_tolerance_level: string;
      id: number;
      major_version: string;
      master_domain: string;
      mongodb: MongodbModel['mongodb'];
      mongodb_machine_num: number;
      mongodb_machine_pair: number;
      region: string;
      shard_node_count: number;
      shard_num: number;
      shard_spec: string;
    };
    labels: ComponentProps<typeof ResourceTagColumn>['modelValue'];
    target_capacity: {
      resource_spec: {
        mongodb: {
          count: number;
          spec_id: number;
        };
      };
      shard_machine_group: number;
      shard_node_count: number;
      shards_num: number;
    };
  }

  const createRowData = (values: DeepPartial<IDataRow> = {}) => ({
    cluster: Object.assign(
      {
        bk_biz_id: 0,
        bk_cloud_id: 0,
        cluster_cloud_zones: [] as string[],
        cluster_name: '',
        cluster_type: '',
        disaster_tolerance_level: '',
        id: 0,
        major_version: '',
        master_domain: '',
        mongodb: [] as MongodbModel['mongodb'],
        mongodb_machine_num: 0,
        mongodb_machine_pair: 0,
        region: '',
        shard_node_count: 0,
        shard_num: 0,
        shard_spec: '',
      },
      values?.cluster,
    ),
    labels: (values.labels || []) as IDataRow['labels'],
    target_capacity: Object.assign(
      {
        resource_spec: {
          mongodb: {
            count: 0,
            spec_id: 0,
          },
        },
        shard_machine_group: 0,
        shard_node_count: 0,
        shards_num: 0,
      },
      values.target_capacity,
    ),
  });

  const createDefaultFormData = () => ({
    payload: createTicketPayload(),
    replace_primary_confirm: true,
    tableData: [createRowData()],
  });

  const { t } = useI18n();
  const route = useRoute();

  const batchInputConfig = [
    {
      case: 'mongodb.test.dba.db',
      key: 'domain',
      label: t('目标分片集群'),
    },
    {
      case: '标签1,标签2',
      key: 'labels',
      label: t('资源标签'),
    },
  ];

  useTicketDetail<Mongodb.ResourcePool.ScaleUpdown>(TicketTypes.MONGODB_SCALE_UPDOWN, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const { clusters, infos } = details;
      Object.assign(formData, {
        payload: createTicketPayload(ticketDetail),
        replace_primary_confirm: details.skip_primary_confirm !== true,
        // 目标容量方案依赖集群当前拓扑，原单执行后已变，故意不回填，由用户按现状重选
        tableData: infos.map((item) => {
          const clusterItem = clusters[item.cluster_id];
          return createRowData({
            cluster: {
              master_domain: clusterItem?.immute_domain,
            } as IDataRow['cluster'],
            labels: (item.resource_spec.mongodb.labels || []).map((item) => ({ id: Number(item) })),
          });
        }),
      });
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    infos: Mongodb.ResourcePool.ScaleUpdown['infos'];
    ip_source: string;
    skip_primary_confirm: boolean;
  }>(TicketTypes.MONGODB_SCALE_UPDOWN);

  const formRef = useTemplateRef('form');
  const editableTableRef = useTemplateRef('editableTable');

  const currentBizId = window.PROJECT_CONFIG.BIZ_ID;

  const tableKey = ref(random());

  const formData = reactive(createDefaultFormData());

  // 集群列表及详情跳转
  const { masterDomain } = route.query;
  if (masterDomain) {
    Object.assign(formData, {
      tableData: [
        createRowData({
          cluster: {
            master_domain: masterDomain,
          } as IDataRow['cluster'],
        }),
      ],
    });
  }

  const selected = computed(() => formData.tableData.filter((item) => item.cluster.id).map((item) => item.cluster));

  const handleClusterBatchEdit = (clusterList: MongodbModel[]) => {
    const newList: IDataRow[] = [];
    clusterList.forEach((item) => {
      newList.push(
        createRowData({
          cluster: {
            // bk_biz_id: item.bk_biz_id,
            // bk_cloud_id: item.bk_cloud_id,
            // cluster_name: item.cluster_name,
            // cluster_type: item.cluster_type,
            // disaster_tolerance_level: item.disaster_tolerance_level,
            // id: item.id,
            // major_version: item.major_version,
            master_domain: item.master_domain,
            // mongodb: item.mongodb,
            // mongodb_machine_num: item.mongodb_machine_num,
            // mongodb_machine_pair: item.mongodb_machine_pair,
            // region: item.region,
            // shard_node_count: item.shard_node_count,
            // shard_num: item.shard_num,
            // shard_spec: item.shard_spec,
          },
        }),
      );
    });
    // 追加模式：选择器只回传本次勾选，不按已有对象过滤（重复由主键列校验提示），丢弃主键为空的行
    formData.tableData = [...formData.tableData.filter((item) => item.cluster.master_domain), ...newList];
  };

  const handleBatchEdit = (value: string | string[], field: string) => {
    formData.tableData.forEach((item) => {
      Object.assign(item, {
        [field]: value,
      });
    });
  };

  const handleBatchInput = (data: Record<string, any>[], isClear: boolean) => {
    const dataList = data.map((item) =>
      createRowData({
        cluster: {
          master_domain: item.domain,
        } as IDataRow['cluster'],
        labels: (item.labels as string)?.split(',').map((item) => ({ value: item })),
      }),
    );
    if (isClear) {
      tableKey.value = random();
      formData.tableData = [...dataList];
    } else {
      formData.tableData = [...(selected.value.length ? formData.tableData : []), ...dataList];
    }
  };

  const handleSubmit = async () => {
    await formRef.value!.validate();
    editableTableRef.value!.validate().then(() => {
      createTicketRun({
        details: {
          infos: formData.tableData.map((tableRow) => {
            const mongodb = {
              ...tableRow.target_capacity.resource_spec.mongodb,
              label_names: tableRow.labels.map((item) => item.value),
              labels: tableRow.labels.map((item) => String(item.id)),
            };

            return {
              ...tableRow.target_capacity,
              cluster_id: tableRow.cluster.id,
              cluster_type: tableRow.cluster.cluster_type,
              db_version: tableRow.cluster.major_version,
              disaster_tolerance_level: tableRow.cluster.disaster_tolerance_level,
              old_nodes: {
                mongodb: tableRow.cluster.mongodb.map((item) => ({
                  bk_cloud_id: item.bk_cloud_id,
                  bk_host_id: item.bk_host_id,
                  ip: item.ip,
                })),
              },
              resource_spec: {
                mongodb,
              },
            };
          }),
          ip_source: 'resource_pool',
          skip_primary_confirm: formData.replace_primary_confirm === false,
        },
        ...formData.payload,
      });
    });
  };

  const handleReset = () => {
    Object.assign(formData, createDefaultFormData());
  };
</script>

<style lang="less" scoped>
  .master-failover-page {
    padding-bottom: 20px;
  }
</style>
