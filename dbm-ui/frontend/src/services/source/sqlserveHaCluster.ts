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

import SqlServerHaModel from '@services/model/sqlserver/sqlserver-ha';
import SqlServerHaClusterDetailModel from '@services/model/sqlserver/sqlserver-ha-detail';
import SqlServerHaInstanceModel from '@services/model/sqlserver/sqlserver-ha-instance';
import SqlserverMachineModel from '@services/model/sqlserver/sqlserver-machine';
import type { ListBase, ResourceTopo } from '@services/types';

import http from '../http';

const getRootPath = () => `/apis/sqlserver/bizs/${window.PROJECT_CONFIG.BIZ_ID}/sqlserver_ha_resources`;

/**
 * 获取集群列表
 */
export function getHaClusterList(params: {
  cluster_ids?: string;
  creator?: string;
  domain?: string;
  id?: number;
  ip?: string;
  limit?: number;
  name?: string;
  offset?: number;
  sys_mode?: 'mirrorin' | 'always_on';
}) {
  return http.get<ListBase<SqlServerHaModel[]>>(`${getRootPath()}/`, params).then((data) => ({
    ...data,
    results: data.results.map(
      (item) => new SqlServerHaModel(Object.assign({}, item, Object.assign({}, item.permission, data.permission))),
    ),
  }));
}

/**
 * 获取完整的集群列表
 */
export function getHaClusterWholeList() {
  return http
    .get<ListBase<SqlServerHaModel[]>>(`${getRootPath()}/`, {
      limit: -1,
      offset: 0,
    })
    .then((data) =>
      data.results.map(
        (item) => new SqlServerHaModel(Object.assign({}, item, Object.assign({}, item.permission, data.permission))),
      ),
    );
}

/**
 * 获取集群详情
 */
export function getHaClusterDetail(params: { id: number }) {
  return http
    .get<SqlServerHaClusterDetailModel>(`${getRootPath()}/${params.id}/`)
    .then((data) => new SqlServerHaClusterDetailModel(data));
}

/**
 * 获取集群拓扑
 */
export function getHaClusterTopoGraph(params: { cluster_id: number }) {
  return http.get<ResourceTopo>(`${getRootPath()}/${params.cluster_id}/get_topo_graph/`);
}

/**
 * 导出集群数据为 excel 文件
 */
export function exportSqlServerHaClusterToExcel(params: { bk_host_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_cluster/`, params, { responseType: 'blob' });
}

/**
 * 导出实例数据为 excel 文件
 */
export function exportSqlServerHaInstanceToExcel(params: { instance_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_instance/`, params, { responseType: 'blob' });
}

/**
 * 获取集群实例列表
 */
export function getSqlServerInstanceList(params: {
  cluster_id?: number;
  cluster_type?: string;
  domain?: string;
  extra?: number;
  instance_address?: string;
  ip?: string;
  limit?: number;
  offset?: number;
  port?: number;
  role?: string;
  status?: string;
}) {
  return http.get<ListBase<SqlServerHaInstanceModel[]>>(`${getRootPath()}/list_instances/`, params).then((data) => ({
    ...data,
    results: data.results.map((item) => new SqlServerHaInstanceModel(item)),
  }));
}

/**
 * 获取集群实例详情
 */
export function retrieveSqlserverHaInstance(params: {
  cluster_id?: number;
  dbType: string;
  instance?: string;
  type?: string;
}) {
  return http
    .get<SqlServerHaInstanceModel>(`${getRootPath()}/retrieve_instance/`, params)
    .then((res) => new SqlServerHaInstanceModel(res));
}

/**
 * 查询主机列表
 */
export function getMachineList(params: {
  bk_agent_id?: string;
  bk_cloud_id?: number;
  bk_cloud_region?: string;
  bk_cloud_zone?: string;
  bk_host_id?: number;
  bk_os_name?: string;
  creator?: string;
  instance_role?: string;
  ip?: string;
  limit?: number;
  machine_type?: string;
  offset?: number;
}) {
  return http.get<ListBase<SqlserverMachineModel[]>>(`${getRootPath()}/list_machines/`, params).then((data) => ({
    ...data,
    results: data.results.map((item) => new SqlserverMachineModel(item)),
  }));
}
