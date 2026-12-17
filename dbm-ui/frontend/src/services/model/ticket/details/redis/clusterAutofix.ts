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

import type { DetailBase, DetailClusters, DetailSpecs } from '../common';

/**
 * Redis 故障自愈
 */
export interface ClusterAutofix extends DetailBase {
  clusters: DetailClusters;
  infos: {
    bk_biz_id: number;
    bk_cloud_id: number;
    cluster_ids: number[];
    immediate_recycle: boolean;
    immute_domain: string;
    need_manual_confirm: boolean;
    proxy: HostNode[];
    redis_master?: HostNode[];
    redis_slave: HostNode[];
    resource_spec: Record<string, { count: number; spec_id: number }>;
    switch_role: 'proxy' | 'redis_master' | 'redis_slave';
  }[];
  ip_source: 'resource_pool';
  specs: DetailSpecs;
}

interface HostNode {
  bk_host_id: number;
  ip: string;
  spec_id: number;
}
