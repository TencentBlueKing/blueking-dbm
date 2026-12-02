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

import KubernetesComponentSpecModel from '@services/model/kubernetes/kubernetes-component-spec';
import KubernetesOperationLogModel from '@services/model/kubernetes/kubernetes-operation-log';
import SurrealdbSingleModel from '@services/model/surrealdb/surrealdb-single';
import SurrealdbSingleDetailModel from '@services/model/surrealdb/surrealdb-single-detail';
import SurrealdbSingleInstanceModel from '@services/model/surrealdb/surrealdb-single-instance';

import http from '../http';
import type { ListBase, ResourceTopo } from '../types';

const getRootPath = () =>
  `/apis/kubernetes/bizs/${window.PROJECT_CONFIG.BIZ_ID}/surrealdbsingle/surrealdbsingle_resources`;

export function getSurrealdbSingleList(params: {
  bk_biz_id: number;
  cluster_ids?: string;
  creator?: string;
  domain?: string;
  id?: number;
  ip?: string;
  limit: number;
  name?: string;
  offset: number;
  type: string;
}) {
  return http.get<ListBase<SurrealdbSingleModel[]>>(`${getRootPath()}/`, params).then((res) => ({
    ...res,
    results: res.results.map(
      (item) =>
        new SurrealdbSingleModel(
          Object.assign(item, {
            permission: Object.assign({}, item.permission, res.permission),
          }),
        ),
    ),
  }));
}

/**
 * 获取集群详情
 */
export function getSurrealdbSingleDetail(params: { id: number }) {
  return http
    .get<SurrealdbSingleDetailModel>(`${getRootPath()}/${params.id}/`)
    .then((res) => new SurrealdbSingleDetailModel(res));
}

/**
 * 获取集群实例列表
 */
export const getSurrealdbSingleInstanceList = function (params: {
  // 独占集群参数待后端就绪后放开
  // bkBizId?: number;
  cluster_name: string;
  /** 后端 list_instances 约定，保持 snake_case */
  component_name?: string;
  // isPublic?: boolean;
  k8s_cluster_name: string;
  limit?: number;
  namespace: string;
  node?: string;
  offset?: number;
  pod_name?: string;
  status?: string;
  // role: string;
}) {
  return http
    .get<ListBase<SurrealdbSingleInstanceModel[]>>(`${getRootPath()}/list_instances/`, params)
    .then((data) => ({
      ...data,
      results: data.results.map((item) => new SurrealdbSingleInstanceModel(item)),
    }));
};

/**
 * 获取集群实例详情
 */
export const retrieveSurrealdbSingleInstanceDetail = function (params: {
  // 独占集群参数待后端就绪后放开
  // bkBizId?: number;
  cluster_id: number;
  /** K8s 后端约定，保持 camelCase */
  clusterName: string;
  /** K8s 后端约定，保持 camelCase */
  componentName: string;
  // isPublic?: boolean;
  /** K8s 后端约定，保持 camelCase */
  k8sClusterName: string;
  namespace: string;
  podName: string;
}) {
  return http
    .get<SurrealdbSingleInstanceModel>(`${getRootPath()}/retrieve_instance/`, params)
    .then((res) => new SurrealdbSingleInstanceModel(res));
};

/**
 * 修改集群元数据（别名 / 标签）
 */
export function updateSurrealdbSingleClusterMeta(params: {
  bk_biz_id: number;
  // 独占集群参数待后端就绪后放开
  // bkBizId?: number;
  cluster_alias?: string;
  cluster_id: number;
  // isPublic?: boolean;
  tags?: Record<string, string>[];
}) {
  return http.post<Record<string, never>>(`${getRootPath()}/update_cluster_meta/`, params);
}

/**
 * 导出集群数据为 excel 文件
 */
export function exportSurrealdbSingleClusterToExcel(params: { cluster_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_cluster/`, params, { responseType: 'blob' });
}

/**
 * 导出实例数据为 excel 文件
 */
export function exportSurrealdbSingleInstanceToExcel(params: { instance_ids?: number[] }) {
  return http.post<string>(`${getRootPath()}/export_instance/`, params, { responseType: 'blob' });
}

/**
 * 获取集群拓扑
 * k8sClusterName 为 K8s 后端约定，保持 camelCase
 */
export function getSurrealdbSingleTopoGraph(params: { cluster_id: number; k8sClusterName: string; namespace: string }) {
  return http.get<ResourceTopo>(`${getRootPath()}/${params.cluster_id}/get_topo_graph/`, params);
}

/**
 * 获取集群操作日志接口
 * clusterName / k8sClusterName 为 K8s 后端约定，保持 camelCase
 */
export const getSurrealdbSingleOperationLog = function (params: {
  bk_biz_id: number;
  // 独占集群参数待后端就绪后放开
  // bkBizId?: number;
  clusterName: string;
  creator?: string;
  endTime?: string;
  // isPublic?: boolean;
  k8sClusterName: string;
  limit: number;
  nameSpace: string;
  offset: number;
  requestParams?: string;
  requestType?: string;
  startTime?: string;
}) {
  return http
    .get<ListBase<KubernetesOperationLogModel[]>>(`${getRootPath()}/get_operation_log/`, params)
    .then((data) => ({
      ...data,
      results: data.results.map((item) => new KubernetesOperationLogModel(item)),
    }));
};

/**
 * 获取集群操作日志接口
 * clusterName / k8sClusterName 为 K8s 后端约定，保持 camelCase
 */
export const getSurrealdbOperationLog = function (params: {
  clusterName: string;
  creator?: string;
  k8sClusterName: string;
  limit: number;
  namespace: string;
  offset: number;
  requestParams?: string;
  requestType?: string;
}) {
  return http
    .get<ListBase<KubernetesOperationLogModel[]>>(`${getRootPath()}/get_component_spec/`, params)
    .then((data) => ({
      ...data,
      results: data.results.map((item) => new KubernetesOperationLogModel(item)),
    }));
};

/**
 * 获取集群组件规格
 * clusterName / k8sClusterName 为 K8s 后端约定，保持 camelCase
 */
export const getSurrealdbSingleComponentSpec = function (params: {
  // 独占集群参数待后端就绪后放开
  // bkBizId?: number;
  clusterName: string;
  // isPublic?: boolean;
  k8sClusterName: string;
  namespace: string;
}) {
  return http
    .get<KubernetesComponentSpecModel>(`${getRootPath()}/get_component_spec/`, params)
    .then((res) => new KubernetesComponentSpecModel(res));
};
