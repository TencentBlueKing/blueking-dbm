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

import TendbhaModel from '@services/model/mysql/tendbha';
import TendbhaDetailModel from '@services/model/mysql/tendbha-detail';
import TendbhaInstanceModel from '@services/model/mysql/tendbha-instance';
import TendbhaMachineModel from '@services/model/mysql/tendbha-machine';
import type { ListBase, ResourceTopo } from '@services/types';

import http from '../http';

const getRootPath = () => `/apis/mysql/bizs/${window.PROJECT_CONFIG.BIZ_ID}/tendbha_resources`;

/**
 * 查询资源列表
 */
export function getTendbhaList(params: {
  bk_biz_id?: number;
  cluster_ids?: string;
  dbType?: string;
  domain?: string;
  exact_domain?: string;
  id?: string;
  limit?: number;
  master_domain?: string;
  offset?: number;
  slave_domain?: string;
  type?: string;
}) {
  return http.get<ListBase<TendbhaModel[]>>(`${getRootPath()}/`, params).then((data) => ({
    ...data,
    results: data.results.map(
      (item) =>
        new TendbhaModel(
          Object.assign(item, {
            permission: Object.assign({}, item.permission, data.permission),
          }),
        ),
    ),
  }));
}

/**
 * 查询资源列表
 */
export function getTendbhaFlatList(params: {
  bk_biz_id?: number;
  cluster_ids?: number[] | number;
  dbType?: string;
  domain?: string;
  exact_domain?: string;
  id?: string;
  limit?: number;
  master_domain?: string;
  offset?: number;
  slave_domain?: string;
  type?: string;
}) {
  return http.get<ListBase<TendbhaModel[]>>(`${getRootPath()}/`, params).then((data) =>
    data.results.map(
      (item) =>
        new TendbhaModel(
          Object.assign(item, {
            permission: Object.assign({}, item.permission, data.permission),
          }),
        ),
    ),
  );
}

export function getTendbhaSalveList(params: {
  bk_biz_id?: number;
  cluster_ids?: number[] | number;
  dbType?: string;
  domain?: string;
  limit?: number;
  master_domain?: string;
  offset?: number;
  slave_domain?: string;
  type?: string;
}) {
  return http.get<ListBase<TendbhaModel[]>>(`${getRootPath()}/`, params).then((data) => ({
    ...data,
    results: data.results.map(
      (item) =>
        new TendbhaModel(
          Object.assign(item, {
            master_domain: item.slave_domain,
            permission: Object.assign({}, item.permission, data.permission),
          }),
        ),
    ),
  }));
}

/**
 * 根据业务 ID 查询资源列表
 */
export function getTendbhaListByBizId(params: {
  bk_biz_id: number;
  cluster_ids?: number[] | number;
  limit?: number;
  offset?: number;
}) {
  return http
    .get<ListBase<TendbhaModel[]>>(`/apis/mysql/bizs/${params.bk_biz_id}/tendbha_resources/`, params)
    .then((data) => ({
      ...data,
      results: data.results.map((item: TendbhaModel) => new TendbhaModel(item)),
    }));
}

/**
 * 查询表格信息
 */
export function getTendbhaTableFields() {
  return http.get<
    {
      key: string;
      name: string;
    }[]
  >(`${getRootPath()}/get_table_fields/`);
}

/**
 * 获取集群实例列表
 */
export const getTendbhaInstanceList = function (params: {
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
  role_exclude?: string;
  status?: string;
}) {
  return http.get<ListBase<TendbhaInstanceModel[]>>(`${getRootPath()}/list_instances/`, params).then((data) => ({
    ...data,
    results: data.results.map((item) => new TendbhaInstanceModel(item)),
  }));
};

/**
 * 获取集群实例详情
 */
export function retrieveTendbhaInstance(params: {
  cluster_id?: number;
  dbType?: string;
  instance?: string;
  type?: string;
}) {
  return http
    .get<TendbhaInstanceModel>(`${getRootPath()}/retrieve_instance/`, params)
    .then((data) => new TendbhaInstanceModel(data));
}

/**
 * 获取集群详情
 */
export function getTendbhaDetail(params: { id: number }) {
  return http.get<TendbhaDetailModel>(`${getRootPath()}/${params.id}/`).then((data) => new TendbhaDetailModel(data));
}

/**
 * 获取集群拓扑
 */
export function getTendbhaTopoGraph(params: { cluster_id: number }) {
  return http.get<ResourceTopo>(`${getRootPath()}/${params.cluster_id}/get_topo_graph/`);
}

/**
 * 导出集群数据为 excel 文件
 */
export function exportTendbhaClusterToExcel(params: { cluster_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_cluster/`, params, { responseType: 'blob' });
}

/**
 * 导出实例数据为 excel 文件
 */
export function exportTendbhaInstanceToExcel(params: { instance_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_instance/`, params, { responseType: 'blob' });
}

/**
 * 查询主机列表
 */
export function getTendbhaMachineList(params: {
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
  return http.get<ListBase<TendbhaMachineModel[]>>(`${getRootPath()}/list_machines/`, params).then((data) => ({
    ...data,
    results: data.results.map((item) => new TendbhaMachineModel(item)),
  }));
}
