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
  <span v-db-console="accessEntryDbConsole">
    <BkButton
      v-if="isShowButton"
      :disabled="data.isOffline"
      text
      @click="handleOpen">
      {{ t('手动配置域名 DNS 记录') }}
    </BkButton>
  </span>
</template>
<script lang="ts">
  const dbConsoleMap = {
    [ClusterTypes.DORIS]: 'doris.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.ES]: 'es.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.HDFS]: 'hdfs.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.KAFKA]: 'kafka.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.MONGO_REPLICA_SET]: 'mongodb.replicaSetList.modifyEntryConfiguration',
    [ClusterTypes.MONGO_SHARED_CLUSTER]: 'mongodb.sharedClusterList.modifyEntryConfiguration',
    // [ClusterTypes.ORACLE_PRIMARY_STANDBY]: 'oracle.singleClusterList.modifyEntryConfiguration',
    // [ClusterTypes.ORACLE_SINGLE_NONE]: 'oracle.haClusterList.modifyEntryConfiguration',
    [ClusterTypes.PULSAR]: 'pulsar.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.REDIS]: 'redis.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.REDIS_INSTANCE]: 'redis.haClusterManage.modifyEntryConfiguration',
    [ClusterTypes.RIAK]: 'riak.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.SQLSERVER_HA]: 'sqlserver.haClusterList.modifyEntryConfiguration',
    [ClusterTypes.SQLSERVER_SINGLE]: 'sqlserver.singleClusterList.modifyEntryConfiguration',
    [ClusterTypes.TENDBCLUSTER]: 'tendbCluster.clusterManage.modifyEntryConfiguration',
    [ClusterTypes.TENDBHA]: 'mysql.haClusterList.modifyEntryConfiguration',
    [ClusterTypes.TENDBSINGLE]: 'mysql.singleClusterList.modifyEntryConfiguration',
  };
</script>
<script setup lang="ts">
  import type { VNode } from 'vue';
  import { createVNode, render } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRouter } from 'vue-router';

  import { useBizComponentDba } from '@hooks';

  import { useUserProfile } from '@stores';

  import { clusterRedisTypeList, ClusterTypes } from '@common/const';

  import DnsRelationDialog from './components/Dialog.vue';

  export interface ClusterEntryInfo {
    cluster_entry_type: string;
    entry: string;
    ips: string;
    port: number;
    role: string;
  }

  export interface ClusterDomainDnsRelationData {
    cluster_type: ClusterTypes;
    db_type: string;
    id: number;
    isOffline: boolean;
    permission: Record<string, boolean>;
  }

  export interface Props {
    data: ClusterDomainDnsRelationData;
  }

  export interface Slots {
    default: () => VNode;
  }

  type Emits = (e: 'success') => void;

  defineOptions({
    name: 'ClusterDomainDnsRelation',
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();
  defineSlots<Slots>();

  const { t } = useI18n();
  const router = useRouter();
  const instance = getCurrentInstance();
  const { isDba: isBizComponentDba } = useBizComponentDba(window.PROJECT_CONFIG.BIZ_ID, props.data.db_type);
  const { isSuperuser } = useUserProfile();

  const isShowButton = computed(() => isBizComponentDba.value || isSuperuser);

  let destroyDialog: (() => void) | undefined;

  const accessEntryDbConsole = computed(() => {
    if (clusterRedisTypeList.includes(props.data.cluster_type)) {
      return dbConsoleMap[ClusterTypes.REDIS];
    }
    return dbConsoleMap[props.data.cluster_type as keyof typeof dbConsoleMap] || false;
  });

  const handleOpen = () => {
    destroyDialog?.();

    // 操作菜单收起时会卸载插槽内容，弹窗挂到独立容器，避免随触发器一起被销毁
    const container = document.createElement('div');
    document.body.appendChild(container);

    const cleanup = () => {
      if (destroyDialog !== cleanup) {
        return;
      }
      destroyDialog = undefined;
      removeAfterEach?.();
      render(null, container);
      container.remove();
    };
    destroyDialog = cleanup;
    // 弹窗不在页面组件树内，路由离开时需要主动清理
    const removeAfterEach = router.afterEach(() => {
      cleanup();
    });

    const vnode = createVNode(DnsRelationDialog, {
      data: props.data,
      onClosed: () => nextTick(cleanup),
      onSuccess: () => emits('success'),
    });
    vnode.appContext = instance?.appContext ?? null;
    render(vnode, container);
  };
</script>
