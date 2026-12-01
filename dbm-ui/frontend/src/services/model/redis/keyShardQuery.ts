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

export interface KeyShardQueryRow {
  domain: string;
  key: string;
  master: string;
  slave: string;
}

export default class KeyShardQuery {
  elapsed: number;
  failed_cluster_count: number;
  failed_clusters: string[];
  results: KeyShardQueryRow[];
  success_cluster_count: number;
  total: number;

  constructor(payload: KeyShardQuery) {
    this.elapsed = payload.elapsed;
    this.failed_cluster_count = payload.failed_cluster_count;
    this.failed_clusters = payload.failed_clusters;
    this.results = payload.results;
    this.success_cluster_count = payload.success_cluster_count;
    this.total = payload.total;
  }
}
