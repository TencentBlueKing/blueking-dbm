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
  <div class="delete-nodes">
    <NodeNumber :id="data.id" />
    <!-- <BkAlert
      v-if="normalCount <= 3"
      theme="warning"
      :title="t('当前正常的节点数量少于n ，不能删除节点，请先添加节点', [3])" /> -->
    <DbTable
      ref="tableRef"
      class="mt-16"
      :data-source="getRiakNodeList"
      row-key="bk_host_id"
      selectable
      @selection="handleSelection">
      <TableColumn
        col-key="ip"
        :title="t('节点 IP')">
        <template #default="{ row }">
          {{ row.ip || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="status"
        :min-width="100"
        :title="t('Agent状态')">
        <template #default="{ row }">
          <RenderHostStatus :data="row.status" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="disk"
        :title="t('磁盘容量(G)')">
        <template #default="{ row }">
          {{ row.disk || '--' }}
        </template>
      </TableColumn>
    </DbTable>
  </div>
</template>

<script setup lang="tsx">
  import { InfoBox } from 'bkui-vue';
  import { useI18n } from 'vue-i18n';

  import RiakModel from '@services/model/riak/riak';
  import RiakNodeModel from '@services/model/riak/riak-node';
  import { getRiakNodeList } from '@services/source/riak';

  import { useCreateTicket } from '@hooks';

  import { useGlobalBizs } from '@stores';

  import { TicketTypes } from '@common/const';

  import DbTable from '@components/db-table/IndexNew.vue';
  import RenderHostStatus from '@components/render-host-status/Index.vue';

  import { messageWarn } from '@utils';

  import NodeNumber from './NodeNumber.vue';

  interface Props {
    data: RiakModel;
  }

  type Emits = (e: 'submitSuccess') => void;

  interface Expose {
    submit: () => Promise<boolean>;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();
  const { currentBizId } = useGlobalBizs();

  const { run: createTicketRun } = useCreateTicket(TicketTypes.RIAK_CLUSTER_SCALE_IN, {
    isToolbox: false,
    onSuccess: () => {
      emits('submitSuccess');
    },
    successMessage: t('操作提交成功'),
  });

  let selectedList: RiakNodeModel[] = [];

  const tableRef = ref();

  // const nodeList = computed<RiakNodeModel[]>(() => tableRef.value?.getData() || []);
  // const normalCount = computed(() => nodeList.value.filter(nodeItem => nodeItem.isNodeNormal).length);

  // const isRowSelectEnable = ({ row }: { row: RiakNodeModel }) => {
  //   if (normalCount.value > 3) {
  //     return row.isNodeNormal;
  //   }
  //   return false;
  // };

  const fetchData = () => {
    // DbTable.fetchData 第二参是 loading，固定参数必须并进第一参，否则 cluster_id 丢失、请求路径拼成 undefined
    tableRef.value.fetchData({
      bk_biz_id: currentBizId,
      cluster_id: props.data.id,
    });
  };

  const handleSelection = (_: any, list: RiakNodeModel[]) => {
    selectedList = list;
  };

  onMounted(() => {
    fetchData();
  });

  defineExpose<Expose>({
    submit() {
      return new Promise((resolve, reject) => {
        const params = {
          id: props.data.id,
          nodes: selectedList,
        };

        if (params.nodes.length) {
          InfoBox({
            cancelText: t('取消'),
            confirmText: t('确认'),
            contentAlign: 'left',
            footerAlign: 'center',
            headerAlign: 'center',
            onClose: () => reject(),
            onConfirm: async () => {
              const ticketId = await createTicketRun({
                details: {
                  bk_cloud_id: props.data.bk_cloud_id,
                  cluster_id: props.data.id,
                  old_nodes: {
                    riak: selectedList.map((nodeItem: RiakNodeModel) => ({
                      bk_cloud_id: nodeItem.bk_cloud_id,
                      bk_host_id: nodeItem.bk_host_id,
                      ip: nodeItem.ip,
                    })),
                  },
                },
              });
              const isSuccess = Boolean(ticketId);
              resolve(isSuccess);
              return isSuccess;
            },
            subTitle: (
              <>
                <p>
                  {t('节点IP')}：
                  {params.nodes.map((riakNodeItem: RiakNodeModel) => (
                    <span>{riakNodeItem.ip}</span>
                  ))}
                </p>
                <p>{t('删除后不可恢复，请谨慎操作！')}</p>
              </>
            ),
            title: t('确认删除n个节点?', [params.nodes.length]),
          });
        } else {
          messageWarn(t('请选择xx', [t('节点实例')]));
          reject();
        }
      });
    },
  });
</script>

<style lang="less" scoped>
  .delete-nodes {
    padding: 0 40px 24px;
  }
</style>
