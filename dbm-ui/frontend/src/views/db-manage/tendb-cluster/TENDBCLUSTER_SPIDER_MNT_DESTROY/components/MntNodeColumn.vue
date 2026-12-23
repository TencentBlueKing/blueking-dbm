<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<template>
  <EditableColumn
    :append-rules="rules"
    field="mntNode.instance_address"
    fixed="left"
    :label="t('运维节点')"
    :loading="loading"
    :min-width="150"
    required>
    <template #headAppend>
      <span
        v-bk-tooltips="t('批量选择')"
        class="batch-host-select"
        @click="handleShowSelector">
        <DbIcon type="batch-host-select" />
      </span>
    </template>
    <EditableInput
      v-model="modelValue.instance_address"
      :placeholder="t('请输入IP:Port')"
      @change="handleInputChange" />
  </EditableColumn>
  <InstanceSelector
    v-model="selectedInstances"
    v-model:is-show="showSelector"
    :cluster-types="[ClusterTypes.TENDBCLUSTER]"
    :data-source-map="dataSourceMap"
    @change="handleSelectorChange" />
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import TendbClusterInstanceModel from '@services/model/tendbcluster/tendbcluster-instance';
  import { checkInstance } from '@services/source/dbbase';
  import { getTendbclusterInstanceList } from '@services/source/tendbcluster';

  import { ClusterTypes, DBTypes } from '@common/const';
  import { ipPort } from '@common/regex';

  import InstanceSelector from '@components/instance-selector-new/Index.vue';
  import { withFixedParams } from '@components/selector-with-fixed-params';

  interface Props {
    handleRowMerge: () => void;
    selected: {
      instance_address: string;
    }[];
  }

  type Emits = (e: 'batch-edit', list: TendbClusterInstanceModel[]) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<{
    bk_biz_id: number;
    bk_cloud_id: number;
    bk_host_id: number;
    cluster_id: number;
    instance_address: string;
    ip: string;
    master_domain: string;
    port: number;
    role: string;
  }>({
    required: true,
  });

  const { t } = useI18n();

  const dataSourceMap = {
    [ClusterTypes.TENDBCLUSTER]: withFixedParams(
      {
        role: 'spider_mnt',
      },
      (params: ServiceParameters<typeof getTendbclusterInstanceList>) => getTendbclusterInstanceList(params),
    ),
  };

  const showSelector = ref(false);
  const selectedInstances = computed(() => ({
    [ClusterTypes.TENDBCLUSTER]: props.selected.map((item) => ({
      instance_address: item.instance_address,
    })) as TendbClusterInstanceModel[],
  }));

  const rules = [
    {
      message: t('实例格式有误，请输入 IP:Port'),
      trigger: 'change',
      validator: (value: string) => !value || ipPort.test(value),
    },
    {
      message: t('目标实例重复'),
      trigger: 'change',
      validator: (value: string) =>
        !value || props.selected.filter((item) => item.instance_address === value).length < 2,
    },
    {
      message: t('目标实例不存在'),
      trigger: 'change',
      validator: (value: string) => !value || Boolean(modelValue.value.bk_host_id),
    },
    {
      message: t('该实例非运维节点（spider_mnt）'),
      trigger: 'blur',
      validator: (value: string) => !value || modelValue.value.role === 'spider_mnt',
    },
  ];

  const { loading, run: queryHost } = useRequest(checkInstance, {
    manual: true,
    onSuccess: (data) => {
      if (data.length) {
        const [currentHost] = data;
        modelValue.value = {
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          bk_cloud_id: currentHost.bk_cloud_id,
          bk_host_id: currentHost.bk_host_id,
          cluster_id: currentHost.cluster_id,
          instance_address: currentHost.instance_address,
          ip: currentHost.ip,
          master_domain: currentHost.master_domain,
          port: currentHost.port,
          role: currentHost.role,
        };
        setTimeout(() => {
          props.handleRowMerge();
        });
      }
    },
  });

  const handleShowSelector = () => {
    showSelector.value = true;
  };

  const handleInputChange = (value: string) => {
    modelValue.value = {
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      bk_cloud_id: 0,
      bk_host_id: 0,
      cluster_id: 0,
      instance_address: value,
      ip: '',
      master_domain: '',
      port: 0,
      role: '',
    };
  };

  const handleSelectorChange = (selected: { [ClusterTypes.TENDBCLUSTER]: TendbClusterInstanceModel[] }) => {
    emits(
      'batch-edit',
      Object.values(selected).flatMap((item) => item),
    );
  };

  watch(
    modelValue,
    () => {
      if (modelValue.value.instance_address && !modelValue.value.bk_host_id) {
        queryHost({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_type: [ClusterTypes.TENDBCLUSTER],
          db_type: DBTypes.TENDBCLUSTER,
          instance_addresses: [modelValue.value.instance_address],
        });
      }
    },
    {
      immediate: true,
    },
  );
</script>
<style lang="less" scoped>
  .batch-host-select {
    font-size: 14px;
    color: #3a84ff;
    cursor: pointer;
  }
</style>
