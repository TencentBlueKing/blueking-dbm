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
import RedisDSTHistoryJobModel from '@services/model/redis/redis-dst-history-job';
import RedisDSTJobTaskModel from '@services/model/redis/redis-dst-job-task';

const getRootPath = () => `/apis/redis/bizs/${window.PROJECT_CONFIG.BIZ_ID}/dts`;

/**
 * 获取DTS历史任务以及其对应task cnt
 */
export function getRedisDTSHistoryJobs(params: {
  cluster_name?: string;
  end_time?: string;
  id?: number;
  limit?: number;
  offset?: number;
  start_time?: string;
}) {
  const { limit, offset = 0, ...rest } = params;
  // 后端按 page/page_size 分页，列表统一用 limit/offset，在 service 层完成转换
  const requestParams =
    limit === undefined
      ? rest
      : {
          ...rest,
          page: limit > 0 ? Math.floor(offset / limit) + 1 : 1,
          page_size: limit,
        };
  return http
    .post<{ jobs: RedisDSTHistoryJobModel[]; total_cnt: number }>(`${getRootPath()}/history_jobs/`, requestParams)
    .then((data) => ({
      count: data.total_cnt,
      results: data.jobs.map((item) => new RedisDSTHistoryJobModel(item)),
    }));
}

/**
 * dts job批量断开同步
 */
export function setJobDisconnectSync(params: { bill_id: number; dst_cluster: string; src_cluster: string }) {
  return http.post<unknown>(`${getRootPath()}/job_disconnect_sync/`, params);
}

/**
 * dts job 批量失败重试
 */
export function setJobTaskFailedRetry(params: { task_ids: number[] }) {
  return http.post<number[]>(`${getRootPath()}/job_task_failed_retry/`, params);
}

/**
 * 获取迁移任务task列表,失败的排在前面
 */
export function getRedisDTSJobTasks(params: { bill_id: number; dst_cluster: string; src_cluster: string }) {
  return http
    .post<RedisDSTJobTaskModel[]>(`${getRootPath()}/job_tasks/`, params)
    .then((arr) => arr.map((item) => new RedisDSTJobTaskModel(item)));
}

/**
 * dts 外部redis连接行测试
 */
export function testRedisConnection(params: {
  data_copy_type: string;
  infos: {
    dst_cluster: string;
    dst_cluster_password: string;
    src_cluster: string;
    src_cluster_password: string;
  }[];
}) {
  return http.post<boolean>(`${getRootPath()}/test_redis_connection/`, params);
}
