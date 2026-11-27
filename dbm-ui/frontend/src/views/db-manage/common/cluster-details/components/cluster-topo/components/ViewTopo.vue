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
  <div
    ref="clusterTopoRef"
    class="cluster-details-topo-view"
    title="">
    <BkException
      v-if="showEmpty"
      class="empty-exception"
      :description="t('集群禁用态无法展示拓扑')"
      scene="part"
      :title="t('集群已禁用')"
      type="empty" />
    <template v-else>
      <div
        class="graph-action"
        @click.stop>
        <DbIcon
          v-bk-tooltips="t('放大')"
          class="graph-action-item"
          type="plus-circle"
          @click.stop="handleZoomIn" />
        <DbIcon
          v-bk-tooltips="t('缩小')"
          class="graph-action-item"
          type="minus-circle"
          @click.stop="handleZoomOut" />
        <DbIcon
          v-bk-tooltips="t('还原')"
          class="graph-action-item"
          type="position"
          @click.stop="handleZoomReset" />
        <DbIcon
          v-bk-tooltips="screenIcon.text"
          class="graph-action-item"
          :type="screenIcon.icon"
          @click.stop="toggle" />
      </div>
      <BkLoading
        class="cluster-details-graph-loading"
        :loading="pageLoading">
        <div
          id="clusterTopoGraphMain"
          class="cluster-details-graph" />
      </BkLoading>
    </template>
  </div>
  <template v-if="!showEmpty">
    <div
      v-show="false"
      id="node-details-tips">
      <div class="node-details">
        <BkLoading :loading="instState.isLoading">
          <h5 class="pb-12">
            {{ instState.activeId }}
          </h5>
          <template v-if="instDetails">
            <div
              v-for="item of detailColumns"
              :key="item.key"
              class="node-details-item">
              <span class="node-details-label">{{ item.label }}：</span>
              <span class="node-details-value">
                <Component
                  :is="item.render(getDetailValue(item.key))"
                  v-if="item.render" />
                <template v-else>{{ getDetailValue(item.key) || '--' }}</template>
              </span>
            </div>
            <a
              v-if="instState.nodeData?.url && showMore"
              class="node-details-link"
              :href="instState.nodeData.url"
              rel="noopener noreferrer"
              target="_blank">
              {{ t('更多详情') }}
              <i class="db-icon-link" />
            </a>
          </template>
        </BkLoading>
      </div>
    </div>
  </template>
</template>
<script lang="tsx">
  import type { VNode } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { getDorisTopoGraph } from '@services/source/doris';
  import { getEsTopoGraph } from '@services/source/es';
  import { getHdfsTopoGraph } from '@services/source/hdfs';
  import { getKafkaTopoGraph } from '@services/source/kafka';
  import { getMongoClustersTopoGraph } from '@services/source/mongodb';
  import { getOracleHaClusterTopoGraph } from '@services/source/oracleHaCluster';
  import { getOracleSingleClusterTopoGraph } from '@services/source/oracleSingleCluster';
  import { getPulsarTopoGraph } from '@services/source/pulsar';
  import { getQdrantHaTopoGraph } from '@services/source/qdrantHa';
  import { getRedisTopoGraph } from '@services/source/redis';
  import { getRiakTopoGraph } from '@services/source/riak';
  import { getHaClusterTopoGraph } from '@services/source/sqlserveHaCluster';
  import { getSingleClusterTopoGraph } from '@services/source/sqlserverSingleCluster';
  import { getSurrealdbHaTopoGraph } from '@services/source/surrealdbHa';
  import { getSurrealdbSingleTopoGraph } from '@services/source/surrealdbSingle';
  import { getTendbclusterTopoGraph } from '@services/source/tendbcluster';
  import { getTendbhaTopoGraph } from '@services/source/tendbha';
  import { getTendbsingleTopoGraph } from '@services/source/tendbsingle';
  import { getVictoriametricsClusterTopoGraph } from '@services/source/victoriametricsCluster';
  import { getVictoriametricsSelectTopoGraph } from '@services/source/victoriametricsSelect';
  import { type ResourceTopo } from '@services/types';

  import { ClusterTypes } from '@common/const';

  import DbStatus from '@components/db-status/index.vue';

  import { useFullscreen } from '@vueuse/core';

  import { type NodeConfig } from './common/graphData';
  import { useRenderGraph } from './common/useRenderGraph';

  const apiMap = {
    [ClusterTypes.DORIS]: getDorisTopoGraph,
    [ClusterTypes.ES]: getEsTopoGraph,
    [ClusterTypes.HDFS]: getHdfsTopoGraph,
    [ClusterTypes.KAFKA]: getKafkaTopoGraph,
    [ClusterTypes.MONGO_REPLICA_SET]: getMongoClustersTopoGraph,
    [ClusterTypes.MONGO_SHARED_CLUSTER]: getMongoClustersTopoGraph,
    [ClusterTypes.ORACLE_PRIMARY_STANDBY]: getOracleHaClusterTopoGraph,
    [ClusterTypes.ORACLE_SINGLE_NONE]: getOracleSingleClusterTopoGraph,
    [ClusterTypes.PREDIXY_REDIS_CLUSTER]: getRedisTopoGraph,
    [ClusterTypes.PREDIXY_TENDISPLUS_CLUSTER]: getRedisTopoGraph,
    [ClusterTypes.PREDIXY_TENDISPLUS_INSTANCE]: getRedisTopoGraph,
    [ClusterTypes.PULSAR]: getPulsarTopoGraph,
    [ClusterTypes.REDIS_INSTANCE]: getRedisTopoGraph,
    [ClusterTypes.RIAK]: getRiakTopoGraph,
    [ClusterTypes.SQLSERVER_HA]: getHaClusterTopoGraph,
    [ClusterTypes.SQLSERVER_SINGLE]: getSingleClusterTopoGraph,
    [ClusterTypes.TENDBCLUSTER]: getTendbclusterTopoGraph,
    [ClusterTypes.TENDBHA]: getTendbhaTopoGraph,
    [ClusterTypes.TENDBSINGLE]: getTendbsingleTopoGraph,
    [ClusterTypes.TWEMPROXY_REDIS_INSTANCE]: getRedisTopoGraph,
    [ClusterTypes.TWEMPROXY_TENDIS_SSD_INSTANCE]: getRedisTopoGraph,
  };

  const k8sApiMap = {
    [ClusterTypes.K8S_QDRANT_HA]: getQdrantHaTopoGraph,
    [ClusterTypes.K8S_SURREALDB_HA]: getSurrealdbHaTopoGraph,
    [ClusterTypes.K8S_SURREALDB_SINGLE]: getSurrealdbSingleTopoGraph,
    [ClusterTypes.K8S_VICTORIAMETRICS_CLUSTER]: getVictoriametricsClusterTopoGraph,
    [ClusterTypes.K8S_VICTORIAMETRICS_SELECT]: getVictoriametricsSelectTopoGraph,
  };

  // 节点详情浮层的展示列
  interface DetailColumn {
    key: string;
    label: string;
    render?: (value: unknown) => VNode;
  }
</script>
<script setup lang="tsx">
  import ClusterK8sInstanceStatus from '@components/cluster-k8s-instance-status/Index.vue';

  export interface Props {
    clusterData: {
      cluster_name: string;
      id: number;
      isOffline: boolean;
      k8s_cluster_name?: string;
      namespace?: string;
    };
    clusterType: keyof typeof apiMap | keyof typeof k8sApiMap;
    // eslint-disable-next-line vue/no-unused-properties
    dbType: string;
    // eslint-disable-next-line vue/no-unused-properties
    nodeConfig?: NodeConfig;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const { destroyGraph, handleZoomIn, handleZoomOut, handleZoomReset, instDetails, instState, renderDraph } =
    useRenderGraph(props);

  const clusterTopoRef = ref<HTMLDivElement>();
  const pageLoading = ref(false);

  const { isFullscreen, toggle } = useFullscreen(clusterTopoRef);

  const showMore = computed(() => props.clusterType === ClusterTypes.TENDBHA);
  const screenIcon = computed(() => ({
    icon: isFullscreen.value ? 'un-full-screen' : 'full-screen',
    text: isFullscreen.value ? t('取消全屏') : t('全屏'),
  }));
  const showEmpty = computed(() => props.clusterType.includes('k8s') && props.clusterData.isOffline);

  const isK8sCluster = computed(() => props.clusterType in k8sApiMap);

  // 支持按路径取嵌套字段，如 resourceUsage.cpuPercent
  const getDetailValue = (key: string) => {
    const detail = instDetails.value;
    if (!detail) {
      return undefined;
    }
    return key.split('.').reduce<unknown>((value, part) => {
      if (value === null || typeof value !== 'object') {
        return undefined;
      }
      return (value as Record<string, unknown>)[part];
    }, detail);
  };

  const renderPercent = (value: unknown) => {
    const number = Number(value);
    return <span>{Number.isFinite(number) ? `${number}%` : '--'}</span>;
  };

  const k8sDetailColumns: DetailColumn[] = [
    {
      key: 'componentName',
      label: t('组件'),
    },
    {
      key: 'podName',
      label: t('实例'),
    },
    {
      key: 'status',
      label: t('状态'),
      render: (status) => (status ? <ClusterK8sInstanceStatus data={String(status)} /> : <span>--</span>),
    },
    {
      key: 'node',
      label: t('所在节点'),
    },
    {
      key: 'resourceQuotaDisplay',
      label: t('资源配置'),
    },
    {
      key: 'resourceUsage.cpuPercent',
      label: 'CPU',
      render: renderPercent,
    },
    {
      key: 'resourceUsage.memoryPercent',
      label: t('内存'),
      render: renderPercent,
    },
    {
      key: 'resourceUsage.storagePercent',
      label: t('硬盘'),
      render: renderPercent,
    },
    {
      key: 'createdTimeDisplay',
      label: t('部署时间'),
    },
  ];

  const commonDetailColumns: DetailColumn[] = [
    {
      key: 'role',
      label: t('部署角色'),
    },
    {
      key: 'version',
      label: t('版本'),
    },
    {
      key: 'status',
      label: t('状态'),
      render: (status) => {
        if (!status) {
          return <span>--</span>;
        }

        const statusMap: Record<string, { text: string; theme: string }> = {
          running: {
            text: t('运行中'),
            theme: 'success',
          },
          unavailable: {
            text: t('异常'),
            theme: 'danger',
          },
        };
        // 未知状态按异常展示
        const info = statusMap[String(status)] || statusMap.unavailable;
        return <DbStatus theme={info.theme}>{info.text}</DbStatus>;
      },
    },
    {
      key: 'ip',
      label: t('主机IP'),
    },
    {
      key: 'bk_idc_city_name',
      label: t('地域'),
    },
    {
      key: 'bk_sub_zone',
      label: t('园区'),
    },
    {
      key: 'bk_cpu',
      label: 'CPU',
      render: (value) => <span>{Number.isFinite(value) ? `${value}${t('核')}` : '--'}</span>,
    },
    {
      key: 'bk_mem',
      label: t('内存'),
      render: (value) => <span>{Number.isFinite(value) ? `${value}MB` : '--'}</span>,
    },
    {
      key: 'bk_disk',
      label: t('硬盘'),
      render: (value) => <span>{Number.isFinite(value) ? `${value}GB` : '--'}</span>,
    },
  ];

  const detailColumns = computed(() => (isK8sCluster.value ? k8sDetailColumns : commonDetailColumns));

  let topoData: ResourceTopo | null = null;
  let fetchTimer: ReturnType<typeof setTimeout> | undefined;
  let renderTimer: ReturnType<typeof setTimeout> | undefined;

  watch(
    () => props.clusterData.id,
    () => {
      if (props.clusterData.id) {
        clearTimeout(fetchTimer);
        fetchTimer = setTimeout(() => {
          fetchResourceTopo(props.clusterData.id);
        });
      }
    },
    { immediate: true },
  );

  watch(isFullscreen, () => {
    if (topoData) {
      clearTimeout(renderTimer);
      renderTimer = setTimeout(() => {
        renderDraph(topoData!);
      });
    }
  });

  onBeforeUnmount(() => {
    clearTimeout(fetchTimer);
    clearTimeout(renderTimer);
    destroyGraph();
  });

  const fetchResourceTopo = (id: number) => {
    pageLoading.value = true;

    const getApi = () => {
      if (props.clusterType in k8sApiMap) {
        return k8sApiMap[props.clusterType as keyof typeof k8sApiMap]({
          cluster_id: id,
          k8sClusterName: props.clusterData.k8s_cluster_name!,
          namespace: props.clusterData.namespace!,
        });
      }

      return apiMap[props.clusterType as keyof typeof apiMap]({
        cluster_id: id,
      });
    };

    getApi()
      .then((data: ResourceTopo) => {
        // 集群已切换，丢弃旧集群的响应
        if (id !== props.clusterData.id) {
          return;
        }
        topoData = data;
        renderDraph(data);
      })
      .finally(() => {
        // 旧请求结束不影响新请求的 loading
        if (id === props.clusterData.id) {
          pageLoading.value = false;
        }
      });
  };
</script>
<style lang="less">
  .cluster-details-topo-view {
    height: calc(100% - 92px);

    .empty-exception {
      display: flex;
      height: 100%;
      align-items: center;
      justify-content: center;
    }

    .graph-action {
      display: flex;
      justify-content: flex-end;
      margin-bottom: 16px;

      .graph-action-item {
        display: block;
        margin-left: 16px;
        font-size: @font-size-large;
        text-align: center;
        cursor: pointer;

        &:hover {
          color: @primary-color;
        }
      }
    }
  }

  .cluster-details-graph-loading {
    height: calc(100% - 32px);
  }

  .cluster-details-graph {
    height: 100%;
    background-color: @bg-gray;
    border: 1px solid #f5f7fa;
  }

  .node-details {
    min-width: 252px;
    min-height: 240px;
    padding: 6px 8px;

    .node-details-item {
      display: flex;
      padding-bottom: 8px;
    }

    .node-details-label {
      width: 90px;
      padding-right: 4px;
      text-align: right;
      flex-shrink: 0;
    }

    .node-details-value {
      flex: 1;
      color: @title-color;
    }

    .node-details-link {
      display: block;
      padding-top: 8px;
      text-align: center;
    }
  }
</style>
