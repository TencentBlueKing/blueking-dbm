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
  <SmartAction :offset-target="getSmartActionOffsetTarget">
    <DbForm
      ref="form"
      class="redis-datacopy-check-repair toolbox-form"
      form-type="vertical"
      :model="formData">
      <DbFormItem :label="t('基础信息')">
        <EditableTable
          ref="editableTable"
          class="mt-16 mb-16"
          :model="formData.tableData">
          <EditableRow
            v-for="(item, index) in formData.tableData"
            :key="index">
            <EditableColumn
              :label="t('关联单据')"
              readonly
              :width="200">
              <EditableBlock style="color: #3a84ff">
                <RouterLink
                  target="_blank"
                  :to="{
                    name: 'bizTicketManage',
                    params: {
                      ticketId: item.bill_id,
                    },
                  }">
                  {{ item.bill_id }}
                </RouterLink>
              </EditableBlock>
            </EditableColumn>
            <EditableColumn
              :label="t('源集群')"
              readonly
              :width="300">
              <EditableBlock>{{ item.src_cluster }}</EditableBlock>
            </EditableColumn>
            <EditableColumn
              :label="t('目标集群')"
              readonly
              :width="300">
              <EditableBlock>{{ item.dst_cluster }}</EditableBlock>
            </EditableColumn>
            <RegexKeysColumn
              v-model="item.key_white_regex"
              field="key_white_regex"
              :label="t('包含 Key')"
              required
              @batch-edit="handleColumnBatchEdit">
            </RegexKeysColumn>
            <RegexKeysColumn
              v-if="isBlackKeyEditable"
              v-model="item.key_black_regex"
              field="key_black_regex"
              :label="t('排除 Key')"
              @batch-edit="handleColumnBatchEdit">
            </RegexKeysColumn>
          </EditableRow>
        </EditableTable>
      </DbFormItem>
      <DbFormItem
        :label="t('执行模式')"
        property="execute_mode"
        required>
        <ModeRadio
          v-model="formData.execute_mode"
          :list="ExecuteModeList" />
      </DbFormItem>
      <DbFormItem
        v-if="formData.execute_mode === ExecuteModes.SCHEDULED_EXECUTION"
        :label="t('指定执行时间')"
        property="specified_execution_time"
        required
        :rules="specifiedExecutionTimeRules">
        <BkDatePicker
          v-model="formData.specified_execution_time"
          class="date-picker"
          :disabled-date="disabledExecutionDate"
          type="datetime" />
      </DbFormItem>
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
</template>

<script setup lang="tsx">
  import dayjs from 'dayjs';
  import { useI18n } from 'vue-i18n';

  import { CopyModes } from '@services/model/redis/redis-dst-history-job';
  import { type Redis } from '@services/model/ticket/ticket';
  import { getRedisDTSHistoryJobs } from '@services/source/redisDts';
  import { getTicketDetails } from '@services/source/ticket';
  import { ExecuteModes } from '@services/types';

  import { useCreateTicket, useTicketDetail } from '@hooks';

  import { TicketTypes } from '@common/const';

  import TicketPayload, {
    createTicketPayload,
  } from '@views/db-manage/common/toolbox-field/form-item/ticket-payload/Index.vue';
  import RegexKeysColumn from '@views/db-manage/redis/common/toolbox-field/regex-keys-column/Index.vue';
  import { formatDatetime } from '@views/db-manage/redis/common/utils';

  import { messageError } from '@utils';

  import ModeRadio from './components/ModeRadio.vue';

  interface IDataRow {
    bill_id: number; // 关联的(数据复制)单据ID
    dst_cluster: string; // 目的集群,来自于数据复制记录
    key_black_regex: string[]; // 排除key
    key_white_regex: string[]; // 包含key
    src_cluster: string; // 源集群,来自于数据复制记录
  }

  // 仅业务内、跨业务、业务内至第三方三种复制方向允许填写排除 Key
  const BLACK_KEY_COPY_MODES: CopyModes[] = [
    CopyModes.INTRA_BISNESS,
    CopyModes.CROSS_BISNESS,
    CopyModes.INTRA_TO_THIRD,
  ];

  const createDefaultFormData = () => ({
    execute_mode: ExecuteModes.AUTO_EXECUTION,
    payload: createTicketPayload(),
    specified_execution_time: undefined as Date | undefined,
    tableData: [] as IDataRow[],
  });

  // 日期面板按当天 00:00 传入，保留今天可选；时间面板传具体时刻，早于当前时间则禁用
  const disabledExecutionDate = (date: Date | number) => {
    const target = dayjs(date);
    const now = dayjs();
    if (target.isSame(now, 'day') && target.format('HH:mm:ss') === '00:00:00') {
      return false;
    }
    return target.isBefore(now);
  };

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();

  const specifiedExecutionTimeRules = [
    {
      message: t('指定执行时间不能早于当前时间'),
      trigger: 'change',
      validator: (value?: Date) => !value || dayjs(value).isAfter(dayjs()),
    },
  ];

  // 关联复制记录的复制方向；拿不到时按允许填写处理，由后端校验兜底
  const copyType = ref<CopyModes>();
  const isBlackKeyEditable = computed(() => !copyType.value || BLACK_KEY_COPY_MODES.includes(copyType.value));

  // 新单据详情直接返回 dts_copy_type；历史单据缺失时通过关联复制单号查询复制单据详情
  const setCopyTypeFromTicket = (info: Redis.DatacopyCheckRepair['infos'][0]) => {
    if (info.dts_copy_type) {
      copyType.value = info.dts_copy_type as CopyModes;
      return;
    }
    getTicketDetails({ id: info.bill_id }, { cache: 1000, permission: 'catch' })
      .then((relatedTicket) => {
        const detail = relatedTicket.details as Redis.ClusterDataCopy;
        if (detail?.dts_copy_type) {
          copyType.value = detail.dts_copy_type as CopyModes;
        }
      })
      .catch(() => {
        // 获取失败保持未知，按可填写处理并由后端校验兜底
      });
  };

  // 单据克隆
  useTicketDetail<Redis.DatacopyCheckRepair>(TicketTypes.REDIS_DATACOPY_CHECK_REPAIR, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const { infos } = details;
      const info = infos[0];
      if (!info) {
        return;
      }
      Object.assign(formData, {
        execute_mode: details.execute_mode,
        payload: createTicketPayload(ticketDetail),
        specified_execution_time: details.specified_execution_time
          ? dayjs(details.specified_execution_time).toDate()
          : undefined,
        tableData: [
          {
            bill_id: info.bill_id,
            dst_cluster: info.dst_cluster,
            key_black_regex: info.key_black_regex === '' ? [] : info.key_black_regex.split('\n'),
            key_white_regex: info.key_white_regex === '' ? [] : info.key_white_regex.split('\n'),
            src_cluster: info.src_cluster,
          },
        ],
      });
      setCopyTypeFromTicket(info);
      saveInitialFormData();
    },
  });

  const { loading: isSubmitting, run: createTicketRun } = useCreateTicket<{
    execute_mode: string;
    infos: [
      {
        bill_id: number; // 关联的(数据复制)单据ID
        dst_cluster: string; // 目的集群,来自于数据复制记录
        key_black_regex: string; // 排除key
        key_white_regex: string; // 包含key
        src_cluster: string; // 源集群,来自于数据复制记录
      },
    ];
    specified_execution_time?: string; // 定时执行,指定执行时间
  }>(TicketTypes.REDIS_DATACOPY_CHECK_REPAIR, {
    onSuccess() {
      // 提单成功后恢复到页面初始状态（原始 Key、默认执行模式与时间、未填写备注）
      resetToInitialFormData();
      nextTick(() => {
        editableTableRef.value?.clearValidate();
      });
    },
  });

  const editableTableRef = useTemplateRef('editableTable');

  const ExecuteModeList = [
    {
      icon: 'auto',
      label: ExecuteModes.AUTO_EXECUTION,
      subTitle: t('单据审批通过之后即可执行'),
      title: t('自动执行'),
    },
    {
      icon: 'clock',
      label: ExecuteModes.SCHEDULED_EXECUTION,
      subTitle: t('指定时间执行'),
      title: t('定时执行'),
    },
  ];

  const formData = reactive(createDefaultFormData());

  // 记录进入页面（或克隆回填）后的初始表单数据，提单成功后恢复到未修改状态
  let initialFormData: ReturnType<typeof createDefaultFormData> | null = null;

  const cloneFormData = (data: ReturnType<typeof createDefaultFormData>) => ({
    execute_mode: data.execute_mode,
    payload: { ...data.payload },
    specified_execution_time: data.specified_execution_time ? new Date(data.specified_execution_time) : undefined,
    tableData: data.tableData.map((item) => ({
      ...item,
      key_black_regex: [...item.key_black_regex],
      key_white_regex: [...item.key_white_regex],
    })),
  });

  const saveInitialFormData = () => {
    initialFormData = cloneFormData(formData);
  };

  const resetToInitialFormData = () => {
    if (initialFormData) {
      Object.assign(formData, cloneFormData(initialFormData));
    }
  };

  const formRef = useTemplateRef('form');

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const handleColumnBatchEdit = (value: string[], field: string) => {
    formData.tableData.forEach((item) => {
      Object.assign(item, { [field]: value });
    });
  };

  const handleSubmit = () => {
    // 没有关联的数据复制记录时表格为空，不能提交
    if (formData.tableData.length < 1) {
      messageError(t('请先从数据复制记录发起校验修复'));
      return;
    }
    Promise.all([editableTableRef.value!.validate(), formRef.value!.validate()]).then(() => {
      const info = formData.tableData[0];
      createTicketRun({
        details: {
          execute_mode: formData.execute_mode,
          infos: [
            {
              bill_id: info.bill_id,
              dst_cluster: info.dst_cluster,
              key_black_regex: isBlackKeyEditable.value ? info.key_black_regex.join('\n') : '',
              key_white_regex: info.key_white_regex.join('\n'),
              src_cluster: info.src_cluster,
            },
          ],
          ...(formData.execute_mode === ExecuteModes.SCHEDULED_EXECUTION && formData.specified_execution_time
            ? { specified_execution_time: formatDatetime(formData.specified_execution_time) }
            : {}),
        },
        ...formData.payload,
      });
    });
  };

  // 重置（复制方向来自关联记录，不随表单重置；已加载记录时恢复为初始未修改状态）
  const handleReset = () => {
    if (initialFormData) {
      resetToInitialFormData();
      nextTick(() => {
        editableTableRef.value?.clearValidate();
      });
      return;
    }
    copyType.value = undefined;
    Object.assign(formData, createDefaultFormData());
  };

  onMounted(() => {
    const { historyJobId } = route.query;
    const jobId = Number(historyJobId);
    // URL 手改成非数字 / 多值时不请求
    if (!historyJobId || Number.isNaN(jobId)) {
      return;
    }
    getRedisDTSHistoryJobs({
      id: jobId,
    }).then((result) => {
      if (result.results.length > 0) {
        const item = result.results[0];
        copyType.value = item.dts_copy_type;
        formData.tableData = [
          {
            bill_id: item.bill_id,
            dst_cluster: item.dst_cluster,
            key_black_regex: item.key_black_regex === '' ? [] : item.key_black_regex.split('\n'),
            key_white_regex: item.key_white_regex === '' ? [] : item.key_white_regex.split('\n'),
            src_cluster: item.src_cluster,
          },
        ];
        saveInitialFormData();
      }
    });
  });

  defineExpose({
    routerBack() {
      if (route.query.from) {
        router.back();
        return;
      }
      router.push({
        name: 'RedisToolboxIndex',
      });
    },
  });
</script>

<style lang="less" scoped>
  .redis-datacopy-check-repair {
    padding: 24px;
    overflow: hidden;
    background-color: #fff;
  }

  :deep(.smart-action-bottom-placeholder) {
    padding: 0 24px;
  }
</style>
