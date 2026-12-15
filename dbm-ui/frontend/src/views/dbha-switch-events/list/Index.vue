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
  <div class="dbha-events">
    <div class="dbha-events-operations">
      <BkButton
        theme="primary"
        @click="handleExport">
        {{ t('导出') }}
      </BkButton>
      <BkDatePicker
        v-model="filterDateRang"
        append-to-body
        clearable
        :placeholder="t('请选择')"
        style="width: 340px; margin-left: auto"
        type="datetimerange"
        @change="fetchTableData" />
    </div>
    <BkLoading :loading="isLoading">
      <PrimaryTable
        :bk-ui-settings="settings"
        :columns="columns"
        :data="tableData"
        :max-height="tableMaxHeight"
        row-key="uid"
        @bk-ui-settings-change="updateTableSettings">
        <template #empty>
          <EmptyStatus
            :is-anomalies="isAnomalies"
            :is-searching="false"
            @refresh="fetchTableData" />
        </template>
      </PrimaryTable>
    </BkLoading>
  </div>
  <DbSideslider
    v-model:is-show="logState.isShow"
    class="log-sideslider"
    quick-close
    render-directive="if"
    :show-footer="false"
    :width="960">
    <template #header>
      <div class="log-sideslider-header">
        <span
          v-overflow-tips
          class="text-overflow">
          {{ logState.title }}
        </span>
        <div class="infos">
          <template v-if="logState.data.result_info?.text">
            <DbTag
              class="mg-0"
              :theme="logState.data.result_info.theme">
              {{ logState.data.result_info.text }}
            </DbTag>
          </template>
          <span>
            {{ t('总耗时') }}:
            {{ logState.data.cost_time }}
          </span>
        </div>
      </div>
    </template>
    <SwtichEventDetatils
      :ip="logState.data.ip"
      :is-active="logState.isShow"
      :port="logState.data.port"
      :switch-version="logState.data.switch_version || ''"
      :uid="logState.data.uid" />
  </DbSideslider>
</template>

<script setup lang="tsx">
  import dayjs from 'dayjs';
  import type { PrimaryTableCol } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';

  import { getEventSwitchList } from '@services/source/dbha';

  import { useTableMaxHeight, useTableSettings } from '@hooks';

  import { clusterTypeInfos, ClusterTypes, UserPersonalSettings } from '@common/const';

  import DbStatus from '@components/db-status/index.vue';
  import EmptyStatus from '@components/empty-status/EmptyStatus.vue';

  import { exportExcelFile, getCostTimeDisplay, messageWarn, utcDisplayTime } from '@utils';

  import SwtichEventDetatils from './components/SwtichEventDetatils.vue';

  type EventSwtichItem = ServiceReturnType<typeof getEventSwitchList>[number];

  interface TableItem extends EventSwtichItem {
    cost_time: string;
    result_info: {
      text: string;
      theme?: 'success' | 'warning' | 'danger' | 'info';
    };
  }

  const router = useRouter();
  const { t } = useI18n();
  const tableMaxHeight = useTableMaxHeight(204);

  const isAnomalies = ref(false);
  const isLoading = ref(false);
  const filterDateRang = ref<[string, string]>([
    dayjs().subtract(6, 'day').startOf('day').format('YYYY-MM-DD HH:mm:ss'),
    dayjs().format('YYYY-MM-DD HH:mm:ss'),
  ]);

  const logState = reactive({
    data: {} as TableItem,
    isShow: false,
    title: '',
  });
  const tableData = shallowRef<TableItem[]>([]);

  const columns: PrimaryTableCol[] = [
    {
      colKey: 'bk_biz_name',
      fixed: 'left',
      minWidth: 100,
      title: t('业务'),
    },
    {
      cell: (_, { row }) => (
        <bk-button
          text
          theme='primary'
          onClick={() => handleToCluster(row as TableItem)}>
          {(row as TableItem).cluster}
        </bk-button>
      ),
      colKey: 'cluster',
      fixed: 'left',
      minWidth: 300,
      title: t('集群域名'),
    },
    {
      colKey: 'db_type',
      minWidth: 100,
      title: t('实例类型'),
    },
    {
      cell: (_, { row }) => row.db_role || '--',
      colKey: 'db_role',
      minWidth: 100,
      title: t('实例角色'),
    },
    {
      colKey: 'ip',
      minWidth: 100,
      title: t('故障IP'),
    },
    {
      colKey: 'port',
      minWidth: 100,
      title: t('故障Port'),
    },
    {
      cell: (_, { row }) => row.slave_ip || '--',
      colKey: 'slave_ip',
      minWidth: 150,
      title: t('新IP'),
    },
    {
      colKey: 'slave_port',
      minWidth: 150,
      title: t('新Port'),
    },
    {
      cell: (_, { row }) => utcDisplayTime(row.switch_start_time) || '--',
      colKey: 'switch_start_time',
      title: t('开始时间'),
      width: 250,
    },
    {
      cell: (_, { row }) => utcDisplayTime(row.switch_finished_time) || '--',
      colKey: 'switch_finished_time',
      title: t('结束时间'),
      width: 250,
    },
    {
      colKey: 'cost_time',
      minWidth: 150,
      title: t('耗时'),
    },
    {
      cell: (_, { row }) => {
        const data = row as TableItem;
        if (['failed', 'success'].includes(data.switch_result)) {
          return <DbStatus theme={data.result_info.theme}>{data.result_info.text}</DbStatus>;
        }

        return data.switch_result || '--';
      },
      colKey: 'switch_result',
      minWidth: 150,
      title: t('切换结果'),
    },
    {
      colKey: 'confirm_result',
      ellipsis: true,
      minWidth: 200,
      title: t('切换原因'),
    },
    {
      cell: (_, { row }) => (
        <bk-button
          text
          theme='primary'
          onClick={() => handleShowDetails(row as TableItem)}>
          {t('详情')}
        </bk-button>
      ),
      colKey: 'row-operation',
      fixed: 'right',
      title: t('操作'),
      width: 100,
    },
  ];

  // 设置用户个人表头信息
  const defaultSettings = {
    fields: columns
      .filter((item) => item.colKey && item.colKey !== 'row-operation')
      .map((item) => ({
        disabled: ['bk_biz_name', 'cluster', 'ip', 'port', 'slave_ip', 'slave_port'].includes(item.colKey as string),
        field: item.colKey as string,
        label: item.title as string,
      })),
  };
  const { settings, updateTableSettings } = useTableSettings(UserPersonalSettings.DBHA_SWITCH_EVENTS, defaultSettings);

  const fetchTableData = () => {
    isLoading.value = true;
    const timeArr = filterDateRang.value;
    getEventSwitchList(
      {
        app: window.PROJECT_CONFIG.BIZ_ID,
        switch_finished_time: timeArr[1] ? dayjs(timeArr[1]).format('YYYY-MM-DD HH:mm:ss') : '',
        switch_start_time: timeArr[0] ? dayjs(timeArr[0]).format('YYYY-MM-DD HH:mm:ss') : '',
      },
      {
        permission: 'page',
      },
    )
      .then((res) => {
        isAnomalies.value = false;
        tableData.value = res.map((item) => {
          let costTime = '--';
          if (item.switch_start_time && item.switch_finished_time) {
            const endTime = dayjs(item.switch_finished_time).valueOf();
            const startTime = dayjs(item.switch_start_time).valueOf();
            costTime = getCostTimeDisplay((endTime - startTime) / 1000);
          }

          const resultInfo = {
            text: item.switch_result,
            theme: 'warning',
          };
          if (['failed', 'success'].includes(item.switch_result)) {
            resultInfo.text = item.switch_result === 'success' ? t('切换成功') : t('切换失败');
            resultInfo.theme = item.switch_result === 'success' ? 'success' : 'danger';
          }

          return {
            ...item,
            cost_time: costTime,
            result_info: resultInfo,
          };
        }) as TableItem[];
        // 列表和导出共用开始时间倒序的数据，空值或无效时间排在末尾
        tableData.value.sort((a, b) => {
          const startTimeA = dayjs(a.switch_start_time).valueOf() || 0;
          const startTimeB = dayjs(b.switch_start_time).valueOf() || 0;
          return startTimeB - startTimeA;
        });
      })
      .catch(() => {
        tableData.value = [];
        isAnomalies.value = true;
      })
      .finally(() => {
        isLoading.value = false;
      });
  };
  fetchTableData();

  const handleExport = () => {
    // 导出未隐藏的列，checked 仅兼容没有 order 的更早旧数据
    const hiddenKeys = new Set(settings.value.hidden);
    const checkedKeys = settings.value.checked ? new Set(settings.value.checked) : undefined;
    const exportColumns = columns.filter(
      (item) =>
        item.colKey &&
        item.colKey !== 'row-operation' &&
        !hiddenKeys.has(item.colKey as string) &&
        (!checkedKeys || checkedKeys.has(item.colKey as string)),
    );
    const formatData = tableData.value.map((row) => {
      const record: Record<string, string> = {};
      exportColumns.forEach((col) => {
        const key = col.colKey as string;
        const title = col.title as string;
        let value: string;
        switch (key) {
          case 'db_role':
            value = row.db_role || '--';
            break;
          case 'slave_ip':
            value = row.slave_ip || '--';
            break;
          case 'switch_start_time':
            value = utcDisplayTime(row.switch_start_time) || '--';
            break;
          case 'switch_finished_time':
            value = utcDisplayTime(row.switch_finished_time) || '--';
            break;
          case 'switch_result':
            value = row.result_info?.text || row.switch_result || '--';
            break;
          default:
            value = String((row as unknown as Record<string, unknown>)[key] ?? '--');
        }
        record[title] = value;
      });
      return record;
    });
    const colsWidths = exportColumns.map(() => ({ width: 20 }));
    exportExcelFile(formatData, colsWidths, 'Sheet1', `dbha_switch_events_${dayjs().format('YYYYMMDDHHmmss')}.xlsx`);
  };

  const handleShowDetails = (data: TableItem) => {
    logState.isShow = true;
    logState.data = data;
    logState.title = data.cluster ? t('xx切换日志详情', { cluster: data.cluster }) : '';
  };

  const handleToCluster = (data: TableItem) => {
    // 集群已删除或不在当前 DB 元数据中时，后端返回 cluster_info 为 {}，给出提示而非静默不跳转
    if (!data.cluster_info?.id) {
      messageWarn(t('集群不存在'));
      return;
    }
    const { cluster_type: clusterType } = data.cluster_info;
    let routeName = '';
    if (clusterType === 'tendbsingle') {
      routeName = 'DatabaseTendbsingle';
    } else if (clusterType === 'tendbha') {
      routeName = 'DatabaseTendbha';
    } else if (['PredixyTendisplusCluster', 'TwemproxyRedisInstance'].includes(clusterType)) {
      routeName = 'RedisManage';
    } else if (clusterType === 'es') {
      routeName = 'EsManage';
    } else if (clusterType === 'hdfs') {
      routeName = 'HdfsManage';
    } else if (clusterType === 'kafka') {
      routeName = 'KafkaManage';
    } else if (clusterType === ClusterTypes.INFLUXDB) {
      // clusterTypeInfos 里 InfluxDB 登记的是详情路由（必填 instId），这里跳实例列表
      routeName = 'InfluxDBInstances';
    } else {
      // 其余架构按集群类型登记的列表路由跳转
      routeName = clusterTypeInfos[clusterType as ClusterTypes]?.listRouteName || '';
    }

    if (!routeName) {
      return;
    }

    router.push({
      name: routeName,
      query: {
        cluster_id: data.cluster_info.id,
      },
    });
  };
</script>

<style lang="less" scoped>
  .dbha-events {
    .dbha-events-operations {
      display: flex;
      margin-bottom: 16px;
    }
  }

  .log-sideslider {
    .log-sideslider-header {
      display: flex;
      align-items: center;
      overflow: hidden;

      .infos {
        display: flex;
        padding-right: 30px;
        padding-left: 8px;
        align-items: center;
        flex-shrink: 0;
      }
    }
  }
</style>
