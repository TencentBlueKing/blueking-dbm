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
  <DbDialog
    class="cluster-domain-dns-relation"
    :is-show="isShow"
    quick-close
    show-mask
    :title="t('手动配置域名 DNS 记录')"
    :width="560"
    @closed="handleClosed">
    <BkLoading :loading="loading">
      <PrimaryTable
        class="entry-config-table-box"
        :data="tableData"
        :max-height="450"
        row-key="entry">
        <TableColumn
          col-key="entry"
          :title="t('访问入口')"
          :width="300">
          <template #default="{ row: rowData }: { row: ClusterEntryInfo }">
            {{ rowData.cluster_entry_type }}
            <template v-if="['master_entry', 'proxy_entry'].includes(rowData.role)">
              <DbTag
                v-if="rowData.cluster_entry_type === 'polaris'"
                class="entry-polary-tag"
                size="small"
                theme="success">
                {{ t('北极星') }}
              </DbTag>
              <DbTag
                v-else-if="['clb', 'clbDns'].includes(rowData.cluster_entry_type)"
                class="entry-clb-tag"
                size="small"
                theme="success">
                CLB
              </DbTag>
              <DbTag
                v-else
                size="small"
                theme="info">
                {{ t('主') }}
              </DbTag>
            </template>
            <DbTag
              v-if="rowData.role === 'slave_entry'"
              size="small"
              theme="success">
              {{ t('从') }}
            </DbTag>
            <DbTag
              v-if="rowData.role === 'node_entry'"
              size="small"
              theme="success">
              Nodes
            </DbTag>
            {{ rowData.entry }}
          </template>
        </TableColumn>
        <TableColumn
          class-name="entry-config-ips-column"
          col-key="ips"
          :min-width="200"
          title="Bind IP">
          <template #default="{ row: rowData }: { row: ClusterEntryInfo }">
            <RenderBindIps
              v-if="rowData.ips"
              :cluster-data="data"
              :data="rowData"
              @success="handleSuccess" />
            <span v-if="!rowData.ips">--</span>
          </template>
        </TableColumn>
      </PrimaryTable>
    </BkLoading>
  </DbDialog>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import ClusterEntryDetailModel, { type DnsTargetDetails } from '@services/model/cluster-entry/cluster-entry-details';
  import { getClusterEntries } from '@services/source/clusterEntry';

  import type { ClusterDomainDnsRelationData, ClusterEntryInfo } from '../Index.vue';

  import RenderBindIps from './RenderBindIps.vue';

  export interface Props {
    data: ClusterDomainDnsRelationData;
  }

  interface Emits {
    (e: 'closed'): void;
    (e: 'success'): void;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const isShow = ref(true);
  const tableData = ref<ClusterEntryInfo[]>([]);

  const { loading, run: fetchResources } = useRequest(getClusterEntries, {
    manual: true,
    onSuccess: (data) => {
      tableData.value = data
        .filter((item) => item.cluster_entry_type === 'dns')
        .map((item) => ({
          cluster_entry_type: item.cluster_entry_type,
          entry: item.entry,
          ips: (item as ClusterEntryDetailModel<DnsTargetDetails>).target_details.map((row) => row.ip).join('\n'),
          port: (item as ClusterEntryDetailModel<DnsTargetDetails>).target_details[0]?.port,
          role: item.role,
        }))
        .sort((a) => (a.role === 'master_entry' ? -1 : 1));
    },
  });

  watch(
    isShow,
    () => {
      if (isShow.value && props.data.id !== 0) {
        fetchResources({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          cluster_id: props.data.id,
        });
      }
    },
    {
      immediate: true,
    },
  );

  const handleSuccess = () => {
    emits('success');
  };

  const handleClosed = () => {
    isShow.value = false;
    emits('closed');
  };
</script>
<style lang="less">
  .cluster-domain-dns-relation {
    .bk-modal-footer {
      display: none;
    }

    .entry-clb-tag {
      color: #8e3aff;
      cursor: pointer;
      background-color: #f2edff;

      &:hover {
        color: #8e3aff;
        background-color: #e3d9fe;
      }
    }

    .entry-polary-tag {
      color: #3a84ff;
      cursor: pointer;
      background-color: #edf4ff;

      &:hover {
        color: #3a84ff;
        background-color: #e1ecff;
      }
    }
  }
</style>
