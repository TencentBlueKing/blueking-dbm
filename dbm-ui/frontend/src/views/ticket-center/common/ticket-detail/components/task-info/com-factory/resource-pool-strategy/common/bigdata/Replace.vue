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
    v-for="(item, index) in dataList"
    :key="index">
    <strong class="ticket-details-info-title">{{ item.nodeText }}</strong>
    <InfoList>
      <InfoItem :label="t('集群')">
        {{ item.clusterName }}
      </InfoItem>
      <InfoItem :label="t('集群ID')">
        {{ item.clusterId }}
      </InfoItem>
      <InfoItem :label="t('服务器选择方式')">
        {{ item.ipSourceDisplay }}
      </InfoItem>
      <InfoItem
        :label="t('已选IP')"
        style="flex: 1 0 100%">
        <TicketInfoTable
          :data="item.hostList"
          ellipsis
          row-key="oldNodeIp">
          <TicketInfoTableColumn
            col-key="oldNodeIp"
            :get-copy-value="(row: RowData['hostList'][number]) => row.oldNodeIp"
            :title="t('被替换的节点IP')" />
          <TicketInfoTableColumn
            col-key="newNodeIp"
            :title="t('新节点IP')" />
          <TicketInfoTableColumn
            col-key="label_names"
            :min-width="200"
            :title="t('资源标签')">
            <template #default="{ row }: { row: RowData['hostList'][number] }">
              <template v-if="row.labelNames.length">
                <DbTag
                  v-for="labelItem in row.labelNames"
                  :key="labelItem">
                  {{ labelItem }}
                </DbTag>
              </template>
              <DbTag
                v-else
                theme="success">
                {{ t('通用无标签') }}
              </DbTag>
            </template>
          </TicketInfoTableColumn>
        </TicketInfoTable>
      </InfoItem>
    </InfoList>
  </div>
</template>

<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import TicketModel, { type Bigdata } from '@services/model/ticket/ticket';

  import InfoList, { Item as InfoItem } from '../../../components/info-list/Index.vue';

  interface Props {
    ticketDetails: TicketModel<Bigdata.ResourcePool.Replace>;
  }

  interface RowData {
    clusterId: number;
    clusterName: string;
    hostList: {
      labelNames: string[];
      newNodeIp: string;
      oldNodeIp: string;
    }[];
    ipSourceDisplay: string;
    nodeText: string;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const nodeTypeText: Record<string, string> = {
    bookkeeper: 'Bookkeeper',
    broker: 'Broker',
    client: 'Client',
    cold: t('冷节点'),
    datanode: 'DataNode',
    follower: 'Follower',
    hot: t('热节点'),
    master: 'Master',
    namenode: 'NameNode',
    proxy: 'Proxy',
    slave: 'Slave',
    warm: t('温节点'),
    zookeeper: 'Zookeeper',
  };

  const dataList = computed(() => {
    const list: RowData[] = [];
    const { cluster_id: clusterId, clusters, resource_spec: resourceSpec, specs } = props.ticketDetails.details;
    Object.entries(props.ticketDetails.details.old_nodes).forEach(([node, hosts]) => {
      const currentResourceSpec = resourceSpec[node as keyof typeof resourceSpec];
      // 该角色没有待替换节点，或本单据未提交该角色的资源规格，都无需展示
      if (!hosts.length || !currentResourceSpec) {
        return;
      }
      const isManulSelect = currentResourceSpec.hosts?.length > 0;
      // 规格已被删除时兜底 --，不能让 specs[spec_id].name 直接抛错
      const specName = specs[currentResourceSpec.spec_id]?.name || '--';
      list.push({
        clusterId,
        clusterName: clusters[clusterId]?.immute_domain || '--',
        // 手动选择时后端只保证替换前后数量一致，按同下标配对，不能每行都取 hosts[0]
        hostList: hosts.map((host: { ip: string }, hostIndex: number) => {
          return {
            labelNames: currentResourceSpec.label_names || [],
            newNodeIp: isManulSelect
              ? currentResourceSpec.hosts[hostIndex]?.ip || '--'
              : `${t('匹配规格：')} ${specName}`,
            oldNodeIp: host.ip,
          };
        }),
        ipSourceDisplay: isManulSelect ? t('从资源池手动选择') : t('从资源池自动匹配'),
        nodeText: nodeTypeText[node] || '--',
      });
    });
    return list;
  });
</script>
