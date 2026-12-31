<template>
  <SmartAction>
    <BatchInput
      :config="batchInputConfig"
      @change="handleBatchInput" />
    <EditableTable
      :key="tableKey"
      ref="editableTableRef"
      class="mt-16 mb-20"
      :model="formData.tableData">
      <EditableRow
        v-for="(item, index) in formData.tableData"
        :key="index">
        <ClusterColumn
          v-model="item.cluster"
          allow-repeat
          :cluster-types="[ClusterTypes.TENDBHA]"
          :selected="selected"
          @batch-edit="handleClusterBatchEdit" />
        <DatetimeColumn
          v-model="item.start_time"
          :disabled-date="disableDate"
          field="start_time"
          :label="t('回档时间')"
          @batch-edit="handleBatchEdit"
          @change="() => handleDateChange(item)" />
        <DbNameColumn
          v-model="item.databases"
          :cluster-id="item.cluster?.id"
          field="databases"
          :label="t('目标库')"
          required
          @batch-edit="handleBatchEdit" />
        <DbNameColumn
          v-model="item.databases_ignore"
          :allow-asterisk="false"
          :cluster-id="item.cluster?.id"
          field="databases_ignore"
          :label="t('忽略库')"
          @batch-edit="handleBatchEdit" />
        <TableNameColumn
          v-model="item.tables"
          :cluster-id="item.cluster?.id"
          field="tables"
          :label="t('目标表')"
          required
          @batch-edit="handleBatchEdit" />
        <TableNameColumn
          v-model="item.tables_ignore"
          :allow-asterisk="false"
          :cluster-id="item.cluster?.id"
          field="tables_ignore"
          :label="t('忽略表')"
          @batch-edit="handleBatchEdit" />
        <OperationColumn
          v-model:table-data="formData.tableData"
          :create-row-method="createTableRow" />
      </EditableRow>
    </EditableTable>
    <DbFormItem
      class="mb-8"
      :label="t('日志追溯截止')"
      required>
      <BkRadioGroup
        v-model="formData.end_time_mode.mode"
        @change="markChanged">
        <BkRadio label="ticket_execute_time">
          {{ t('单据执行时间') }}
        </BkRadio>
        <BkRadio label="specified_time">
          {{ t('指定时间') }}
          <BkDatePicker
            v-if="formData.end_time_mode.mode === 'specified_time'"
            v-model="formData.end_time_mode.time"
            class="ml-16"
            :disabled-date="disableDate"
            :placeholder="t('请选择指定时间')"
            style="width: 240px"
            type="datetime"
            @change="markChanged" />
        </BkRadio>
      </BkRadioGroup>
    </DbFormItem>
    <DbFormItem>
      <BkCheckbox
        v-model="formData.filter_delete_rows_only"
        :false-label="false"
        true-label
        @change="markChanged">
        {{ t('仅回滚 delete') }}
      </BkCheckbox>
    </DbFormItem>
    <TicketPayload
      v-model="formData.payload"
      @change="markChanged" />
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
<script setup lang="ts">
  import dayjs from 'dayjs';
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import TendbhaModel from '@services/model/mysql/tendbha';
  import { type Mysql } from '@services/model/ticket/ticket';

  import { useCreateTicket, useMarkChanged, useTicketDetail, useTimeZoneFormat } from '@hooks';

  import { ClusterTypes, TicketTypes } from '@common/const';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';
  import ClusterColumn from '@views/db-manage/mysql/common/toolbox-field/cluster-column/Index.vue';
  import DbNameColumn from '@views/db-manage/mysql/common/toolbox-field/db-name-column/Index.vue';
  import TableNameColumn from '@views/db-manage/mysql/common/toolbox-field/table-name-column/Index.vue';
  import DatetimeColumn from '@views/db-manage/mysql/MYSQL_FLASHBACK/components/DatetimeColumn.vue';

  import { random } from '@utils';

  interface RowData {
    cluster: TendbhaModel;
    databases: string[];
    databases_ignore: string[];
    start_time: string;
    tables: string[];
    tables_ignore: string[];
  }

  const { t } = useI18n();
  // 标记所在内容（弹层内或页面上）已编辑
  const markChanged = useMarkChanged();
  const { format: formatDateToUTC } = useTimeZoneFormat();
  const router = useRouter();

  const batchInputConfig = [
    {
      case: 'tendbha.test.dba.db',
      key: 'master_domain',
      label: t('目标集群'),
    },
    {
      case: '2025-08-24T23:59:59',
      key: 'start_time',
      label: t('回档时间'),
    },
    {
      case: 'db1',
      key: 'databases',
      label: t('目标库'),
    },
    {
      case: 'db2',
      key: 'databases_ignore',
      label: t('忽略库'),
    },
    {
      case: 'table1',
      key: 'tables',
      label: t('目标表'),
    },
    {
      case: 'table2',
      key: 'tables_ignore',
      label: t('忽略表'),
    },
  ];

  const createTableRow = (data: DeepPartial<RowData> = {}) => ({
    cluster: Object.assign(
      {
        id: 0,
        master_domain: '',
      } as TendbhaModel,
      data.cluster,
    ),
    databases: (data.databases || []) as string[],
    databases_ignore: (data.databases_ignore || []) as string[],
    start_time: data.start_time || '',
    tables: (data.tables || []) as string[],
    tables_ignore: (data.tables_ignore || []) as string[],
  });

  const editableTableRef = useTemplateRef('editableTableRef');

  const defaultData = () => ({
    end_time_mode: {
      mode: 'ticket_execute_time',
      time: '',
    },
    filter_delete_rows_only: false,
    flashback_type: 'TABLE_FLASHBACK',
    payload: createTicketPayload(),
    tableData: [createTableRow()],
  });
  const formData = reactive(defaultData());
  const tableKey = ref(random());

  const selected = computed(() => formData.tableData.filter((item) => item.cluster.id).map((item) => item.cluster));

  useTicketDetail<Mysql.FlashBack>(TicketTypes.MYSQL_FLASHBACK, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      formData.flashback_type = details.flashback_type;
      formData.payload.remark = ticketDetail.remark;
      formData.filter_delete_rows_only = details.infos[0].filter_delete_rows_only;
      formData.end_time_mode = details.infos[0].end_time
        ? {
            mode: 'specified_time',
            time: dayjs(details.infos[0].end_time).format('YYYY-MM-DD HH:mm:ss'),
          }
        : {
            mode: 'ticket_execute_time',
            time: '',
          };
      formData.tableData = details.infos.map((item) =>
        createTableRow({
          ...item,
          cluster: {
            master_domain: details.clusters[item.cluster_id].immute_domain || '',
          },
        }),
      );
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    flashback_type: 'TABLE_FLASHBACK';
    force: boolean;
    infos: {
      cluster_id: number;
      databases: string[];
      databases_ignore: string[];
      end_time: string;
      start_time: string;
      tables: string[];
      tables_ignore: string[];
    }[];
  }>(TicketTypes.MYSQL_FLASHBACK);

  const disableDate = (date?: number | Date) => dayjs(date).isAfter(dayjs(), 'day');

  const handleDateChange = (row: RowData) => {
    if (row.start_time) {
      Object.assign(row, {
        end_time: 'now',
      });
    }
  };

  const handleClusterBatchEdit = (list: TendbhaModel[]) => {
    const dataList = list.reduce<RowData[]>((acc, item) => {
      acc.push(
        createTableRow({
          cluster: {
            master_domain: item.master_domain,
          },
        }),
      );
      return acc;
    }, []);
    // 追加模式：选择器只回传本次勾选，不按已有集群过滤（重复由主键列校验提示），丢弃主键为空的行
    formData.tableData = [...formData.tableData.filter((item) => item.cluster.master_domain), ...dataList];
  };

  const handleBatchEdit = (value: string | string[], field: string) => {
    formData.tableData.forEach((item) => {
      // 必须逐行深拷贝：直接赋同一个数组引用时任一行的原地修改都会波及其它行
      Object.assign(item, {
        [field]: _.cloneDeep(value),
      });
    });
  };

  const handleBatchInput = (data: Record<string, any>[], isClear: boolean) => {
    const dataList = data.map((item) =>
      createTableRow({
        cluster: {
          master_domain: item.master_domain,
        } as TendbhaModel,
        databases: item.databases ? item.databases.split(',') : [],
        databases_ignore: item.databases_ignore ? item.databases_ignore.split(',') : [],
        start_time: item.start_time || '',
        tables: item.tables ? item.tables.split(',') : [],
        tables_ignore: item.tables_ignore ? item.tables_ignore.split(',') : [],
      }),
    );
    if (isClear) {
      tableKey.value = random();
      formData.tableData = [...dataList];
    } else {
      formData.tableData = [...(formData.tableData[0].cluster.id ? formData.tableData : []), ...dataList];
    }
  };

  const handleSubmit = () => {
    editableTableRef.value!.validate().then(() =>
      createTicketRun({
        details: {
          flashback_type: 'TABLE_FLASHBACK',
          force: true,
          infos: formData.tableData.map((item) => ({
            cluster_id: item.cluster?.id as number,
            databases: item.databases,
            // 透传用户填写的忽略库表，硬编码 [] 会让页面上的「忽略库 / 忽略表」两列被静默丢弃
            databases_ignore: item.databases_ignore,
            end_time:
              formData.end_time_mode.mode === 'ticket_execute_time' ? '' : formatDateToUTC(formData.end_time_mode.time),
            filter_delete_rows_only: formData.filter_delete_rows_only,
            start_time: formatDateToUTC(item.start_time),
            tables: item.tables,
            tables_ignore: item.tables_ignore,
          })),
        },
        ...formData.payload,
      }),
    );
  };

  const handleReset = () => {
    Object.assign(formData, defaultData());
    // 重置后必须重挂表格，否则 EditableTable 按 field 缓存的错误标红会留在空行上
    tableKey.value = random();
    nextTick(() => {
      window.changeConfirm = false;
    });
  };

  defineExpose({
    routerBack() {
      router.push({
        name: 'MysqlToolboxIndex',
      });
    },
  });
</script>
