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
  <EditableColumn
    :disabled-method="disabledMethod"
    field="backupTime"
    :label="t('指定时间')"
    :min-width="240"
    required>
    <template #headAppend>
      <BatchEditColumn
        v-model="isShowBatchEdit"
        :title="t('指定时间')"
        title-prefix-type="select"
        :validator="validateBatchForm"
        @change="handleBatchEdit">
        <template #content>
          <BkForm
            ref="batchFormRef"
            form-type="vertical"
            :model="formData">
            <!-- bkui 表单项按 property 取值校验，写 field 不生效，导致未选时间也能确定 -->
            <DbFormItem
              :label="t('指定时间（提交后自动选择与指定时间最近的全备记录文件）')"
              property="backup_time"
              required>
              <BkDatePicker
                v-model="formData.backup_time"
                :clearable="false"
                :disabled-date="disableDate"
                :placeholder="t('请选择指定时间')"
                style="width: 360px"
                type="datetime" />
            </DbFormItem>
          </BkForm>
        </template>
      </BatchEditColumn>
      <span
        v-bk-tooltips="t('批量选择')"
        class="batch-select"
        @click="handleShowBatchEdit">
        <DbIcon type="bulk-edit" />
      </span>
    </template>
    <EditableDatePicker
      v-model="backupTime"
      :disabled-date="disableDate"
      :placeholder="t('请选择指定时间')"
      type="datetime"
      @change="handleDateChange">
    </EditableDatePicker>
  </EditableColumn>
  <EditableColumn
    :disabled-method="disabledMethod"
    field="backupRecord"
    :label="t('备份记录')"
    :min-width="370"
    required
    :rules="backupRecordRules">
    <EditableBlock
      v-if="backupRecord?.backup_id"
      style="width: 100%"
      @click="handleShowSelector">
      <div class="content-block">
        <div class="content-label">{{ t('备份记录 ：') }}</div>
        <div class="content-value">{{ `${backupRecord.mysql_role} ${utcDisplayTime(backupRecord.backup_time)}` }}</div>
        <div class="content-label">{{ t('备份 ID ：') }}</div>
        <div class="content-value">
          {{ backupRecord.backup_id || '--' }}
        </div>
        <div class="content-label">{{ t('备份类型 ：') }}</div>
        <div class="content-value">
          <DbTag
            v-if="backupTypeMap[backupRecord.backup_type]"
            :theme="backupTypeMap[backupRecord.backup_type].theme">
            {{ backupTypeMap[backupRecord.backup_type].label }}
          </DbTag>
          <span v-else>--</span>
        </div>
        <div class="content-label">{{ t('备份范围 ：') }}</div>
        <div class="content-value">
          <span
            :class="{
              [`backup-method-sign-${backupRecord.backup_method}`]: backupMethodMap[backupRecord.backup_method],
            }">
            {{ backupMethodMap[backupRecord.backup_method] || '--' }}
          </span>
        </div>
        <div class="content-label">{{ t('文件大小 ：') }}</div>
        <div class="content-value">{{ bytePretty(backupRecord?.total_filesize ?? 0) }}</div>
        <div
          v-if="backupRecord.bill_id"
          class="content-label">
          {{ t('关联单据 ：') }}
        </div>
        <div
          v-if="backupRecord.bill_id"
          class="content-value">
          <RouterLink
            v-if="backupRecord.bill_id"
            target="_blank"
            :to="{
              name: 'ticketDetail',
              params: {
                ticketId: backupRecord.bill_id,
              },
            }">
            {{ backupRecord.bill_id }}
          </RouterLink>
          <span v-else>--</span>
        </div>
      </div>
      <DbIcon
        class="content-icon"
        type="down-big" />
    </EditableBlock>
    <EditableSelect
      v-else-if="backupTime"
      :placeholder="t('未匹配到备份记录，请选择')"
      trigger="manual"
      @click="handleShowSelector" />
    <EditableBlock
      v-else
      :placeholder="t('自动生成')" />
  </EditableColumn>
  <BackupRecordSelector
    v-model="backupRecord"
    v-model:is-show="isShowSelector"
    v-bind="props"
    :lastest-time="backupTime"
    only-full />
</template>
<script lang="ts" setup>
  import BkForm from 'bkui-vue/lib/form';
  import dayjs from 'dayjs';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import BackupLogRecordModel from '@services/model/mysql/backup-log-record';
  import { queryLatestTimeBackupLog } from '@services/source/fixpointRollback';

  import { useTimeZoneFormat } from '@hooks';

  import BatchEditColumn from '@views/db-manage/common/batch-edit-column/Index.vue';

  import { bytePretty, utcDisplayTime } from '@utils';

  import BackupRecordSelector from '../backup-record-selector/Index.vue';

  interface Props {
    backupSource: 'local' | 'remote';
    cluster: {
      id: number;
      master_domain: string;
    };
  }

  type Emits = (e: 'change') => void;

  interface Exposes {
    flush: () => void;
  }

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const backupTime = defineModel<string>('backupTime', {
    required: true,
  });

  const backupRecord = defineModel<BackupLogRecordModel>('backupRecord', {
    required: true,
  });

  const tableData = defineModel<
    {
      backupRecord: BackupLogRecordModel;
      backupTime: string;
      cluster: Props['cluster'];
    }[]
  >('tableData', {
    required: true,
  });

  const { t } = useI18n();
  const { format: formatDateToUTC } = useTimeZoneFormat();

  const isShowSelector = ref(false);
  const isShowBatchEdit = ref(false);
  // bkui-vue 的 barrel 没导出 BkForm 的类型，按同项目其它表单的写法直接从 form 子路径引入取实例类型
  const batchFormRef = ref<InstanceType<typeof BkForm>>();
  const formData = ref({
    backup_time: '',
  });

  const backupMethodMap = {
    full_by_regular: t('全库备份（例行）'),
    full_by_ticket: t('全库备份（单据）'),
    non_full_by_regular: t('非全库备份（例行）'), // 过滤掉，不展示
    partial_by_ticket: t('库表备份（单据）'),
  } as Record<string, string>;

  const backupTypeMap = {
    logical: {
      label: t('逻辑备份'),
      theme: 'info',
    },
    physical: {
      label: t('物理备份'),
      theme: 'warning',
    },
  } as Record<
    string,
    {
      label: string;
      theme: 'info' | 'warning';
    }
  >;

  const { run: fetchData } = useRequest(queryLatestTimeBackupLog, {
    manual: true,
    onSuccess(data) {
      backupRecord.value = data;
    },
  });

  const disabledMethod = () => (props.cluster.id ? false : t('请先选择集群'));
  // 内置 required 只判对象非空，空 BackupLogRecordModel 也能通过；
  // 必须以 backup_id 为准，避免异步回填未完成或未匹配到备份时把空 backupinfo 提交
  const backupRecordRules = [
    {
      message: t('备份记录不能为空'),
      required: true,
      trigger: 'change',
      validator: (value?: BackupLogRecordModel) => Boolean(value?.backup_id),
    },
  ];
  const disableDate = (date?: Date | number) => dayjs(date).isAfter(dayjs(), 'day');

  const handleShowSelector = () => {
    isShowSelector.value = true;
  };

  const handleShowBatchEdit = () => {
    isShowBatchEdit.value = true;
  };

  const handleDateChange = (date: string) => {
    backupTime.value = date;
    fetchData({
      backup_source: props.backupSource,
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      cluster_id: props.cluster.id,
      is_full_backup: true,
      latest_time: formatDateToUTC(date),
    });
  };

  /**
   * BatchEditColumn 的 validator 只接受布尔返回。
   * bkui 表单的 validate() 成功时 resolve model、失败时 reject，不能直接当返回布尔用；
   * getValidateResult() 才是全表校验成功即 true，所以这里用它。
   */
  const validateBatchForm = async () => {
    const result = await batchFormRef.value?.getValidateResult();
    return result === true;
  };

  const handleBatchEdit = async () => {
    Promise.all(
      tableData.value.map((rowData) =>
        queryLatestTimeBackupLog({
          backup_source: props.backupSource,
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_id: rowData.cluster.id,
          is_full_backup: true,
          latest_time: formatDateToUTC(formData.value.backup_time),
        }),
      ),
    ).then((res) => {
      res.forEach((data, index) => {
        tableData.value[index].backupRecord = data;
        tableData.value[index].backupTime = formData.value.backup_time;
      });
    });
  };

  watch(backupTime, () => {
    emits('change');
  });

  watch(
    () => props.cluster.id,
    () => {
      if (props.cluster.id && backupTime.value) {
        handleDateChange(backupTime.value);
      }
    },
  );

  defineExpose<Exposes>({
    flush() {
      setTimeout(() => {
        // 需要更新的行索引
        const targetRow: {
          backupTime: string;
          rowIndex: number;
        }[] = [];
        const taskList: Promise<BackupLogRecordModel>[] = [];
        tableData.value.forEach((rowData, rowIndex) => {
          if (rowData.cluster.id) {
            targetRow.push({
              backupTime: rowData.backupTime,
              rowIndex,
            });
            taskList.push(
              queryLatestTimeBackupLog({
                backup_source: props.backupSource,
                bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
                cluster_id: rowData.cluster.id,
                is_full_backup: true,
                latest_time: formatDateToUTC(rowData.backupTime),
              }),
            );
          }
        });

        Promise.all(taskList).then((res) => {
          res.forEach((data, index) => {
            const { backupTime, rowIndex } = targetRow[index];
            tableData.value[rowIndex].backupRecord = data;
            tableData.value[rowIndex].backupTime = backupTime;
          });
        });
      }, 1000);
    },
  });
</script>
<style lang="less" scoped>
  .batch-select {
    font-size: 14px;
    color: #3a84ff;
    cursor: pointer;
  }

  .content-block {
    display: grid;
    font-family: MicrosoftYaHei, sans-serif;
    line-height: 24px;
    grid-template-columns: 0fr 1fr;

    .content-label {
      width: 80px;
      text-align: right;
    }

    .content-value {
      width: 200px;
    }

    // 全库备份（例行）
    .backup-method-sign-full_by_regular::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #3a84ff;
      content: '';
    }
    // 全库备份（单据）
    .backup-method-sign-full_by_ticket::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #2caf5e;
      content: '';
    }
    //库表备份（单据）
    .backup-method-sign-partial_by_ticket::before {
      display: inline-block;
      width: 8px;
      height: 8px;
      margin-right: 6px;
      background-color: #f59500;
      content: '';
    }
  }

  .content-icon {
    position: absolute;
    top: 50%;
    right: 0;
  }
</style>
