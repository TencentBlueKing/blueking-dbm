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

import type { fetchList } from '@services/source/dbresourceResource';

export type SearchParams = Record<string, string>;

export const searchFields = [
  'hosts',
  'for_biz',
  'resource_type',
  'status',
  'idle_days',
  'bk_cloud_region',
  'bk_cloud_zone',
  'city',
  'subzone_ids',
  'spec_id',
  'device_class',
  'label_names',
  'cpu',
  'mem',
  'disk',
  'disk_type',
  'mount_point',
  'os_type',
  'os_names',
  'bk_cloud_ids',
  'agent_status',
] as const;

export const moreFields = [
  'label_names',
  'cpu',
  'mem',
  'disk',
  'disk_type',
  'mount_point',
  'os_type',
  'os_names',
  'bk_cloud_ids',
  'agent_status',
];

export const parseIps = (value: string) => [...new Set(value.split(/[,，;；|｜\s]+/).filter(Boolean))];

// URL 与旧收藏中的数组、数字统一转换；0 和单边区间不能被当成空值。
export const normalizeSearch = (value: Record<string, unknown>): SearchParams => {
  const source = { ...value };
  // URL 由列表请求参数写回，可用区落为 bk_cloud_zone_list[]；兼容旧收藏中的 bk_cloud_zone_list
  if (source.bk_cloud_zone === undefined) {
    const zoneList = source['bk_cloud_zone_list[]'] ?? source.bk_cloud_zone_list;
    if (zoneList !== undefined) {
      source.bk_cloud_zone = zoneList;
    }
  }
  const result: SearchParams = {};
  [...searchFields, 'spec_machine_type'].forEach((key) => {
    const item = source[key];
    if (item === undefined || item === null || item === '') {
      return;
    }
    const text = Array.isArray(item)
      ? item.map((part) => part ?? '').join(['cpu', 'disk', 'mem'].includes(key) ? '-' : ',')
      : String(item);
    const normalized = key === 'hosts' ? parseIps(text).join(',') : text;
    if (normalized && normalized !== '-' && !(key === 'city' && normalized === 'default')) {
      result[key] = normalized;
    }
  });
  if (!result.spec_id) {
    delete result.spec_machine_type;
  }
  return result;
};

// 规格类型、候选启用开关只影响编辑面板，不发送未获后端支持的查询参数。
export const toRequestParams = (value: SearchParams): ServiceParameters<typeof fetchList> => {
  const params = normalizeSearch(value);
  const forBiz = params.for_biz;
  const idleDays = ([30, 60, 90, 180] as const).find((days) => String(days) === params.idle_days);
  const cloudZone = params.bk_cloud_zone;
  delete params.for_biz;
  delete params.idle_days;
  delete params.spec_machine_type;
  delete params.bk_cloud_zone;
  return {
    ...params,
    ...(forBiz !== undefined ? { for_biz: Number(forBiz) } : {}),
    ...(idleDays !== undefined ? { idle_days: idleDays } : {}),
    ...(cloudZone ? { bk_cloud_zone_list: [cloudZone] } : {}),
  };
};
