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

import type { DetailBase, DetailClusters } from '../common';

/**
 * VictoriaMetrics 查询集群修改存储来源集群
 * before/after_storage_clusters 是提单时保存的来源集群快照
 */
export interface SelectModifyStorage extends DetailBase {
  after_storage_clusters?: {
    cluster_name: string;
    id: number;
  }[];
  before_storage_clusters?:
    | {
        cluster_name: string;
        id: number;
      }[]
    | null;
  cluster_id: number;
  clusters?: DetailClusters;
  storage_cluster_ids: number[];
}
