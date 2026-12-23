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
    :append-rules="rules"
    field="master.ip"
    fixed="left"
    :label="t('故障主库主机')"
    :loading="loading"
    :min-width="240"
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
      v-model="modelValue.ip"
      :placeholder="t('请输入如: 192.168.10.2')"
      @change="handleChange" />
  </EditableColumn>
  <HostSelector
    v-model="selectedInstances"
    v-model:is-show="showSelector"
    :cluster-types="[ClusterTypes.SQLSERVER_HA]"
    :data-source-map="dataSourceMap"
    :tab-name-map="{ [ClusterTypes.SQLSERVER_HA]: t('Master 主机') }"
    @change="handleSelectorChange" />
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { checkInstance } from '@services/source/dbbase';
  import { getMachineList } from '@services/source/sqlserveHaCluster';

  import { ClusterTypes, DBTypes } from '@common/const';
  import { ipv4 } from '@common/regex';

  import HostSelector, { type HostModel, type HostSelectorValues } from '@components/host-selector/Index.vue';
  import { withFixedParams } from '@components/selector-with-fixed-params';

  export type SelectorHost = HostModel<ClusterTypes.SQLSERVER_HA>;

  interface Props {
    selected: Array<typeof modelValue.value>;
  }

  type Emits = (e: 'batch-edit', list: SelectorHost[]) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<{
    bk_biz_id: number;
    bk_cloud_id: number;
    bk_host_id: number;
    ip: string;
    related_clusters: {
      id: number;
      master_domain: string;
    }[];
    role: string;
  }>({
    required: true,
  });

  const { t } = useI18n();

  // Master 主机：角色过滤 backend_master
  const dataSourceMap = {
    [ClusterTypes.SQLSERVER_HA]: withFixedParams(
      {
        instance_role: 'backend_master',
      },
      (params: ServiceParameters<typeof getMachineList>) => getMachineList(params),
    ),
  };

  const showSelector = ref(false);
  const selectedInstances = computed<HostSelectorValues<ClusterTypes.SQLSERVER_HA>>(() => ({
    [ClusterTypes.SQLSERVER_HA]: props.selected.map(
      (item) =>
        ({
          ip: item.ip,
        }) as HostModel<ClusterTypes.SQLSERVER_HA>,
    ),
  }));
  let illegalInstances = '';

  const rules = [
    {
      message: t('IP格式有误，请输入合法IP'),
      trigger: 'change',
      validator: (value: string) => !value || ipv4.test(value),
    },
    {
      message: t('cluster重复', [t('故障主库主机')]),
      trigger: 'change',
      validator: (value: string) => !value || props.selected.filter((item) => item.ip === value).length < 2,
    },
    {
      message: t('目标主机不存在'),
      trigger: 'blur',
      validator: (value: string) => !value || Boolean(modelValue.value.bk_host_id),
    },
    {
      message: '',
      trigger: 'blur',
      validator: (value: string) =>
        !value || illegalInstances ? t('主机存在非 Master 实例 (instances)', [illegalInstances]) : true,
    },
  ];

  const { loading, run: queryHost } = useRequest(checkInstance, {
    manual: true,
    onSuccess: (data) => {
      illegalInstances = data
        .filter((item) => item.role !== 'backend_master')
        .map((item) => item.instance_address)
        .join('、');
      const [currentHost] = data;
      if (currentHost) {
        modelValue.value = {
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          bk_cloud_id: currentHost.bk_cloud_id,
          bk_host_id: currentHost.bk_host_id,
          ip: currentHost.ip,
          related_clusters: currentHost.related_clusters.map((item) => ({
            id: item.id,
            master_domain: item.master_domain,
          })),
          role: currentHost.role,
        };
      }
    },
  });

  const handleShowSelector = () => {
    showSelector.value = true;
  };

  const handleChange = (value: string) => {
    illegalInstances = '';
    modelValue.value = {
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      bk_cloud_id: 0,
      bk_host_id: 0,
      ip: value,
      related_clusters: [],
      role: '',
    };
  };

  const handleSelectorChange = (selected: HostSelectorValues<ClusterTypes.SQLSERVER_HA>) => {
    emits('batch-edit', selected[ClusterTypes.SQLSERVER_HA]);
  };

  watch(
    modelValue,
    () => {
      if (modelValue.value.ip && !modelValue.value.bk_host_id) {
        queryHost({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_type: [ClusterTypes.SQLSERVER_HA],
          db_type: DBTypes.SQLSERVER,
          instance_addresses: [modelValue.value.ip],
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
