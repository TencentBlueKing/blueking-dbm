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
    class="dba-toolbox-result-success-page"
    :loading="isLoading">
    <div style="font-size: 64px; color: #2dcb56">
      <DbIcon type="check-circle-fill" />
    </div>
    <div style="margin-top: 36px; font-size: 24px; line-height: 32px; color: #313238">
      {{ t('xx任务提交成功', { name: targetRoute.meta.navName }) }}
    </div>
    <div style="margin-top: 16px; font-size: 14px; line-height: 22px; color: #63656e">
      <I18nT
        keypath="已按业务生成n个单据_您可点击单号查看详情"
        tag="span">
        <span class="number-style">{{ taskCount }}</span>
      </I18nT>
    </div>
    <div class="operation-steps">
      <div
        v-for="(item, index) in renderSteps"
        :key="index"
        class="step-item">
        <div class="step-status">
          <div
            :class="[
              index === currentIndex ? 'status-loading' : 'status-dot',
              {
                'status-dot--success': index < currentIndex,
              },
            ]" />
        </div>
        <div>{{ item.name }}</div>
      </div>
    </div>
    <div class="action">
      <BkButton
        class="ml-8"
        theme="primary"
        @click="handleStepChange">
        {{ t('再次提单') }}
      </BkButton>
    </div>
    <!-- 全部单据查完再展示：查询途中失败数还会变化，提前给出的条数不准 -->
    <div
      v-if="failedIds.length > 0 && !isLoading"
      class="fetch-failed-alert">
      <DbIcon
        class="fetch-failed-alert-icon"
        type="exclamation-fill" />
      <span>
        <I18nT
          keypath="n_条单据信息获取失败_未在下方表格中展示"
          tag="span">
          <span class="fetch-failed-alert-count">{{ failedIds.length }}</span>
        </I18nT>
      </span>
      <BkButton
        class="ml-16"
        text
        theme="primary"
        @click="handleRetry">
        {{ t('重试') }}
      </BkButton>
    </div>
    <PrimaryTable
      class="result-table"
      :data="tableData"
      :loading="isLoading"
      row-key="id">
      <TableColumn
        col-key="id"
        :title="t('单号')"
        :width="250">
        <template #default="{ row: rowData }: { row: RowData }">
          <BkButton
            text
            theme="primary"
            @click="() => handleOpenBizTicket(rowData)">
            {{ rowData.id }}
          </BkButton>
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_biz_id"
        :title="t('业务')"
        :width="250">
        <template #default="{ row: rowData }: { row: RowData }">
          {{ getBizInfoById(rowData.bk_biz_id)?.name || '--' }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="related_object"
        :title="t('集群')">
        <template #default="{ row: rowData }: { row: RowData }">
          <div v-if="rowData.related_object?.objects?.length > 0">
            <p
              v-for="item in rowData.related_object.objects"
              :key="item">
              {{ item }}
            </p>
          </div>
          <span v-else>--</span>
        </template>
      </TableColumn>
    </PrimaryTable>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { computed } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getTickets } from '@services/source/ticket';

  import { useGlobalBizs } from '@stores';

  import { useTimeoutPoll } from '@vueuse/core';

  type RowData = ServiceReturnType<typeof getTickets>['results'][0];

  interface Props {
    steps?: Array<{ current?: boolean; name: string }>;
  }

  const props = withDefaults(defineProps<Props>(), {
    steps: () => [],
  });

  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const { getBizInfoById } = useGlobalBizs();

  const { ticketIds, ticketType } = route.params;

  const targetRoute = router.resolve({
    name: `DBA_${ticketType}` as string,
  });

  const tableData = ref<RowData[]>([]);
  /** 待查询的单据 id 队列 */
  const taskQueue = ref<number[]>([]);
  /** 单据总数，用于页面文案「已生成 n 个单据」 */
  const taskCount = ref(0);
  /** 已结束（成功或失败）的查询数，loading 只认它，避免某次请求失败后永久转圈 */
  const finishedCount = ref(0);
  /** 查询失败的单据 id，用于展示与重试 */
  const failedIds = ref<number[]>([]);
  const isLoading = computed(() => finishedCount.value < taskCount.value);

  const renderSteps = computed(() =>
    props.steps.length > 0
      ? props.steps
      : [{ name: t('单据审批') }, { name: t('xx执行', { name: targetRoute.meta.navName }) }, { name: t('任务完成') }],
  );

  const currentIndex = computed(() => {
    const index = _.findIndex(props.steps, (item) => Boolean(item.current));
    return Math.max(index, 0);
  });

  const markFailed = (id: number) => {
    if (!failedIds.value.includes(id)) {
      failedIds.value.push(id);
    }
  };

  // 必须用 runAsync：run 返回 void，await 它会立刻 resolve，既拿不到结果也等不到请求结束
  const { runAsync: queryTicketDetails } = useRequest(getTickets, {
    manual: true,
  });

  // 轮询：一次取一个单据，无论成功失败都要推进 finishedCount，否则 loading 会永久停在加载态
  const { pause, resume } = useTimeoutPoll(async () => {
    if (!taskQueue.value.length) {
      return;
    }
    const id = taskQueue.value.pop() as number;
    try {
      const data = await queryTicketDetails({ id });
      if (data.results.length > 0) {
        tableData.value.push(data.results[0]);
      } else {
        // 接口正常返回但没查到单据（例如无该业务权限）同样算失败，否则这张单会被静默吞掉
        markFailed(id);
      }
    } catch {
      markFailed(id);
    } finally {
      finishedCount.value += 1;
      if (finishedCount.value >= taskCount.value) {
        pause();
      }
    }
  }, 2000);

  /** 重新拉取失败的单据 */
  const handleRetry = () => {
    if (!failedIds.value.length) {
      return;
    }
    // 追加而不是替换：轮询中途重试时队列里还有未查的单据，整体替换会把它们丢掉，finishedCount 也就永远到不了 taskCount
    finishedCount.value -= failedIds.value.length;
    taskQueue.value = [...taskQueue.value, ...failedIds.value];
    failedIds.value = [];
    resume();
  };

  const handleStepChange = () => {
    router.push({
      name: `DBA_${ticketType}`,
    });
  };

  const handleOpenBizTicket = (rowData: RowData) => {
    const path = router
      .resolve({
        name: 'bizTicketManage',
        params: {
          ticketId: rowData.id,
        },
      })
      .href.replace(/^\/(\d+)/, `${rowData.bk_biz_id}`);

    window.open(`${window.location.origin}/${path}`, '_blank');
  };

  /** 单据 id 固定来自路由，无需跟随 renderSteps 变化重复执行，且必须与轮询声明解耦 */
  const initTaskQueue = () => {
    taskQueue.value = String(ticketIds || '')
      .split(',')
      .filter((item) => item !== '')
      .map((item) => Number(item));
    taskCount.value = taskQueue.value.length;
    resume();
  };

  initTaskQueue();
</script>
<style lang="less">
  .dba-toolbox-result-success-page {
    display: block;
    padding-top: 100px;
    text-align: center;

    .action {
      margin-top: 32px;
    }

    .operation-steps {
      display: flex;
      margin-top: 24px;
      margin-bottom: 32px;
      font-size: 14px;
      line-height: 22px;
      color: #63656e;
      justify-content: center;

      .step-item {
        padding: 0 22px;

        &:first-child {
          .step-status::before {
            content: none;
          }
        }

        &:last-child {
          .step-status::after {
            content: none;
          }
        }
      }

      .step-status {
        position: relative;
        display: flex;
        height: 14px;
        margin-bottom: 20px;
        justify-content: center;
        align-items: center;

        &::before,
        &::after {
          position: absolute;
          top: 50%;
          width: calc(50% + 22px);
          height: 1px;
          background: #d8d8d8;
          content: '';
        }

        &::before {
          right: 50%;
        }

        &::after {
          left: 50%;
        }
      }

      .status-loading,
      .status-dot {
        z-index: 1;
        background: #fff;

        &--success {
          background-color: rgb(45 203 86);
          border-color: rgb(45 203 86) !important;
        }
      }

      .status-loading {
        position: relative;
        display: flex;
        width: 13px;
        height: 13px;
        border: 2px solid #3a84ff;
        border-radius: 50%;
        align-items: center;
        justify-content: center;

        &::after {
          width: 5px;
          height: 5px;
          border: 1px solid #3a84ff;
          border-top-color: white;
          border-radius: 50%;
          content: '';
          opacity: 60%;
          animation: rotate-loading 1.5s linear infinite;
        }
      }

      .status-dot {
        width: 10px;
        height: 10px;
        border: 2px solid #d8d8d8;
        border-radius: 50%;
      }
    }

    .fetch-failed-alert {
      display: flex;
      padding: 10px 16px;
      margin: 36px 18% 0;
      font-size: 12px;
      line-height: 20px;
      color: #63656e;
      text-align: left;
      background: #fff1f0;
      border: 1px solid #fdd;
      border-radius: 2px;
      align-items: center;

      .fetch-failed-alert-icon {
        margin-right: 8px;
        font-size: 14px;
        color: #ea3636;
      }

      .fetch-failed-alert-count {
        font-weight: 700;
        color: #ea3636;
      }
    }

    .result-table {
      margin: 36px 18%;
    }

    .number-style {
      font-family: 'Microsoft YaHei', sans-serif;
      font-size: 14px;
      font-weight: 700;
      line-height: 22px;
      color: #3a84ff;
    }
  }
</style>
