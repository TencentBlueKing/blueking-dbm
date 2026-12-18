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
  <RouteHeader
    :data="currentTaskflowDetail"
    :root-id="rootId"
    :status-count="statusCount"
    @refresh="handleRefresh" />
  <BkLoading :loading="!currentTaskflowDetail">
    <div
      ref="missionDetailPageRef"
      class="mission-detail-page">
      <div class="basic-info-main">
        <div class="item">
          <div class="title">ID：</div>
          <div class="content">{{ currentTaskflowDetail?.id }}</div>
        </div>
        <div class="item">
          <div class="title">{{ t('业务') }}：</div>
          <div class="content">{{ baseInfo.bk_biz_name }}</div>
        </div>
        <div class="item">
          <div class="title">{{ t('执行人') }}：</div>
          <div class="content">
            <bk-user-display-name :user-id="baseInfo.created_by" />
          </div>
        </div>
        <div class="item">
          <div class="title">{{ t('关联单据') }}：</div>
          <div class="content">
            <BkButton
              text
              theme="primary"
              @click="handleShowRelatedTicketDetail">
              {{ baseInfo.uid }}
            </BkButton>
          </div>
        </div>
        <div class="item">
          <div class="title">{{ t('创建时间') }}：</div>
          <div class="content">{{ utcDisplayTime(baseInfo.created_at) }}</div>
        </div>
        <div class="item">
          <div class="title">{{ t('结束时间') }}：</div>
          <div class="content">{{ utcDisplayTime(baseInfo.updated_at) }}</div>
        </div>
        <div class="item">
          <div class="title">{{ t('已耗时') }}：</div>
          <div class="content">
            <CostTimer
              :is-timing="baseInfo.status === 'RUNNING'"
              :start-time="utcTimeToSeconds(baseInfo.created_at)"
              :value="baseInfo.cost_time || 0" />
          </div>
        </div>
        <div
          v-if="baseInfo.bk_host_ids?.length"
          class="item">
          <div class="title">{{ t('涉及主机') }}：</div>
          <div class="content">
            <BkButton
              text
              theme="primary"
              @click="handleShowHostPreview">
              {{ baseInfo.bk_host_ids?.length || 0 }}
            </BkButton>
          </div>
        </div>
      </div>
      <BkTab
        v-model:active="activePanelId"
        class="detail-tab-main"
        type="card-grid">
        <BkTabPanel
          v-if="showDeliverResult"
          :label="t('交付结果')"
          name="deliver_result">
          <DeliverResult
            :root-id="rootId"
            :ticket-id="ticketId"
            @request-finish="handleDeliverList" />
        </BkTabPanel>
        <BkTabPanel
          :label="t('任务流程')"
          name="task_flow">
          <TaskFlow
            ref="taskFlowRef"
            :data="currentTaskflowDetail"
            :model="flowModel"
            :status-count="statusCount"
            @canvas-ready="handleCanvasReady"
            @refresh="handleRefresh" />
        </BkTabPanel>
        <BkTabPanel
          :label="t('操作历史')"
          name="operate_history">
          <OperationRecord
            ref="operationRecordRef"
            :root-id="rootId" />
        </BkTabPanel>
      </BkTab>
    </div>
  </BkLoading>
  <HostPreview
    v-model:is-show="showHostPreview"
    :host-ids="baseInfo.bk_host_ids || []" />
  <TableDetailDialog
    v-model="showRelatedTicketDetail"
    :default-offset-left="300"
    :min-width="900">
    <!-- 弹窗用的是 v-show，不跟着 showRelatedTicketDetail 一起判断，单据详情会常驻挂载，一直轮询单据状态 -->
    <TicketDetail
      v-if="showRelatedTicketDetail && ticketId"
      :ticket-id="ticketId" />
  </TableDetailDialog>
</template>
<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import { getTaskflowDetails } from '@services/source/taskflow';

  import { AiBluekingModeEnum, useState as useAiBluekingState } from '@components/ai-blueking/hooks/useState';
  import CostTimer from '@components/cost-timer/CostTimer.vue';
  import TicketDetail from '@components/ticket-detail/index.vue';

  import { utcDisplayTime, utcTimeToSeconds } from '@utils';

  import { useTimeoutPoll } from '@vueuse/core';

  import DeliverResult, { type AbstractItem } from './components/DeliverResult.vue';
  import HostPreview from './components/HostPreview.vue';
  import OperationRecord from './components/OperationRecord.vue';
  import RouteHeader from './components/RouteHeader.vue';
  import TaskFlow from './components/task-flow/Index.vue';
  import {
    countNodeStatus,
    type FlowDetail,
    parseFlow,
    superUserModeInjectionKey,
    ticketIdInjectionKey,
  } from './utils';

  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();

  const { changeMode, hide: hideAiBlueking } = useAiBluekingState();

  let isInitCanvas = false;
  let requestInterval = 10000;

  const ticketId = ref(0);
  const showHostPreview = ref(false);
  // 先按「有交付结果」渲染，请求未回来前由 DeliverResult 自己展示 loading；
  // 只有拿到确定的空结果才置 false
  const showDeliverResult = ref(true);
  const activePanelId = ref('deliver_result');
  const showRelatedTicketDetail = ref(false);
  const missionDetailPageRef = ref<HTMLElement>();
  const currentTaskflowDetail = ref<FlowDetail>();
  const taskFlowRef = ref<InstanceType<typeof TaskFlow>>();
  const operationRecordRef = ref<InstanceType<typeof OperationRecord>>();
  const isSuperUserMode = ref(false);

  const baseInfo = computed(() => currentTaskflowDetail.value?.flow_info || ({} as FlowDetail['flow_info']));
  const rootId = computed(() => route.params.root_id as string);

  // 流程只在这里解析一次，顶部状态角标、画布、搜索树、节点详情都用这一份
  const flowModel = computed(() =>
    currentTaskflowDetail.value?.activities ? parseFlow(currentTaskflowDetail.value) : undefined,
  );
  const statusCount = computed(() => (flowModel.value ? countNodeStatus(flowModel.value) : undefined));

  // 专家模式跨了 4 层组件，逐层透传等于每层都要声明一遍自己不关心的 model
  provide(superUserModeInjectionKey, isSuperUserMode);
  provide(ticketIdInjectionKey, ticketId);

  watch(activePanelId, async () => {
    if (activePanelId.value !== 'task_flow' || isInitCanvas) {
      return;
    }
    // 建图时这个页签还没显示，画布尺寸取的是 0，切过来后要等它渲染出来再同步
    await nextTick();
    isInitCanvas = true;
    await taskFlowRef.value?.checkAndInitCanvas();
    // 等待执行时定位第一个待执行节点，执行中时定位第一个执行中的节点。
    // 初始化会把视口重置回起点，定位必须排在它后面
    const taskStatus = baseInfo.value.status;
    if (taskStatus === 'CREATED' || taskStatus === 'READY') {
      taskFlowRef.value?.focusFirstNode('CREATED');
    } else if (taskStatus === 'RUNNING') {
      taskFlowRef.value?.focusFirstNode('RUNNING');
    }
  });

  // 交付结果页签消失时如果正停在它上面，页签栏会剩一片空白，要主动切走
  watch(showDeliverResult, () => {
    if (!showDeliverResult.value && activePanelId.value === 'deliver_result') {
      activePanelId.value = 'task_flow';
    }
  });

  // 进来先把搜索树切到最值得关注的状态。两个条件此前分成两个 watch，
  // 谁后跑谁生效，实际结果依赖注册顺序，这里合成一个把优先级写明。
  // 只在首次拿到流程数据时定一次：之后轮询带来的状态或待办变化再改筛选，
  // 会把用户自己选的那一档冲掉，画布也跟着跳走
  const stopInitTreeStatus = watch(
    [() => baseInfo.value.status, () => statusCount.value?.TODO],
    async ([status, todoCount]) => {
      if (!status) {
        return;
      }
      stopInitTreeStatus();

      const getTreeStatus = () => {
        if (status === 'FAILED') {
          return 'FAILED';
        }
        if (todoCount) {
          return 'TODO';
        }
        return status === 'RUNNING' ? 'RUNNING' : '';
      };

      const treeStatus = getTreeStatus();
      if (!treeStatus) {
        return;
      }
      await nextTick();
      taskFlowRef.value?.setTreeStatus(treeStatus);
    },
  );

  const handleRefresh = () => {
    fetchTaskflowDetails();
    operationRecordRef.value?.updateTableData();
  };

  const handleShowHostPreview = () => {
    showHostPreview.value = true;
  };

  const handleDeliverList = (list: AbstractItem[]) => {
    showDeliverResult.value = list.length > 0;
  };

  const handleShowRelatedTicketDetail = (event: Event) => {
    event.stopPropagation();
    event.preventDefault();
    showRelatedTicketDetail.value = true;
  };

  const handleCanvasReady = (data: { nodesCount: number }) => {
    if (data.nodesCount > 500) {
      requestInterval = 30000;
    } else {
      requestInterval = 10000;
    }
  };

  // useTimeoutPoll 的循环是「await fn() 之后才排下一次」，fn 一旦 reject，下一次就再也排不上，
  // 页面从此不再刷新。所以这里必须让返回值永远 resolve，并挡住上一次未返回时的重复请求
  let isFetchingTaskflowDetails = false;

  const fetchTaskflowDetails = () => {
    if (isFetchingTaskflowDetails) {
      return Promise.resolve();
    }
    isFetchingTaskflowDetails = true;

    return getTaskflowDetails(
      { rootId: rootId.value },
      {
        permission: 'page',
      },
    )
      .then((data) => {
        currentTaskflowDetail.value = data;
        // uid 缺失时 Number 会得到 NaN，透传下去子组件既不会发请求、又会被判成「无交付结果」
        ticketId.value = Number(data.flow_info.uid);
        if (showDeliverResult.value) {
          showDeliverResult.value = Number.isFinite(ticketId.value) && ticketId.value > 0;
        }

        if (['FINISHED', 'REVOKED'].includes(data.flow_info.status)) {
          pause();
        }
      })
      .catch(() => {
        // 失败不中断轮询，错误提示由 http 层统一处理
      })
      .finally(() => {
        isFetchingTaskflowDetails = false;
      });
  };

  const { pause } = useTimeoutPoll(fetchTaskflowDetails, () => requestInterval);

  onMounted(() => {
    hideAiBlueking();
    changeMode(AiBluekingModeEnum['LOG_ANALYSIS']);
    fetchTaskflowDetails();
  });

  onBeforeUnmount(() => {
    hideAiBlueking();
    changeMode(AiBluekingModeEnum['COMMON']);
    pause();
  });

  defineExpose({
    routerBack() {
      if (!route.query.from) {
        router.push({
          name: 'taskHistoryList',
        });
        return;
      }
      router.push({
        name: route.query.from as string,
      });
    },
  });
</script>
<style lang="less">
  .mission-detail-page {
    position: relative;
    display: flex;
    flex-direction: column;
    height: calc(100vh - 104px);

    .basic-info-main {
      position: absolute;
      top: -5px;
      z-index: 99;
      display: flex;
      width: 100%;
      min-height: 30px;
      padding: 0 52px 10px;
      font-size: 12px;
      color: #979ba5;
      background: #fff;
      box-shadow: 0 3px 4px 0 #0000000a;
      align-items: center;

      .item {
        display: flex;
        margin-right: 20px;

        .content {
          max-width: 200px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
      }
    }

    .detail-tab-main {
      flex: 1;
      margin: 45px 24px 16px;

      .bk-tab-content {
        max-height: calc(100vh - 200px);
        padding: 16px 0;
      }
    }
  }
</style>
