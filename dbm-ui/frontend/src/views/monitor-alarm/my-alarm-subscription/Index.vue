<template>
  <div class="my-alarm-subscription-page">
    <div class="top-operation-main">
      <div class="batch-operations">
        <BkButton
          v-bk-tooltips="{
            content: t('请先勾选集群'),
            disabled: !!selectedList.length,
          }"
          :disabled="!selectedList.length"
          @click="() => (isShowEditSubscription = true)">
          {{ t('批量设置订阅') }}
        </BkButton>
        <BkButton
          v-bk-tooltips="{
            content: t('请先勾选集群'),
            disabled: !!selectedList.length,
          }"
          :disabled="!selectedList.length"
          @click="() => (isShowDeleteSubscription = true)">
          {{ t('批量删除订阅') }}
        </BkButton>
      </div>
    </div>
    <div class="table-main">
      <div ref="tableWrapper">
        <PrimaryTable
          ref="table"
          class="alarm-subscription-table"
          :data="tableData"
          :ellipsis="false"
          :max-height="tableMaxHeight"
          resizable
          row-key="id"
          title-ellipsis
          @change="handleFilterChange">
          <TableColumn
            col-key="row-selection"
            fixed="left"
            resizable
            :width="60">
            <template #title>
              <div class="table-selection-head">
                <div
                  v-if="isWholeChecked"
                  class="db-table-whole-check"
                  @click="() => handleToggleWholeSelect(false)" />
                <template v-else>
                  <BkCheckbox
                    v-if="isCurrentPageAllSelected"
                    key="page"
                    label
                    model-value
                    @change="handleTogglePageSelect" />
                  <BkCheckbox
                    v-else
                    key="all"
                    @change="handleToggleWholeSelect" />
                </template>
                <BkPopover
                  :arrow="false"
                  click-content-auto-hide
                  placement="bottom-start"
                  theme="light my-alarm-subscription-table-select-menu"
                  trigger="click">
                  <DbIcon
                    class="select-menu-flag"
                    type="down-big" />
                  <template #content>
                    <div class="select-menu">
                      <div
                        class="select-menu-item"
                        :class="{ 'is-selected': isCurrentPageAllSelected }"
                        @click="() => handleTogglePageSelect(true)">
                        {{ t('本页全选') }}
                      </div>
                      <div
                        class="select-menu-item"
                        :class="{ 'is-selected': isWholeChecked }"
                        @click="() => handleToggleWholeSelect(true)">
                        {{ t('跨页全选') }}
                      </div>
                    </div>
                  </template>
                </BkPopover>
              </div>
            </template>
            <template #default="{ row }: { row: IRowData }">
              <BkCheckbox
                label
                :model-value="Boolean(rowSelectMemo[row.id])"
                @change="handleSelectionChange(row)" />
            </template>
          </TableColumn>
          <TableColumn
            col-key="id"
            resizable
            title="ID"
            :width="100">
            <template #default="{ row }: { row: IRowData }">
              {{ row.id }}
            </template>
          </TableColumn>
          <TableColumn
            col-key="master_domain"
            :title="t('域名')"
            :width="420">
            <template #default="{ row }: { row: IRowData }">
              <BkButton
                text
                theme="primary"
                @click="() => handleEditSubscription(row)">
                {{ row.master_domain }}
              </BkButton>
            </template>
          </TableColumn>
          <TableColumn
            col-key="db_type"
            :filter="tableFilter['db_type']"
            resizable
            :title="t('DB 类型')"
            :width="120">
            <template #default="{ row }: { row: IRowData }">
              {{ dbTypeNameMap[row.db_type] }}
            </template>
          </TableColumn>
          <TableColumn
            col-key="bk_biz_id"
            :filter="tableFilter['biz_id']"
            resizable
            :title="t('业务')"
            :width="150">
            <template #default="{ row }: { row: IRowData }">
              {{ bizIdMap.get(row.bk_biz_id)?.name || '--' }}
            </template>
          </TableColumn>
          <TableColumn
            col-key="conditions"
            resizable
            :title="t('指标')"
            :width="80">
            <template #default="{ row }: { row: IRowData }">
              <!-- <BkButton
                text
                theme="primary"
                @click="() => handleEditSubscription(row)">
                {{ metricsMap[row.cluster_type]?.list.length }}
              </BkButton> -->
              {{ metricsMap[row.cluster_type]?.list.length || 0 }}
            </template>
          </TableColumn>
          <TableColumn
            col-key="alert_severity"
            resizable
            :title="t('告警级别')"
            :width="320">
            <template #default="{ row }: { row: IRowData }">
              <AlertSeverityGroup
                v-model="row.alert_severity"
                v-bk-loading="{ loading: saveLoading }"
                class="alarm-level-column"
                @change="(data) => handleAlarmLevelChange(row, data)" />
            </template>
          </TableColumn>
          <TableColumn
            col-key="notice_ways"
            resizable
            :title="t('通知渠道')"
            :width="320">
            <template #default="{ row }: { row: IRowData }">
              <NoticeWaysGroup
                v-model="row.notice_ways"
                v-bk-loading="{ loading: saveLoading }"
                class="notify-channel-column"
                @change="(data) => handleNotifyChannelChange(row, data)" />
            </template>
          </TableColumn>
          <TableColumn
            col-key="row-operation"
            fixed="right"
            resizable
            :title="t('操作')"
            width="160">
            <template #default="{ row }: { row: IRowData }">
              <BkButton
                text
                theme="primary"
                @click="() => handleEditSubscription(row)">
                {{ t('编辑') }}
              </BkButton>
              <BkPopConfirm
                :content="t('删除订阅将停止发送告警通知并删除配置，如有需要可再次订阅。')"
                ext-cls="delete-subscription-pop-confirm"
                placement="bottom"
                :title="t('确认删除该告警订阅？')"
                trigger="click"
                :width="280"
                @confirm="() => handleConfirmDelete(row.id)">
                <BkButton
                  class="ml-12"
                  :loading="deleteLoading"
                  text
                  theme="primary">
                  {{ t('删除') }}
                </BkButton>
              </BkPopConfirm>
              <BkButton
                class="ml-12"
                text
                theme="primary"
                @click="() => handleGoClusterDetailPage(row)">
                {{ t('查看集群') }}
              </BkButton>
            </template>
          </TableColumn>
          <template #empty>
            <EmptyStatus
              :is-anomalies="false"
              :is-searching="false" />
          </template>
        </PrimaryTable>
        <div class="table-footer">
          <DbPagination
            v-bind="pagination"
            :layout="['total', 'limit', 'list']"
            :model-value="pagination.current"
            @change="handlePageValueChange"
            @limit-change="handlePageLimitChange">
            <template
              v-if="selectedList.length > 0"
              #limitAppend>
              <I18nT
                class="ml-8"
                keypath="已选择n条"
                scope="global"
                tag="span">
                <span class="number">{{ selectedList.length }}</span>
              </I18nT>
            </template>
          </DbPagination>
        </div>
      </div>
    </div>
  </div>
  <BatchEditSubscription
    v-model:is-show="isShowEditSubscription"
    :selected="selectedList"
    :show-update="false" />
  <BatchDeleteSubscription
    v-model:is-show="isShowDeleteSubscription"
    :selected="selectedList"
    :show-update="false"
    @success="() => (rowSelectMemo = {})" />
  <EditSingleSubscription
    v-model:is-show="isShowEditSingleSubscription"
    :data="currentRowData" />
</template>
<script setup lang="ts">
  import type { UnwrapRef } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';
  import { useRouter } from 'vue-router';

  import { deleteSubscribe, saveSubscribe } from '@services/source/monitorSubscribe';

  import { useAlarmSubscribe } from '@hooks';

  import { useGlobalBizs } from '@stores';

  import { DBTypeInfos } from '@common/const';

  import EmptyStatus from '@components/empty-status/EmptyStatus.vue';
  import type { TableChangeData, TableColumnFilter } from '@components/tdesign-ui/table';

  import BatchDeleteSubscription from '@views/db-manage/common/cluster-batch-delete-subscription/Index.vue';
  import AlertSeverityGroup from '@views/db-manage/common/cluster-batch-edit-subscription/components/content/components/AlertSeverityGroup.vue';
  import NoticeWaysGroup from '@views/db-manage/common/cluster-batch-edit-subscription/components/content/components/NoticeWaysGroup.vue';
  import BatchEditSubscription from '@views/db-manage/common/cluster-batch-edit-subscription/Index.vue';
  import { URL_CLUSTER_DETAIL_MEMO_KEY } from '@views/db-manage/common/cluster-details/constants';
  import { clusterTypeListPageMap } from '@views/db-manage/const/clusterTypeListPageMap';

  import { getOffset, messageSuccess } from '@utils';

  import EditSingleSubscription from './components/EditSingleSubscription.vue';

  export type IRowData = UnwrapRef<typeof subscribedDomainInfo>['dataList'][number];

  const { t } = useI18n();
  const router = useRouter();
  const { bizIdMap, bizs } = useGlobalBizs();
  const rootRef = useTemplateRef('tableWrapper');
  const { initSubscribedDomainInfo, metricsMap, subscribedDomainInfo } = useAlarmSubscribe();

  const tableMaxHeight = ref<number | 'auto'>('auto');
  const rowSelectMemo = ref<Record<number, IRowData>>({});
  const isShowEditSubscription = ref(false);
  const isShowDeleteSubscription = ref(false);
  const isShowEditSingleSubscription = ref(false);
  const currentRowData = ref<IRowData>();
  const tableData = ref<IRowData[]>([]);

  const pagination = reactive({
    count: 0,
    current: 1,
    limit: 20,
    limitList: [10, 20, 50, 100, 200, 500],
  });

  // 选中行的派生列表。原实现在 computed 里用 Object.assign 原地往行对象写 cluster_name，
  // 该字段没有任何消费方，却把写操作带进了 computed（行对象还是 useAlarmSubscribe 的共享数据），这里只取值
  const selectedList = computed(() => Object.values(rowSelectMemo.value));

  const tableFilter = computed<Record<string, TableColumnFilter>>(() => {
    const panelStyle = {
      maxHeight: '280px',
      overflowY: 'auto',
      padding: '10px',
      position: 'relative',
      width: '200px',
    };
    return {
      biz_id: {
        list: bizs.map((item) => ({
          label: item.name,
          value: item.bk_biz_id,
        })),
        showConfirmAndReset: true,
        style: panelStyle,
        type: 'single',
      },
      db_type: {
        list: Object.values(DBTypeInfos).map((item) => ({
          label: item.name,
          value: item.id,
        })),
        showConfirmAndReset: true,
        style: panelStyle,
        type: 'single',
      },
    };
  });

  const isOnlyOnePage = computed(() => Math.ceil(pagination.count / pagination.limit) < 2);

  let isPaginationChangeFetch = false;

  /** 当前生效的筛选条件，翻页与换每页条数都要沿用，不能因为翻页就回到未筛选的全量数据 */
  const filterValue = ref<Record<string, unknown>>({});

  /**
   * 当前生效的数据集：有筛选时是筛选结果，否则是全量。
   * 必须由 filterValue 与 dataList 派生：用普通变量缓存筛选结果时，在两个非空筛选值之间切换，computed 感知不到变化会返回旧结果。
   * 用字符串比较：表格筛选回传的值可能是字符串（如业务 ID '123'），与行数据的 number 严格相等恒为 false，整表变空
   */
  const activeTableData = computed(() => {
    const dataList = subscribedDomainInfo.value.dataList;
    const filterEntries = Object.entries(filterValue.value);
    if (!filterEntries.length) {
      return dataList;
    }
    return dataList.filter((item) =>
      filterEntries.every(([key, value]) => String((item as Record<string, unknown>)[key]) === String(value)),
    );
  });

  /** 本页是否全选必须由选中集合派生：手工维护的 ref 在翻页或单行勾选后会和实际勾选脱节 */
  const isCurrentPageAllSelected = computed(
    () => tableData.value.length > 0 && tableData.value.every((item) => Boolean(rowSelectMemo.value[item.id])),
  );

  /** 跨页全选同理：只有当前数据集里的行全部被选中才算全选 */
  const isWholeChecked = computed(() => {
    const totalList = activeTableData.value;
    return totalList.length > 0 && totalList.every((item) => Boolean(rowSelectMemo.value[item.id]));
  });

  const dbTypeNameMap = Object.values(DBTypeInfos).reduce<Record<string, string>>(
    (dataMap, item) => Object.assign(dataMap, { [item.id]: item.name }),
    {},
  );

  const { loading: saveLoading, run: runSaveSubscribe } = useRequest(saveSubscribe, {
    manual: true,
    onSuccess: () => {
      messageSuccess('保存成功');
      initSubscribedDomainInfo();
    },
  });

  const { loading: deleteLoading, run: runDeleteSubscribe } = useRequest(deleteSubscribe, {
    manual: true,
    onSuccess: () => {
      messageSuccess('删除成功');
      initSubscribedDomainInfo();
    },
  });

  // 清除全选
  const handleClearWholeSelect = () => {
    rowSelectMemo.value = {};
  };

  const refreshTableData = () => {
    if (!isPaginationChangeFetch) {
      handleClearWholeSelect();
    }

    isPaginationChangeFetch = false;
    const { current, limit } = pagination;
    const start = (current - 1) * limit;
    const totalList = activeTableData.value;
    tableData.value = totalList.slice(start, start + limit);
    // count 必须跟随当前生效的数据集：筛选后仍按全量赋值会让分页器显示错误的总数与页码
    pagination.count = totalList.length;
  };

  watch(
    () => subscribedDomainInfo.value.dataList,
    () => {
      refreshTableData();
    },
    {
      immediate: true,
    },
  );

  // 告警级别修改
  const handleAlarmLevelChange = (row: IRowData, data: number[]) => {
    const params = {
      alert_level: data,
      bk_biz_id: row.bk_biz_id,
      clusters: [
        {
          cluster_domain: row.master_domain,
          cluster_type: row.cluster_type,
        },
      ],
      notice_ways: row.notice_ways,
    };
    runSaveSubscribe(params);
  };

  // 通知渠道修改
  const handleNotifyChannelChange = (row: IRowData, data: string[]) => {
    const params = {
      alert_level: row.alert_severity,
      bk_biz_id: row.bk_biz_id,
      clusters: [
        {
          cluster_domain: row.master_domain,
          cluster_type: row.cluster_type,
        },
      ],
      notice_ways: data,
    };
    runSaveSubscribe(params);
  };

  // 确认删除
  const handleConfirmDelete = (id: number) => {
    runDeleteSubscribe({ ids: [id] });
  };

  const handleFilterChange = (payload: TableChangeData) => {
    pagination.current = 1;
    // 重置多选列时表格会给回空数组，必须剔除空值，否则「已清空筛选」会被当成筛选态把所有行过滤掉
    filterValue.value = Object.fromEntries(
      Object.entries(payload.filter || {}).filter(([, value]) => {
        const isEmptyArray = Array.isArray(value) && value.length === 0;
        return value !== '' && value !== null && value !== undefined && !isEmptyArray;
      }),
    );
    // 筛选结果由 activeTableData 派生，count 在 refreshTableData 里随之更新，避免 count 只按全量赋值
    refreshTableData();
  };

  // 切换当前页全选
  const handleTogglePageSelect = (checked: boolean) => {
    if (checked) {
      tableData.value.forEach((item) => {
        rowSelectMemo.value[item.id] = item;
      });
      return;
    }
    // 只取消当前页的勾选：之前用 rowSelectMemo = {} 会把其它页已选的行也一并清空
    tableData.value.forEach((item) => {
      delete rowSelectMemo.value[item.id];
    });
  };

  // 切换跨页全选（如果只有一页则直接本页全选）
  const handleToggleWholeSelect = (checked: boolean) => {
    if (checked && isOnlyOnePage.value) {
      handleTogglePageSelect(true);
      return;
    }
    if (checked) {
      // 必须只选当前生效集合：表头筛选生效时，若按未筛选的 dataList 全选，
      // 「批量删除订阅」会把筛选掉的集群一并删掉，而弹窗只显示条数、看不出多选了
      activeTableData.value.forEach((item) => {
        rowSelectMemo.value[item.id] = item;
      });
      return;
    }
    handleClearWholeSelect();
  };

  // 多选
  const handleSelectionChange = (data: IRowData) => {
    if (rowSelectMemo.value[data.id]) {
      delete rowSelectMemo.value[data.id];
    } else {
      rowSelectMemo.value[data.id] = data;
    }
  };

  // 切换每页条数
  const handlePageLimitChange = (pageLimit: number) => {
    pagination.limit = pageLimit;
    // 换 limit 后旧页码可能越界，先归 1 再取数
    pagination.current = 1;

    isPaginationChangeFetch = true;
    refreshTableData();
  };

  // 切换页码
  const handlePageValueChange = (pageValue: number) => {
    pagination.current = pageValue;

    isPaginationChangeFetch = true;
    refreshTableData();
  };

  // 编辑单个订阅
  const handleEditSubscription = (row: IRowData) => {
    currentRowData.value = row;
    isShowEditSingleSubscription.value = true;
  };

  // 新开tab跳转集群详情页
  const handleGoClusterDetailPage = (row: IRowData) => {
    const routeInfo = router.resolve({
      name: clusterTypeListPageMap[row.cluster_type],
      params: {
        clusterId: row.cluster_id,
      },
      query: {
        [URL_CLUSTER_DETAIL_MEMO_KEY]: 'info',
      },
    });
    const { href } = routeInfo;
    const targetPath = href.replace(/^\/[\d]+/, `/${row.bk_biz_id}`);
    window.open(targetPath);
  };

  onMounted(() => {
    const maxHeight = window.innerHeight - getOffset(rootRef.value as HTMLElement).top - 80;
    tableMaxHeight.value = maxHeight;
    pagination.limit = Math.floor((maxHeight - 85) / 40);
    for (let i = 0; i < pagination.limitList.length; i++) {
      if (pagination.limitList[i] > pagination.limit) {
        pagination.limitList.splice(i, 0, pagination.limit);
        break;
      }
    }
  });
</script>
<style lang="less">
  .my-alarm-subscription-page {
    padding: 16px;

    .top-operation-main {
      display: flex;
      justify-content: space-between;
      margin-bottom: 10px;

      .batch-operations {
        display: flex;
        gap: 8px;
      }
    }

    .table-main {
      .alarm-level-column {
        gap: 24px;

        .bk-checkbox {
          .bk-checkbox-label {
            width: auto;
          }
        }
      }

      .notify-channel-column {
        gap: 24px;

        .bk-checkbox {
          .bk-checkbox-label {
            width: auto;
          }
        }
      }

      .table-selection-head {
        position: relative;
        display: flex;
        align-items: center;
        padding-left: 8px;

        .db-table-whole-check {
          position: relative;
          display: inline-block;
          width: 16px;
          height: 16px;
          vertical-align: middle;
          cursor: pointer;
          background-color: #fff;
          border: 1px solid #3a84ff;
          border-radius: 2px;

          &::after {
            position: absolute;
            top: 1px;
            left: 4px;
            width: 4px;
            height: 8px;
            border: 2px solid #3a84ff;
            border-top: 0;
            border-left: 0;
            content: '';
            transform: rotate(45deg);
          }
        }

        .select-menu-flag {
          margin-left: 4px;
          font-size: 18px;
          color: #63656e;
        }
      }

      .table-footer {
        display: flex;
        height: 60px;
        padding: 0 16px;
        background: #fff;
        align-items: center;

        .dbm-pagination {
          width: 100%;

          & > .is-last {
            margin-left: auto;
          }
        }
      }
    }
  }

  [data-theme~='my-alarm-subscription-table-select-menu'] {
    padding: 0 !important;

    .select-menu {
      padding: 5px 0;

      .select-menu-item {
        padding: 0 10px;
        font-size: 12px;
        line-height: 26px;
        cursor: pointer;

        &:hover {
          color: #3a84ff;
          background-color: #eaf3ff;
        }

        &.is-selected {
          color: #3a84ff;
          background-color: #f4f6fa;
        }
      }
    }
  }

  .delete-subscription-pop-confirm {
    .bk-pop-confirm-footer {
      button {
        width: 64px;
      }
    }
  }
</style>
