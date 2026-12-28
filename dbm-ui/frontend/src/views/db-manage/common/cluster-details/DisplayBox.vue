<template>
  <div class="cluster-detail-display-box">
    <div class="row-item">
      <div class="cluster-domain">
        {{ data.masterDomain }}
      </div>
      <slot name="clb">
        <div
          v-if="!data.cluster_type.includes('k8s') && data.isOnlineCLB"
          class="ml-4">
          <ClusterEntryPanel
            :cluster-id="data.id"
            entry-type="clb"
            size="big" />
        </div>
      </slot>
      <div
        v-if="data.isOnlinePolaris"
        class="ml-4">
        <ClusterEntryPanel
          :cluster-id="data.id"
          entry-type="polaris"
          :panel-width="418"
          size="big" />
      </div>
      <slot
        v-if="slots.load"
        name="load" />
      <CluterRelatedTicket
        v-if="data.operations.length > 0"
        class="ml-4"
        :data="data.operations"
        size="big" />
      <DbTag
        v-if="data.isOffline"
        class="ml-4"
        theme="warning"
        type="stroke">
        {{ t('已禁用') }}
      </DbTag>
      <slot />
      <DbDropdown
        class="ml-4 mr-20"
        placement="bottom-start">
        <div
          v-bk-tooltips="t('复制')"
          style="font-size: 18px; color: #3a84ff">
          <DbIcon type="links" />
        </div>
        <template #content>
          <DbDropdownItem @click="handleCopyClusterMasterDomainAndLink">
            {{ t('集群域名 + 集群链接') }}
          </DbDropdownItem>
          <DbDropdownItem @click="handleCopyDetailPageLink">
            {{ t('集群链接') }}
          </DbDropdownItem>
        </template>
      </DbDropdown>
      <RouterLink
        v-if="!isDetailRouterPage"
        style="margin-left: auto"
        target="_blank"
        :to="{
          name: clusterDetailRouterName,
          params: {
            clusterId: props.data.id,
          },
          query: newWindowQuery,
        }">
        <DbIcon
          class="mr-4"
          type="link" />
        {{ t('新窗口打开') }}
      </RouterLink>
    </div>
    <div class="row-item">
      <div class="item-label pr-4">ID:</div>
      <div>{{ data.id || '--' }}</div>
      <div class="item-label ml-16 pr-4">{{ t('集群标识') }}:</div>
      <div>{{ data.cluster_name || '--' }}</div>
      <div class="item-label ml-16 pr-4">{{ t('状态') }}:</div>
      <div>
        <ClusterRoleStatus :data="data" />
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import type { VNode } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRoute, useRouter } from 'vue-router';

  import TendbhaModel from '@services/model/mysql/tendbha';
  import type { ClusterListNode } from '@services/types';

  import ClusterEntryPanel from '@views/db-manage/common/cluster-entry-panel/Index.vue';
  import ClusterRoleStatus from '@views/db-manage/common/cluster-role-status/Index.vue';
  import CluterRelatedTicket from '@views/db-manage/common/ClusterDetailRelatedTicket.vue';

  import { execCopy, getSelfDomain } from '@utils';

  import { getClusterDetailPanel } from './cluster-detail-panel-store';
  import {
    URL_CLUSTER_DETAIL_MEMO_KEY,
    URL_CLUSTER_TOPO_VIEW_TYPE_KEY,
    URL_HEALTH_REPORT_DATE_KEY,
    URL_HOST_MEMO_KEY,
    URL_INSTANCE_MEMO_KEY,
    URL_K8S_OPERATION_MEMO_KEY,
    URL_PARAM_CONF_TAB_KEY,
    URL_RECORD_MEMO_KEY,
  } from './constants';

  interface Props {
    clusterDetailRouterName: string;
    data: {
      isOnlineCLB?: boolean;
      isOnlinePolaris?: boolean;
      roleFailedInstanceInfo: Record<string, ClusterListNode[]>;
    } & Pick<
      TendbhaModel,
      'masterDomain' | 'cluster_name' | 'region' | 'id' | 'isOffline' | 'operations' | 'id' | 'status' | 'cluster_type'
    >;
  }

  interface Slots {
    clb: () => VNode;
    default: () => VNode;
    load: () => VNode;
  }

  const props = defineProps<Props>();
  const slots = defineSlots<Slots>();

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();

  const isDetailRouterPage = props.clusterDetailRouterName === (route.name as string);

  // 各页签自己的筛选参数；实例列表与操作记录还通过 DbTable 同步分页、排序与表格筛选
  const panelFilterKeyMap: Record<string, string[]> = {
    healthReport: [URL_HEALTH_REPORT_DATE_KEY],
    host: [URL_HOST_MEMO_KEY],
    instance: [URL_INSTANCE_MEMO_KEY],
    operation: [URL_K8S_OPERATION_MEMO_KEY],
    paramConfig: [URL_PARAM_CONF_TAB_KEY],
    record: [URL_RECORD_MEMO_KEY],
    topo: [URL_CLUSTER_TOPO_VIEW_TYPE_KEY],
  };

  const getPanelFilterQuery = (panel: string, sourceQuery: Record<string, unknown>) => {
    const targetQuery: Record<string, string | string[]> = {
      [URL_CLUSTER_DETAIL_MEMO_KEY]: panel,
    };
    const copyQueryValue = (key: string) => {
      const value = sourceQuery[key];
      if (typeof value === 'string') {
        targetQuery[key] = value;
      } else if (Array.isArray(value)) {
        targetQuery[key] = value.filter((item): item is string => typeof item === 'string');
      }
    };
    (panelFilterKeyMap[panel] || []).forEach(copyQueryValue);
    if (['instance', 'operation'].includes(panel)) {
      Object.keys(sourceQuery).forEach((key) => {
        if (!key.startsWith('__')) {
          copyQueryValue(key);
        }
      });
    }
    return targetQuery;
  };

  const newWindowQuery = computed(() => {
    const isCurrentCluster = Number(route.params.clusterId) === props.data.id;
    const routePanel = isCurrentCluster ? route.query[URL_CLUSTER_DETAIL_MEMO_KEY] : undefined;
    const queryPanel = typeof routePanel === 'string' ? routePanel : '';
    const panel = queryPanel || getClusterDetailPanel(route.name, props.data.id);
    if (!panel) {
      return undefined;
    }
    if (isCurrentCluster) {
      return getPanelFilterQuery(panel, route.query);
    }
    return { [URL_CLUSTER_DETAIL_MEMO_KEY]: panel };
  });

  const handleCopyClusterMasterDomainAndLink = () => {
    const { href } = router.resolve({
      name: props.clusterDetailRouterName,
      params: {
        clusterId: props.data.id,
      },
    });

    execCopy(`${props.data.masterDomain}\n${getSelfDomain()}${href}`);
  };

  const handleCopyDetailPageLink = () => {
    const { href } = router.resolve({
      name: props.clusterDetailRouterName,
      params: {
        clusterId: props.data.id,
      },
    });
    execCopy(`${getSelfDomain()}${href}`);
  };
</script>
<style lang="less">
  .cluster-detail-display-box {
    padding: 16px 60px 16px 20px;
    font-size: 12px;
    line-height: 20px;
    color: #313238;
    white-space: nowrap;
    background: #f0f1f5;

    .row-item {
      display: flex;
      align-items: center;

      & ~ .row-item {
        margin-top: 4px;
      }
    }

    .cluster-domain {
      overflow: hidden;
      font-size: 16px;
      font-weight: 700;
      line-height: 24px;
      color: #313238;
      text-overflow: ellipsis;
      word-break: break-all;
    }

    .item-label {
      color: #979ba5;
    }
  }
</style>
