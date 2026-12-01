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
import http from '@services/http';
import KeyShardQuery from '@services/model/redis/keyShardQuery';
import RedisModel from '@services/model/redis/redis';
import type { InstanceRelatedCluster, ListBase, MachineRelatedCluster, MachineSpecConfig } from '@services/types';

import type { ClusterTypes } from '@common/const';

const getRootPath = (bizId = window.PROJECT_CONFIG.BIZ_ID) => `/apis/redis/bizs/${bizId}/toolbox`;

// 只读定位 Key 的分片；所有集群的 redis_manage 权限由接口统一校验。
export function queryKeyShard(params: { rows: { domain: string; keys: string[] }[] }) {
  return http
    .post<KeyShardQuery>(`${getRootPath()}/redis_key_shard_query/`, params)
    .then((data) => new KeyShardQuery(data));
}

interface MachineInstancePairItem {
  bk_biz_id: number;
  bk_cloud_id: number;
  bk_host_id: number;
  bk_instance_id: number;
  cluster_type: ClusterTypes;
  instance: string;
  ip: string;
  is_stand_by: boolean;
  name: string;
  phase: string;
  port: number;
  related_clusters: (InstanceRelatedCluster | MachineRelatedCluster)[];
  spec_config: MachineSpecConfig;
  status: string;
}

/**
 * 根据cluster_id查询主从关系对
 */
export function queryMasterSlavePairs(params: { bk_biz_id?: number; cluster_id: number }) {
  return http.post<
    {
      master_ip: string;
      masters: MachineInstancePairItem;
      slave_ip: string;
      slaves: MachineInstancePairItem;
    }[]
  >(`${getRootPath(params.bk_biz_id)}/query_master_slave_pairs/`, params);
}

// 获取集群列表(重建从库)
export const listClustersCreateSlaveProxy = async (params: { bk_biz_id: number }) =>
  http
    .get<ListBase<RedisModel[]>>(`/apis/redis/bizs/${params.bk_biz_id}/redis_resources/`, params)
    .then((data) =>
      data.results
        .map((item) => new RedisModel(item))
        .filter((item) => item.redis_slave.filter((slave) => slave.status !== 'running').length > 0),
    );

/**
 * 版本管理 V2 可升级版本项
 */
export interface RedisUpgradeVersionItem {
  db_version_id: number;
  full_version: string;
  is_current: boolean;
  phase: string;
  recommend: boolean;
  series_name: string;
  version_name: string;
}

interface GetClusterVersionsParams {
  cluster_id?: number;
  cluster_type?: string;
  node_type: string;
  type: string;
}

/**
 * 查询集群版本信息
 * type=online：返回当前运行版本字符串数组
 * type=update：返回版本管理 V2 可升级候选列表
 */
export function getClusterVersions(params: { type: 'online' } & GetClusterVersionsParams): Promise<string[]>;
export function getClusterVersions(
  params: { type: 'update' } & GetClusterVersionsParams,
): Promise<RedisUpgradeVersionItem[]>;
export function getClusterVersions(params: GetClusterVersionsParams) {
  return http.get<string[] | RedisUpgradeVersionItem[]>(`${getRootPath()}/get_cluster_versions/`, params);
}

interface GetClusterVersionsByIpParams extends GetClusterVersionsParams {
  ip: string;
}

/**
 * 查询主机版本信息
 * type=online：返回当前运行版本字符串数组
 * type=update：返回版本管理 V2 可升级候选列表（按该 IP 当前运行版本过滤）
 */
export function getClusterVersionsByIp(params: { type: 'online' } & GetClusterVersionsByIpParams): Promise<string[]>;
export function getClusterVersionsByIp(
  params: { type: 'update' } & GetClusterVersionsByIpParams,
): Promise<RedisUpgradeVersionItem[]>;
export function getClusterVersionsByIp(params: GetClusterVersionsByIpParams) {
  return http.get<string[] | RedisUpgradeVersionItem[]>(`${getRootPath()}/get_cluster_version_by_ip/`, params);
}

/**
 * 查询集群可更新大版本
 */
export function listClusterBigVersion(params: { bk_biz_id: number; cluster_id: number }) {
  return http.get<string[]>(`${getRootPath()}/list_cluster_big_version/`, params);
}

/**
 * 根据IP/实例查询关联对
 */
export function queryMachineInstancePair(params: {
  instances?: string[]; // IP:PORT
  machines?: string[]; // 0:127.0.0.1 云区域ID:IP
}) {
  return http.post<{
    instances?: Record<string, MachineInstancePairItem>;
    machines?: Record<
      string,
      {
        related_clusters: {
          bk_biz_id: number;
          bk_cloud_id: number;
          cluster_type: ClusterTypes;
          id: number;
          immute_domain: string;
          major_version: string;
          name: string;
          region: string;
        }[];
        related_instances: MachineInstancePairItem[];
        related_pair_instances: MachineInstancePairItem[];
      } & MachineInstancePairItem
    >;
  }>(`${getRootPath()}/query_machine_instance_pair/`, params);
}

/**
 * 通过集群查询同机关联集群
 */
export function findRelatedClustersByClusterIds(params: { cluster_ids: number[] }) {
  return http.post<
    Array<{
      cluster_id: number;
      cluster_info: RedisModel;
      related_clusters: Array<RedisModel>;
    }>
  >(`${getRootPath()}/find_related_clusters_by_cluster_ids/`, params);
}

/**
 * 通过集群查询同机关联集群
 */
export function getRedisClusterCapacityUpdateInfo(params: {
  cluster_id: number;
  new_machine_group_num: number;
  new_shards_num: number;
  new_spec_id: number;
  new_storage_version: string;
}) {
  return http.get<{
    capacity_update_type: string; // 原地变更(keep_current_machines)、替换变更(all_machines_replace)
    err_msg: string;
    old_machine_info: {
      bk_biz_id: number;
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
    }[];
    require_machine_group_num: number;
    require_spec_id: number;
  }>(`${getRootPath()}/get_cluster_capacity_update_info/`, params);
}

/**
 * 查询集群模块信息
 */
export function getRedisClusterModuleInfo(params: { cluster_id: number; version: string }) {
  return http.get<{
    results: Record<string, boolean>;
  }>(`${getRootPath()}/get_cluster_module_info/`, params);
}

/**
 * 执行集群来源指令
 */
export function executeClusterTcpCmd(params: { cluster_ids: number[] }) {
  return http.post<{
    job_instance_id: number;
    job_instance_name: string;
    step_instance_id: number;
  }>(`${getRootPath()}/execute_cluster_tcp_cmd/`, params);
}

/**
 * 查询集群来源结果
 */
export function getClusterNetTcpResult(params: { job_instance_id: number }) {
  return http.post<{
    data: {
      cluster_domain: string;
      error: string[];
      report: {
        all_connections: number;
        bak_operator: string;
        cluster_domain: string;
        establish: number;
        operator: string;
        remote_ip: string;
        topo?: string[];
      }[];
      success: string[];
    }[];
    finished: boolean;
  }>(`${getRootPath()}/get_cluster_net_tcp_result/`, params);
}

/**
 * 查询删除key速率
 */
export function getClusterDelKeyRate(params: { cluster_id: number }) {
  return http.get<{
    delete_rate: {
      default: number;
      rate_list: number[];
    };
  }>(`${getRootPath()}/get_cluster_del_key_rate/`, params);
}
