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

import TaskFlowModel from '@services/model/taskflow/taskflow';
import type { ListBase } from '@services/types';

import http, { type IRequestPayload } from '../http';
import type { FlowItemTodo } from '../types/ticket';

const path = '/apis/taskflow';

/**
 * 任务流程节点类型
 * ServiceActivity 服务节点（可点击查看）
 * ConvergeGateway 汇聚网关
 * ParallelGateway 并行网关
 * SubProcess 子流程
 * EmptyStartEvent 开始节点
 * EmptyEndEvent 结束节点
 */
export enum FlowTypes {
  ConditionalParallelGateway = 'ConditionalParallelGateway',
  ConvergeGateway = 'ConvergeGateway',
  EmptyEndEvent = 'EmptyEndEvent',
  EmptyStartEvent = 'EmptyStartEvent',
  ParallelGateway = 'ParallelGateway',
  ServiceActivity = 'ServiceActivity',
  SubProcess = 'SubProcess',
}

/**
 * 查询任务列表
 */
export function getTaskflow(params: {
  bk_biz_id?: number;
  bk_biz_id__in?: string;
  created_at__gte?: string;
  created_at__lte?: string;
  limit: number;
  offset: number;
  root_id?: string;
  root_id__in?: string;
  status?: string;
  status__in?: string;
  ticket_type?: string;
  ticket_type__in?: string;
  uid?: number;
  uid__in?: string;
}) {
  return http.get<ListBase<TaskFlowModel[]>>(`${path}/`, params).then((res) => ({
    ...res,
    results: res.results.map((item) => new TaskFlowModel(item)),
  }));
}

/**
 * 指定目录下载（返回下载链接）
 */
export function getRedisFileUrls(params: { paths: string[]; root_id: string }) {
  return http.post<Record<string, string>>(`${path}/redis/download_dirs/`, params);
}

/**
 * 结果文件列表
 */
export function getKeyFiles(params: { rootId: string }) {
  return http.get<
    {
      cluster_alias: string;
      cluster_id: number;
      created_time: string;
      domain: string;
      files: {
        created_time: string;
        full_path: string;
        md5: string;
        name: string;
        size: string;
      }[];
      key_count: number | null;
      name: string;
      path: string;
      size: number;
      size_display: string;
    }[]
  >(`${path}/redis/${params.rootId}/key_files/`);
}

/**
 * 任务流程数据
 */
interface FlowsDetail {
  activities: {
    [key: string]: {
      component?: {
        code: string;
      };
      created_at?: number;
      error_ignorable?: boolean;
      hosts: string[];
      id: string;
      incoming: string[];
      name?: string;
      optional: boolean;
      outgoing: string | string[];
      pipeline?: FlowsDetail;
      retry: number;
      retryable: boolean;
      skip: boolean;
      skippable: boolean;
      started_at: number;
      status: 'FINISHED' | 'RUNNING' | 'FAILED' | 'READY' | 'CREATED' | 'SKIPPED' | 'REVOKED';
      timeout?: number;
      type: keyof typeof FlowTypes;
      updated_at: number;
    };
  };
  data: {
    outputs: any[];
    pre_render_keys: any[];
  };
  end_event: {
    error_ignorable?: boolean;
    id: string;
    incoming: string[];
    name?: string;
    outgoing: string | string[];
    type: keyof typeof FlowTypes;
  };
  flow_info: {
    bk_biz_id: number;
    bk_biz_name: string;
    bk_host_ids: number[];
    cost_time: number;
    created_at: string;
    created_by: string;
    flow_alias: string;
    root_id: string;
    status: string;
    ticket_type: string;
    ticket_type_display: string;
    uid: string;
    updated_at: string;
  };
  flows: {
    [key: string]: {
      id: string;
      is_default: boolean;
      source: string;
      target: string;
    };
  };
  gateways: { [key: string]: FlowsDetail['end_event'] };
  id: string;
  start_event: FlowsDetail['end_event'];
  todos?: FlowItemTodo[];
}

/**
 * 任务详情
 */
export function getTaskflowDetails(params: { rootId: string }, payload = {} as IRequestPayload) {
  return http.get<FlowsDetail>(`${path}/${params.rootId}/`, {}, payload);
}

/**
 * 节点版本列表
 */
export function getRetryNodeHistories(params: { node_id: string; root_id: string }) {
  return http.get<
    {
      cost_time: number;
      started_time: string;
      version: string;
    }[]
  >(`${path}/${params.root_id}/node_histories/`, params);
}

/**
 * 节点日志
 */
export function getNodeLog(params: { labels?: string; node_id: string; root_id: string; version_id: string }) {
  return http.get<{
    result: {
      levelname: string;
      message: string;
      timestamp: number;
    }[];
    too_large: boolean;
  }>(`${path}/${params.root_id}/node_log/`, params);
}

/**
 * 节点日志 v2：日志过大时返回前 100 行 + 省略标记 + 最新部分，完整内容走下载
 * 执行中返回 cursor/running，回传 cursor 可增量获取最新日志
 */
export function getNodeLogV2(params: {
  cursor?: string;
  labels?: string;
  node_id: string;
  root_id: string;
  version_id: string;
}) {
  return http.get<{
    cursor: string;
    result: {
      ignore_line?: boolean;
      levelname: string;
      message: string;
      timestamp: number;
    }[];
    running: boolean;
    too_large: boolean;
  }>(`${path}/${params.root_id}/node_log_v2/`, params);
}

/**
 * 重试节点
 */
export function retryTaskflowNode(params: { is_force?: boolean; node_id: string; remark?: string; root_id: string }) {
  return http.post<{ node_id: string }>(`${path}/${params.root_id}/retry_node/`, params);
}

/**
 * 撤销流程
 */
export function revokePipeline(params: { rootId: string }) {
  return http.post(`${path}/${params.rootId}/revoke_pipeline/`);
}

/**
 * 跳过节点
 */
export function skipTaskflowNode(params: { is_force?: boolean; node_id: string; remark?: string; root_id: string }) {
  return http.post<{ node_id: string }>(`${path}/${params.root_id}/skip_node/`, params);
}

/**
 * 强制失败节点
 */
export function forceFailflowNode(params: { node_id: string; root_id: string }) {
  return http.post<{ node_id: string }>(`${path}/${params.root_id}/force_fail_node/`, params);
}

/**
 * 批量重试
 */
export function batchRetryNodes(params: { is_force?: boolean; nodes?: string[]; remark?: string; root_id: string }) {
  return http.post<{ id: number }[]>(`${path}/${params.root_id}/batch_retry_nodes/`, params);
}

/**
 * 批量跳过节点
 */
export function batchSkipTaskflowNode(params: {
  is_force?: boolean;
  nodes?: string[];
  remark?: string;
  root_id: string;
}) {
  return http.post<{ id: number }[]>(`${path}/${params.root_id}/batch_skip_nodes/`, params);
}

/**
 * 批量强制失败节点
 */
export function batchForceFailTaskflowNode(params: { nodes?: string[]; root_id: string }) {
  return http.post<{ id: number }[]>(`${path}/${params.root_id}/batch_force_fail_nodes/`, params);
}

/**
 * 获取节点运行时数据
 */
export function getNodeExecutionData(params: { node_id: string; root_id: string }) {
  return http.get<{
    inputs: Record<string, any>;
    outputs: Record<string, any>;
  }>(`${path}/${params.root_id}/node_execution_data/`, params);
}

/**
 * 获取节点操作记录
 */
export function getNodeOperateRecord(params: { node_id?: string; root_id: string }) {
  return http
    .get<
      {
        id: number;
        node_id: string;
        node_name: string;
        operate_date: string;
        operate_type: string;
        operator: string;
        remark: string;
        root_id: string;
        version_id: string;
      }[]
    >(`${path}/${params.root_id}/node_operate_records/`, params)
    .then((data) =>
      Object.assign(
        {},
        {
          count: data.length,
          results: data,
        },
      ),
    );
}

export const getSpecificNodes = (params: { root_id: string; status: string }) => {
  return http.post<
    {
      node_id: string;
      node_name: string;
      version_id: string;
    }[]
  >(`${path}/get_specific_nodes/`, params);
};
