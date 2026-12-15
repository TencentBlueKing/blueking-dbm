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
  <DbSideslider
    ref="sideslider"
    v-model:is-show="isShow"
    background-color="#F5F7FA"
    class="big-data-machine-replace-box"
    quick-close
    :title="title"
    :width="960">
    <div
      v-if="!isEmpty"
      class="machine-replace-wrapper">
      <BkRadioGroup
        v-model="ipSource"
        class="ip-srouce-box">
        <BkRadioButton label="resource_pool">
          {{ t('资源池自动匹配') }}
        </BkRadioButton>
        <!-- <BkRadioButton label="manual_input">
          {{ t('资源池手动选择') }}
        </BkRadioButton> -->
      </BkRadioGroup>
      <template
        v-for="[key, nodeInfo] in Object.entries(modelValue)"
        :key="key">
        <div
          v-show="nodeInfo.oldHostList.length > 0"
          class="node-item">
          <div class="item-label">{{ nodeInfo.label }}</div>
          <ReourcePanel
            ref="nodeRefs"
            v-model:host-list="nodeInfo.hostList"
            v-model:old-host-list="nodeInfo.oldHostList"
            v-model:resource-spec="nodeInfo.resourceSpec"
            :cloud-info="{
              id: clusterData.bk_cloud_id,
              name: clusterData.bk_cloud_name,
            }"
            :data="nodeInfo"
            :db-type="clusterData.db_type"
            :disable-host-method="(data: TReplaceNode['hostList'][0]) => machineDisableHandler(data, key)"
            :ip-source="ipSource"
            @remove-node="handleRemoveNode" />
        </div>
      </template>
    </div>
    <div
      v-else
      class="node-empty">
      <BkException
        scene="part"
        type="empty">
        <template #description>
          <DbIcon type="attention" />
          <span>{{ t('请先返回列表选择要替换的节点 IP') }}</span>
        </template>
      </BkException>
    </div>
    <template #footer>
      <BkButton
        class="w-88"
        :loading="isSubmiting"
        theme="primary"
        @click="handleSubmit">
        {{ t('提交') }}
      </BkButton>
      <BkButton
        class="w-88 ml-8"
        @click="handleCancel">
        {{ t('取消') }}
      </BkButton>
    </template>
  </DbSideslider>
</template>
<script lang="tsx">
  import { InfoBox } from 'bkui-vue';
  import { useI18n } from 'vue-i18n';

  import DbResourceModel from '@services/model/db-resource/DbResource';
  import type { HostInfo } from '@services/types';

  import { useCreateTicket } from '@hooks';

  import { DBTypes, TicketTypes } from '@common/const';

  import { messageError } from '@utils';

  import ReourcePanel from './ResourcePanel.vue';

  export interface TReplaceNode {
    // 集群id
    clusterId: number;
    hostList: DbResourceModel[];
    // 集群的节点展示名称
    label: string;
    oldHostList: {
      bk_cloud_id: number;
      bk_host_id: number;
      host_info: HostInfo;
      ip: string;
      related_instances: {
        bk_instance_id: number;
      }[];
    }[];
    // 扩容资源池
    resourceSpec: {
      count: number;
      labels: {
        id: number;
        value: string;
      }[];
      spec_id: number;
    };
    // 集群的节点类型
    role: string;
    // 资源池规格集群类型
    specClusterType: string;
    // 资源池规格集群类型
    specMachineType: string;
  }

  interface INodeValue {
    new_nodes: {
      bk_biz_id: number;
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
    }[];
    old_nodes: {
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
    }[];
    resource_spec: {
      count: number;
      labels: TReplaceNode['resourceSpec']['labels'];
      spec_id: number;
    };
  }

  const ticketTypeMap = {
    [DBTypes.DORIS]: TicketTypes.DORIS_REPLACE,
    // [DBTypes.ES]: TicketTypes.ES_REPLACE,
    [DBTypes.HDFS]: TicketTypes.HDFS_REPLACE,
    [DBTypes.KAFKA]: TicketTypes.KAFKA_REPLACE,
    [DBTypes.PULSAR]: TicketTypes.PULSAR_REPLACE,
  };

  export interface Props {
    clusterData: {
      bk_cloud_id: number;
      bk_cloud_name: string;
      db_type: keyof typeof ticketTypeMap;
      id: number;
    };
    machineDisableMethod?: (machine: TReplaceNode['hostList'][0], role: string) => boolean | string;
    title: string;
  }

  export interface Emits {
    (e: 'removeNode', node: TReplaceNode['oldHostList'][number]): void;
    (e: 'submit'): void;
  }
</script>

<script setup lang="tsx">
  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const isShow = defineModel<boolean>('isShow', {
    default: false,
  });

  const modelValue = defineModel<Record<string, TReplaceNode>>({
    required: true,
  });

  const { t } = useI18n();

  const sidesliderRef = useTemplateRef('sideslider');

  const getResourceSpce = () => {
    if (ipSource.value === 'manual_input') {
      return Object.entries(modelValue.value).reduce(
        (result, [nodeName, nodeInfo]) => {
          return Object.assign(result, {
            [nodeName]: {
              count: nodeInfo.hostList.length,
              hosts: nodeInfo.hostList.map((hostItem) => ({
                bk_biz_id: hostItem.dedicated_biz,
                bk_cloud_id: hostItem.bk_cloud_id,
                bk_disk: hostItem.bk_disk,
                bk_host_id: hostItem.bk_host_id,
                ip: hostItem.ip,
              })),
              spec_id: 0,
            },
          });
        },
        {} as Record<
          string,
          {
            count: number;
            hosts: TReplaceNode['hostList'];
            spec_id: number;
          }
        >,
      );
    }
    return Object.entries(modelValue.value).reduce(
      (result, [nodeName, nodeInfo]) => {
        return Object.assign(result, {
          [nodeName]: {
            count: nodeInfo.resourceSpec.count,
            label_names: nodeInfo.resourceSpec.labels.map((item) => item.value),
            labels: nodeInfo.resourceSpec.labels.map((item) => String(item.id)),
            spec_id: nodeInfo.resourceSpec.spec_id,
          },
        });
      },
      {} as TReplaceNode['resourceSpec'],
    );
  };

  const getOldNodes = () => {
    return Object.entries(modelValue.value).reduce(
      (result, [nodeName, nodeInfo]) => {
        return Object.assign(result, {
          [nodeName]: nodeInfo.oldHostList.map((item) => ({
            bk_cloud_id: item.bk_cloud_id,
            bk_host_id: item.bk_host_id,
            ip: item.ip,
          })),
        });
      },
      {} as Record<string, INodeValue['old_nodes']>,
    );
  };

  const { loading: isSubmiting, run: createTicket } = useCreateTicket<{
    cluster_id: number;
    ip_source: string;
    old_nodes: ReturnType<typeof getOldNodes>;
    resource_spec: ReturnType<typeof getResourceSpce>;
  }>(ticketTypeMap[props.clusterData.db_type], {
    // 非工具箱入口：失败由 hook 全局提示
    isToolbox: false,
    onSuccess() {
      emits('submit');
      isShow.value = false;
    },
  });

  const ipSource = ref('resource_pool');
  const nodeRefs = useTemplateRef('nodeRefs');

  const isEmpty = computed(() => {
    return Object.values(modelValue.value).every((item) => item.oldHostList.length < 1);
  });

  const machineDisableHandler = (hostData: TReplaceNode['hostList'][0], type: string) => {
    if (!props.machineDisableMethod) {
      return false;
    }
    return props.machineDisableMethod(hostData, type);
  };

  // 移除节点
  const handleRemoveNode = (node: TReplaceNode['oldHostList'][number]) => {
    emits('removeNode', node);
  };

  const handleSubmit = () => {
    if (isEmpty.value) {
      messageError(t('至少替换一种节点类型'));
      return;
    }

    Promise.all(nodeRefs.value!.map((item) => item!.validate())).then(
      () => {
        const replaceResult = Object.entries(modelValue.value).reduce<Record<string, INodeValue>>(
          (result, [key, nodeInfo]) => {
            if (nodeInfo.oldHostList.length < 1) {
              return Object.assign(result, {
                [key]: {
                  new_nodes: [],
                  resource_spec: {
                    count: 0,
                    labels: [],
                    spec_id: 0,
                  },
                },
              });
            }
            return Object.assign(result, {
              [key]: {
                new_nodes: nodeInfo.hostList.map((hostItem) => ({
                  bk_biz_id: hostItem.dedicated_biz,
                  bk_cloud_id: hostItem.bk_cloud_id,
                  bk_host_id: hostItem.bk_host_id,
                  ip: hostItem.ip,
                })),
                resource_spec: {
                  ...nodeInfo.resourceSpec,
                  count: nodeInfo.oldHostList.length,
                },
              },
            });
          },
          {},
        );

        const isEmptyValue = () => {
          if (ipSource.value === 'manual_input') {
            return Object.values(replaceResult).every((item) => item.new_nodes.length < 1);
          }
          return Object.values(replaceResult).every(
            (item) => item.resource_spec.spec_id > 0 && item.resource_spec.count < 1,
          );
        };

        if (isEmptyValue()) {
          messageError(t('替换节点不能为空'));
          return Promise.reject();
        }

        const getReplaceNodeNums = () => {
          if (ipSource.value === 'manual_input') {
            return Object.values(modelValue.value).reduce((result, nodeData) => result + nodeData.hostList.length, 0);
          }
          return Object.values(modelValue.value).reduce((result, nodeData) => {
            if (nodeData.resourceSpec.spec_id > 0) {
              return result + nodeData.oldHostList.length;
            }
            return result;
          }, 0);
        };

        InfoBox({
          cancelText: t('取消'),
          confirmText: t('确认'),
          contentAlign: 'center',
          footerAlign: 'center',
          headerAlign: 'center',
          onConfirm: () =>
            createTicket({
              details: {
                cluster_id: props.clusterData.id,
                ip_source: ipSource.value,
                old_nodes: getOldNodes(),
                resource_spec: getResourceSpce(),
              },
            }),
          subTitle: t('替换后原节点 IP 将不在可用，资源将会被释放'),
          title: t('确认替换n台节点IP', {
            n: getReplaceNodeNums(),
          }),
        });
      },
      () => {
        // 只接 Promise.all 的校验失败（不用 .catch，避免把 then 内「替换节点不能为空」的 reject 再提示一遍）：
        // 规格 / 资源标签的错误以 tooltips 挂在表单项上不够显眼，补一条提示，避免点提交像没反应
        messageError(t('请先完善替换节点的匹配规格和资源标签'));
      },
    );
  };

  // 点取消按钮：内容编辑过先弹离开确认，确认离开后再关闭
  const handleCancel = async () => {
    if (await sidesliderRef.value!.beforeClose()) {
      isShow.value = false;
    }
  };
</script>
<style lang="less">
  .big-data-machine-replace-box {
    .machine-replace-wrapper {
      padding: 18px 24px;
      font-size: 12px;
      line-height: 20px;
      color: #63656e;
    }

    .ip-srouce-box {
      display: flex;
      margin-bottom: 16px;

      .bk-radio-button {
        flex: 1;
        background: #fff;
      }
    }

    .node-item {
      & ~ .node-item {
        margin-top: 24px;
      }

      .item-label {
        margin-bottom: 6px;
        font-weight: bold;
        color: #313238;
      }
    }

    .node-empty {
      height: calc(100vh - 58px);
      padding-top: 168px;
    }
  }
</style>
