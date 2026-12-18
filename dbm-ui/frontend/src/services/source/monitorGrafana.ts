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

import type { ClusterTypes, DBTypes } from '@common/const';

import http, { type IRequestPayload } from '../http';

const path = '/apis/monitor/grafana';

/**
 * 获取监控警告管理地址
 */
export function getMonitorUrls(
  params: {
    cluster_id?: number;
    cluster_type: ClusterTypes;
    instance_id?: number;
  } & Record<string, any>,
  payload = {} as IRequestPayload,
) {
  return http.get<{
    urls: {
      id: string;
      url: string;
      view: string;
    }[];
  }>(`${path}/get_dashboard/`, params, payload);
}

/**
 * 查询业务仪表盘地址
 */
export function getBusinessDashboard(params: { bk_biz_id: number }) {
  return http.get<{
    url: string;
    urls: {
      db_type: DBTypes; // type 为 overview时，为空字符串
      type: 'business' | 'overview';
      url: string;
      view: string;
    }[];
  }>(`${path}/get_business_dashboard/`, params);
}
