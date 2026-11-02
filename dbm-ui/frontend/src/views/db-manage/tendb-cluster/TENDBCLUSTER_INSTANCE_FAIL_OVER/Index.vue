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
    <BkAlert
      class="mb-20"
      closable
      theme="warning"
      :title="t('主库故障切换：Slave 提升成主库，断开同步，切换后集群成单节点状态，一般用于紧急切换。')" />
    <div class="mb-16">
      <div class="title-spot mt-12 mb-10">{{ t('切换类型') }}<span class="required" /></div>
      <CardCheckbox
        v-model="operaObjectType"
        :desc="t('用于强制执行主机级别切换')"
        icon="host"
        :title="t('主机切换')"
        :true-value="OperaObejctType.MACHINE" />
      <CardCheckbox
        v-model="operaObjectType"
        class="ml-8"
        :desc="t('用于强制执行实例级别切换')"
        icon="rebuild"
        :title="t('实例切换')"
        :true-value="OperaObejctType.INSTANCE" />
      <BkAlert
        class="mt-10"
        theme="warning"
        :title="t('实例切换仅用于主机发生了【部分切换】后的修复场景，请谨慎操作！')" />
    </div>
    <BatchInput
      :config="batchInputConfig"
      @change="handleBatchInput" />
    <BkForm
      class="mt-16 mb-20"
      form-type="vertical"
      :model="formData">
      <EditableTable
        :key="tableKey"
        ref="table"
        class="mb-16"
        :model="formData.tableData">
        <EditableRow
          v-for="(item, index) in formData.tableData"
          :key="index">
          <MasterColumn
            v-model="item.master"
            :selected="selected"
            @batch-edit="handleBatchEdit" />
          <SlaveColumn
            v-model="item.slave"
            :master="item.master" />
          <EditableColumn
            :label="t('所属集群')"
            :min-width="150"
            readonly
            required>
            <EditableBlock
              v-model="item.master.master_domain"
              :placeholder="t('自动生成')" />
          </EditableColumn>
          <OperationColumn
            v-model:table-data="formData.tableData"
            :create-row-method="createTableRow" />
        </EditableRow>
      </EditableTable>
      <BkFormItem class="mb-8">
        <BkCheckbox v-model="formData.is_check_process">
          {{ t('检查业务来源的连接') }}
        </BkCheckbox>
      </BkFormItem>
      <BkFormItem class="mb-8">
        <BkCheckbox v-model="formData.is_verify_checksum">
          {{ t('检查主从数据校验结果') }}
        </BkCheckbox>
      </BkFormItem>
      <TicketPayload v-model="formData.payload" />
    </BkForm>
    <template #action>
      <BkButton
        class="mr-8 w-88"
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
<script lang="ts" setup>
  import { reactive, useTemplateRef } from 'vue';
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import TendbClusterInstanceModel from '@services/model/tendbcluster/tendbcluster-instance';
  import type { TendbCluster } from '@services/model/ticket/ticket';
  import { OperaObejctType } from '@services/types';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { TicketTypes } from '@common/const';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import CardCheckbox from '@views/db-manage/common/db-card-checkbox/CardCheckbox.vue';
  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';

  import { random, switchSiblingRoute } from '@utils';

  import MasterColumn from './components/MasterColumn.vue';
  import SlaveColumn from './components/SlaveColumn.vue';

  interface RowData {
    master: ComponentProps<typeof MasterColumn>['modelValue'];
    slave: ComponentProps<typeof SlaveColumn>['modelValue'];
  }

  const { t } = useI18n();
  const router = useRouter();
  const tableRef = useTemplateRef('table');

  const batchInputConfig = [
    {
      case: '192.168.10.2:2000',
      key: 'instance_address',
      label: t('故障主库实例'),
    },
  ];

  const createTableRow = (data: DeepPartial<RowData> = {}) => ({
    master: Object.assign(
      {
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        bk_cloud_id: 0,
        bk_host_id: 0,
        cluster_id: 0,
        instance_address: '',
        ip: '',
        master_domain: '',
        port: 0,
        role: '',
      },
      data.master,
    ),
    slave: Object.assign(
      {
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        bk_cloud_id: 0,
        bk_host_id: 0,
        instance_address: '',
        ip: '',
        port: 0,
      },
      data.slave,
    ),
  });

  const defaultData = () => ({
    is_check_delay: false,
    is_check_process: false,
    is_verify_checksum: false,
    payload: createTicketPayload(),
    tableData: [createTableRow()],
  });

  const operaObjectType = ref(OperaObejctType.INSTANCE);
  const formData = reactive(defaultData());
  const tableKey = ref(random());

  const selected = computed(() =>
    formData.tableData.filter((item) => item.master.bk_host_id).map((item) => item.master),
  );
  const selectedMap = computed(() => Object.fromEntries(selected.value.map((cur) => [cur.instance_address, true])));

  watch(operaObjectType, () => {
    if (operaObjectType.value === OperaObejctType.MACHINE) {
      // 离开确认被取消时选项还原为当前页面
      switchSiblingRoute(
        () =>
          router.push({
            name: TicketTypes.TENDBCLUSTER_MASTER_FAIL_OVER,
          }),
        () => {
          operaObjectType.value = OperaObejctType.INSTANCE;
        },
      );
    }
  });

  useTicketDetail<TendbCluster.InstanceFailOver>(TicketTypes.TENDBCLUSTER_INSTANCE_FAIL_OVER, {
    async onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      Object.assign(formData, {
        is_check_delay: details.is_check_delay,
        is_check_process: details.is_check_process,
        is_verify_checksum: details.is_verify_checksum,
        payload: createTicketPayload(ticketDetail),
        tableData: details.infos.map((item) =>
          createTableRow({
            master: {
              instance_address: `${item.switch_tuples?.[0]?.master?.ip}:${item.switch_tuples?.[0]?.master?.port}`,
            },
          }),
        ),
      });
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    infos: {
      cluster_id: number;
      switch_tuples: {
        master: {
          bk_biz_id: number;
          bk_cloud_id: number;
          bk_host_id: number;
          ip: string;
          port: number;
        };
        slave: {
          bk_biz_id: number;
          bk_cloud_id: number;
          bk_host_id: number;
          ip: string;
          port: number;
        };
      }[];
    }[];
    is_check_delay: boolean;
    is_check_process: boolean;
    is_verify_checksum: boolean;
  }>(TicketTypes.TENDBCLUSTER_INSTANCE_FAIL_OVER);

  const handleSubmit = () => {
    tableRef.value!.validate().then(() => {
      createTicketRun({
        details: {
          infos: formData.tableData.map((item) => ({
            cluster_id: item.master.cluster_id,
            switch_tuples: [
              {
                master: item.master,
                slave: item.slave,
              },
            ],
          })),
          is_check_delay: formData.is_check_delay,
          is_check_process: formData.is_check_process,
          is_verify_checksum: formData.is_verify_checksum,
        },
        ...formData.payload,
      });
    });
  };

  const handleReset = () => {
    Object.assign(formData, defaultData());
  };

  const handleBatchEdit = (list: TendbClusterInstanceModel[]) => {
    const dataList = list.reduce<RowData[]>((acc, item) => {
      if (!selectedMap.value[item.instance_address]) {
        acc.push(
          createTableRow({
            master: {
              instance_address: item.instance_address,
            },
          }),
        );
      }
      return acc;
    }, []);
    formData.tableData = [...(formData.tableData[0].master.bk_host_id ? formData.tableData : []), ...dataList];
  };

  const handleBatchInput = (data: Record<string, any>[], isClear: boolean) => {
    const dataList = data.reduce<RowData[]>((acc, item) => {
      acc.push(
        createTableRow({
          master: {
            instance_address: item.instance_address,
          },
        }),
      );
      return acc;
    }, []);
    if (isClear) {
      tableKey.value = random();
      formData.tableData = [...dataList];
    } else {
      formData.tableData = [...(formData.tableData[0].master.bk_host_id ? formData.tableData : []), ...dataList];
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
