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

export interface ValuesExtract extends DetailBase {
  clusters: DetailClusters;
  rules: {
    black_regex: string;
    cluster_id: number;
    domain: string;
    key_count?: number;
    keys: string[];
    path: string;
    total_size?: string;
    white_regex: string;
  }[];
}
