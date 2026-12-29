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
import TendbsingleInstanceModel from '@services/model/mysql/tendbha-instance';
import TendbsingleModel from '@services/model/mysql/tendbsingle';
import TendbsingleDetailModel from '@services/model/mysql/tendbsingle-detail';
import TendbSingleMachineModel from '@services/model/mysql/tendbSingle-machine';
import type { ListBase, ResourceTopo } from '@services/types';

import http from '../http';

const getRootPath = () => `/apis/mysql/bizs/${window.PROJECT_CONFIG.BIZ_ID}/tendbsingle_resources`;

/**
 * 查询资源列表
 */
export function getTendbsingleList(params: {
  cluster_ids?: string;
  creator?: string;
  domain?: string;
  id?: string;
  ip?: string;
  limit?: number;
  name?: string;
  offset?: number;
}) {
  return http.get<ListBase<TendbsingleModel[]>>(`${getRootPath()}/`, params).then((data) => ({
    ...data,
    results: data.results.map(
      (item) =>
        new TendbsingleModel(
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
export function getTendbsingleFlatList(params: { cluster_ids?: number[] | number; limit?: number; offset?: number }) {
  return http.get<ListBase<TendbsingleModel[]>>(`${getRootPath()}/`, params).then((data) =>
    data.results.map(
      (item) =>
        new TendbsingleModel(
          Object.assign(item, {
            permission: Object.assign({}, item.permission, data.permission),
          }),
        ),
    ),
  );
}

/**
 * 根据业务 ID 查询资源列表
 */
export function getTendbsingleListByBizId(params: {
  bk_biz_id: number;
  cluster_ids?: number[] | number;
  limit?: number;
  offset?: number;
}) {
  return http.get<ListBase<TendbsingleModel[]>>(`/apis/mysql/bizs/${params.bk_biz_id}/tendbsingle_resources/`, params);
}

/**
 * 查询表格信息
 */
export function getTendbsingleTableFields() {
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
export function getTendbsingleInstanceList(params: {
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
  return http.get<ListBase<TendbsingleInstanceModel[]>>(`${getRootPath()}/list_instances/`, params).then((data) => ({
    ...data,
    results: data.results.map((item: TendbsingleInstanceModel) => new TendbsingleInstanceModel(item)),
  }));
}

/**
 * 获取集群实例详情
 */
export function retrieveTendbsingleInstance(params: {
  cluster_id?: number;
  dbType: string;
  instance?: string;
  type?: string;
}) {
  return http
    .get<TendbsingleInstanceModel>(`${getRootPath()}/retrieve_instance/`, params)
    .then((data) => new TendbsingleInstanceModel(data));
}

/**
 * 获取集群详情
 */
export function getTendbsingleDetail(params: { id: number }) {
  return http
    .get<TendbsingleDetailModel>(`${getRootPath()}/${params.id}/`)
    .then((data) => new TendbsingleDetailModel(data));
}

/**
 * 获取集群拓扑
 */
export function getTendbsingleTopoGraph(params: { cluster_id: number }) {
  return http.get<ResourceTopo>(`${getRootPath()}/${params.cluster_id}/get_topo_graph/`);
}

/**
 * 导出集群数据为 excel 文件
 */
export function exportTendbsingleClusterToExcel(params: { cluster_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_cluster/`, params, { responseType: 'blob' });
}

/**
 * 导出实例数据为 excel 文件
 */
export function exportTendbsingleInstanceToExcel(params: { instance_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_instance/`, params, { responseType: 'blob' });
}

/**
 * 查询主机列表
 */
export function getTendbSingleMachineList(params: {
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
  spider_role?: string;
}) {
  return http.get<ListBase<TendbSingleMachineModel[]>>(`${getRootPath()}/list_machines/`, params).then((data) => ({
    ...data,
    results: data.results.map((item) => new TendbSingleMachineModel(item)),
  }));
}
