<template>
  <div class="cluser-detail-instance-box">
    <div
      v-if="!clusterType.includes('k8s')"
      class="action-box">
      <BkRadioGroup
        v-model="viewType"
        type="capsule"
        @change="handleViewTypeChange">
        <BkRadioButton label="table">
          {{ t('表格视图') }}
        </BkRadioButton>
        <BkRadioButton label="topo">
          {{ t('拓扑视图') }}
        </BkRadioButton>
      </BkRadioGroup>
      <BkButton
        style="width: 105px; margin-left: auto"
        @click="handleNotAliveHostIp">
        {{ t('复制异常 IP') }}
      </BkButton>
      <BkButton
        class="ml-8"
        style="width: 105px"
        @click="handleAllHostIp">
        {{ t('复制所有 IP') }}
      </BkButton>
    </div>
    <div
      v-show="viewType === 'table'"
      style="height: 100%">
      <ViewTable
        :cluster-role-node-group="clusterRoleNodeGroup"
        :cluster-type="clusterType" />
    </div>
    <ViewTopo
      v-if="viewType === 'topo'"
      :cluster-data="clusterData"
      :cluster-type="clusterType"
      :db-type="dbType" />
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRoute, useRouter } from 'vue-router';

  import type { ClusterListNode } from '@services/types';

  import { useUrlSearch } from '@hooks';

  import { ClusterInstStatusKeys, DBTypes } from '@common/const';

  import { execCopy, messageWarn } from '@utils';

  import { URL_CLUSTER_TOPO_VIEW_TYPE_KEY } from '../../constants';

  import ViewTable from './components/ViewTable.vue';
  import ViewTopo from './components/ViewTopo.vue';

  interface Props {
    clusterData: {
      cluster_name: string;
      id: number;
      isOffline: boolean;
      k8s_cluster_name?: string;
      namespace?: string;
    };
    clusterRoleNodeGroup: Record<string, ClusterListNode[]>;
    clusterType: ComponentProps<typeof ViewTopo>['clusterType'];
    dbType: DBTypes;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const { getSearchParams } = useUrlSearch();

  const viewType = ref(
    props.clusterType.includes('k8s') ? 'topo' : String(route.query[URL_CLUSTER_TOPO_VIEW_TYPE_KEY] || 'table'),
  );

  const handleNotAliveHostIp = () => {
    const ipList = _.uniq(
      _.flatten(Object.values(props.clusterRoleNodeGroup)).reduce<string[]>((result, item) => {
        if (item.status === ClusterInstStatusKeys.UNAVAILABLE) {
          // 「复制异常 IP」与「复制所有 IP」口径一致，只复制 IP，不带端口（instance 是 ip:port）
          result.push(item.ip);
        }
        return result;
      }, []),
    );

    if (ipList.length < 1) {
      messageWarn(t('没有可复制 IP'));
      return;
    }

    execCopy(
      ipList.join('\n'),
      t('复制成功，共n条', {
        n: ipList.length,
      }),
    );
  };

  const handleAllHostIp = () => {
    const ipList = _.uniq(_.flatten(Object.values(props.clusterRoleNodeGroup)).map((item) => item.ip));
    if (ipList.length < 1) {
      messageWarn(t('没有可复制 IP'));
      return;
    }
    execCopy(
      ipList.join('\n'),
      t('复制成功，共n条', {
        n: ipList.length,
      }),
    );
  };

  const handleViewTypeChange = (value: string) => {
    router.replace({
      query: {
        ...getSearchParams(),
        [URL_CLUSTER_TOPO_VIEW_TYPE_KEY]: value,
      },
    });
  };
</script>
<style lang="less">
  .cluser-detail-instance-box {
    height: 100%;

    .action-box {
      display: flex;
      padding: 16px 0;
    }
  }
</style>
