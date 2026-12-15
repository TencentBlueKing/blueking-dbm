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
    field="role"
    :label="t('节点类型')"
    :min-width="150"
    required>
    <template #headAppend>
      <BatchEditColumn
        v-model="showBatchEdit"
        :data-list="defaultOptions"
        :title="t('节点类型')"
        type="select"
        @change="handleBatchEditChange">
        <span
          v-bk-tooltips="t('统一设置：将该列统一设置为相同的值')"
          class="batch-edit-btn"
          @click="handleBatchEditShow">
          <DbIcon type="bulk-edit" />
        </span>
      </BatchEditColumn>
    </template>
    <EditableSelect
      v-model="modelValue"
      :input-search="false"
      :list="renderList" />
  </EditableColumn>
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';

  import TendbClusterModel from '@services/model/tendbcluster/tendbcluster';

  import BatchEditColumn from '@views/db-manage/common/batch-edit-column/Index.vue';

  interface Props {
    cluster: {
      spider_master: TendbClusterModel['spider_master'];
      spider_slave: TendbClusterModel['spider_slave'];
    };
  }

  type Emits = (e: 'batch-edit', value: string[], field: string) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<string>({
    required: true,
  });

  const hostList = defineModel<TendbClusterModel['spider_master']>('host-list', {
    required: true,
  });

  const { t } = useI18n();

  const defaultOptions = [
    {
      label: 'Spider Master',
      value: 'spider_master',
    },
    {
      label: 'Spider Slave',
      value: 'spider_slave',
    },
  ];

  const renderList = computed(() =>
    defaultOptions.filter((item) => props.cluster[item.value as 'spider_master' | 'spider_slave']?.length > 0),
  );

  const showBatchEdit = ref(false);

  const handleBatchEditShow = () => {
    showBatchEdit.value = true;
  };

  const handleBatchEditChange = (value: string[] | string) => {
    emits('batch-edit', value as string[], 'role');
  };

  // 集群变化（renderList 随之重算）或节点类型变化（手动切换、统一设置、批量录入）时都要按当前集群重算主机列表，
  // 否则改了集群域名后 hostList 仍是旧集群的 spider 主机，提交的 old_nodes 会作用到错误机器上
  watch([renderList, modelValue], () => {
    const firstRole = renderList.value[0]?.value;
    if (!modelValue.value && firstRole) {
      // 未选节点类型时默认取第一个可选类型（赋值会再次触发本 watch 重算 hostList）
      modelValue.value = firstRole;
      return;
    }
    hostList.value = (modelValue.value && props.cluster[modelValue.value as keyof Props['cluster']]) || [];
  });
</script>

<style lang="less" scoped>
  .batch-edit-btn {
    font-size: 14px;
    color: #3a84ff;
    cursor: pointer;
  }
</style>
