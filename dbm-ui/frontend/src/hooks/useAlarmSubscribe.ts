/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
 */
import { getSubscribeList, getSubscribeMetrics } from '@services/source/monitorSubscribe';

import { clusterTypeInfos, ClusterTypes } from '@common/const';

/**
 * 告警订阅
 */

const metricsMap = ref<
  Record<
    string,
    {
      displayName: string;
      list: string[];
    }
  >
>({});
const subscribedDomainInfo = ref<{
  dataList: ServiceReturnType<typeof getSubscribeList>['results'];
  dataSet: Set<string>;
}>({
  dataList: [],
  dataSet: new Set(),
});
const isMetricsLoaded = ref(false);
const isMetricsLoading = ref(false);
let metricsLoadingCount = 0;

// 在途请求，settle 后释放
let metricsMapRequest: Promise<void> | null = null;
let subscribedDomainRequest: Promise<void> | null = null;

export const useAlarmSubscribe = (clusterTypes: ClusterTypes[] = []) => {
  const isClusterTypeAlarmSupported = computed(() =>
    clusterTypes.some((type) => metricsMap.value[type]?.list?.length > 0),
  );

  const loadMetricsMap = async () => {
    metricsLoadingCount += 1;
    isMetricsLoading.value = true;
    try {
      const clusterTypeNameMap = Object.values(clusterTypeInfos).reduce<Record<string, string>>(
        (dataMap, item) =>
          Object.assign(dataMap, {
            [item.id]: item.name,
          }),
        {},
      );
      const dataMap = await getSubscribeMetrics();
      metricsMap.value = Object.keys(clusterTypeNameMap).reduce<
        Record<string, { displayName: string; list: string[] }>
      >(
        (nextMap, key) =>
          Object.assign(nextMap, {
            [key]: {
              displayName: clusterTypeNameMap[key],
              list: dataMap[key]?.map((item) => item.name) || [],
            },
          }),
        {},
      );
    } finally {
      metricsLoadingCount -= 1;
      isMetricsLoading.value = metricsLoadingCount > 0;
      if (metricsLoadingCount === 0) {
        isMetricsLoaded.value = true;
      }
    }
  };

  const initMetricsMap = () => loadMetricsMap();

  // onMounted 专用：列表页每个单元格都会调用 useAlarmSubscribe，同一时刻只发一次请求
  const ensureMetricsMap = () => {
    if (!metricsMapRequest) {
      metricsMapRequest = loadMetricsMap().finally(() => {
        metricsMapRequest = null;
      });
    }
    return metricsMapRequest;
  };

  const loadSubscribedDomainInfo = async () => {
    const { results } = await getSubscribeList();
    // 整体替换而不是逐条写入 dataSet：订阅可能上千条，逐条 add 会触发上千次依赖更新
    subscribedDomainInfo.value = {
      dataList: results,
      dataSet: new Set(results.map((item) => item.master_domain)),
    };
  };

  // 外部显式刷新（新增、编辑、删除订阅后）每次都重新拉取，不复用进行中的请求
  const initSubscribedDomainInfo = () => loadSubscribedDomainInfo();

  // onMounted 专用：同一时刻只发一次请求
  const ensureSubscribedDomainInfo = () => {
    if (!subscribedDomainRequest) {
      subscribedDomainRequest = loadSubscribedDomainInfo().finally(() => {
        subscribedDomainRequest = null;
      });
    }
    return subscribedDomainRequest;
  };

  onMounted(() => {
    ensureMetricsMap();
    ensureSubscribedDomainInfo();
  });

  return {
    initMetricsMap,
    initSubscribedDomainInfo,
    isClusterTypeAlarmSupported,
    isMetricsLoaded,
    isMetricsLoading,
    metricsMap,
    subscribedDomainInfo,
  };
};
