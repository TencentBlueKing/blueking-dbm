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
    field="slave.instance_address"
    :label="t('从库实例')"
    :loading="loading"
    :min-width="150"
    readonly
    required>
    <EditableBlock
      v-model="modelValue.instance_address"
      :placeholder="t('自动生成')" />
  </EditableColumn>
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getRemoteMachineInstancePair } from '@services/source/mysqlCluster';

  interface Props {
    master: {
      bk_biz_id: number;
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
      port: number;
    };
  }

  const props = defineProps<Props>();

  const modelValue = defineModel<{
    bk_biz_id: number;
    bk_cloud_id: number;
    bk_host_id: number;
    instance_address: string;
    ip: string;
    port: number;
  }>({
    required: true,
  });

  const { t } = useI18n();

  const { loading, run: querySlave } = useRequest(getRemoteMachineInstancePair, {
    manual: true,
    onSuccess: (data) => {
      const [item] = Object.values(data.machines);
      if (item) {
        modelValue.value = {
          bk_biz_id: item.bk_biz_id,
          bk_cloud_id: item.bk_cloud_id,
          bk_host_id: item.bk_host_id,
          // 从库实例展示对端从库主机 IP（与 MySQL 同构页一致），端口沿用主库实例端口
          instance_address: `${item.ip}:${props.master.port}`,
          ip: item.ip,
          port: props.master.port,
        };
      }
    },
  });

  watch(
    () => props.master,
    () => {
      if (props.master.bk_host_id) {
        querySlave({
          bk_biz_id: props.master.bk_biz_id,
          machines: [`${props.master.bk_cloud_id}:${props.master.ip}`],
        });
      } else {
        modelValue.value = {
          bk_biz_id: 0,
          bk_cloud_id: 0,
          bk_host_id: 0,
          instance_address: '',
          ip: '',
          port: 0,
        };
      }
    },
    {
      immediate: true,
    },
  );
</script>
