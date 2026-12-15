<template>
  <Column
    :description="t('通过列与列值确定记录')"
    :disabled-method="disabledMethod"
    field="rows_filter"
    :label="t('待闪回的记录')"
    :min-width="380"
    required
    :rules="rules">
    <template #headAppend>
      <BatchEditColumn
        v-model="showBatchEdit"
        :title="t('待闪回的记录')"
        type="textarea"
        @change="handleBatchEditChange">
        <span
          v-bk-tooltips="t('统一设置：将该列统一设置为相同的值')"
          class="batch-edit-btn"
          @click="handleBatchEditShow">
          <DbIcon type="bulk-edit" />
        </span>
      </BatchEditColumn>
    </template>
    <EditTextarea v-model="modelValue" />
    <template #tips>
      <div class="mysql-db-name-tips">
        <div style="font-weight: 700">{{ t('待闪回的记录') }}：</div>
        <div>
          <span>{{ t('填写示例：') }}</span>
        </div>
        <div>
          <div class="circle-dot"></div>
          <span>{{ t('字段名： field_A，field_B…，多个字段逗号分隔') }}</span>
        </div>
        <div>
          <div class="circle-dot"></div>
          <span>{{ t('字段值 1：va1_A, va1_B…，多个值逗号分隔') }}</span>
        </div>
        <div>
          <div class="circle-dot"></div>
          <span>{{ t('字段值 2：va2_A, va2_B…，') }}</span>
        </div>
        <div class="mt-10">
          <span>{{ t("如下示例，表示闪回 id=100 and name = 'zhangsan' 的记录") }}</span>
        </div>
        <div>
          <div class="circle-dot"></div>
          <span>{{ t('id, name') }}</span>
        </div>
        <div>
          <div class="circle-dot"></div>
          <span>{{ t('100 ,zhangsan') }}</span>
        </div>
      </div>
    </template>
  </Column>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import { Column, Textarea as EditTextarea } from '@components/editable-table/Index.vue';

  import BatchEditColumn from '@views/db-manage/common/batch-edit-column/Index.vue';

  interface Props {
    clusterId?: number;
  }

  type Emits = (e: 'batch-edit', value: string, field: string) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<string>();

  const { t } = useI18n();

  const showBatchEdit = ref(false);

  const rules = [
    {
      message: t('待闪回的记录格式不正确'),
      trigger: 'blur',
      validator: (value: string) => {
        // 与后端 mysql_flashback.validate_rows_filter 口径对齐：先去掉空格，末尾换行不算一行数据（csv 解析不会产生空行）
        const lineList = (value || '').replace(/ /g, '').replace(/\n+$/, '').split('\n');
        if (lineList.length < 2) {
          return false;
        }
        const columnCount = lineList[0].split(',').length;
        return _.every(lineList, (lineItem) => lineItem.split(',').length === columnCount);
      },
    },
  ];

  const disabledMethod = () => (props.clusterId ? false : t('请先选择集群'));

  const handleBatchEditShow = () => {
    showBatchEdit.value = true;
  };

  const handleBatchEditChange = (value: string[] | string) => {
    emits('batch-edit', value as string, 'rows_filter');
  };
</script>
