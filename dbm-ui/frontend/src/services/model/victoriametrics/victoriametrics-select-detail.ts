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

import ClusterEntryDetailModel from '@services/model/cluster-entry/cluster-entry-details';

import VictoriametricsSelectModel from './victoriametrics-select';

export default class VictoriametricsSelectDetail extends VictoriametricsSelectModel {
  cluster_entry_details: ClusterEntryDetailModel[];
  storage_clusters: {
    access_mode: string;
    bound_at: string | null;
    cluster_alias: string;
    cluster_name: string;
    id: number;
    immute_domain: string;
    k8s_cluster_name: string;
    storage_nodes: string[];
    vmstorage_replicas: number | null;
  }[];
  storage_nodes: string[];

  constructor(payload = {} as VictoriametricsSelectDetail) {
    super(payload);
    this.cluster_entry_details = payload.cluster_entry_details.map((item) => new ClusterEntryDetailModel(item));
    this.storage_clusters = payload.storage_clusters || [];
    this.storage_nodes = payload.storage_nodes || [];
  }
}
