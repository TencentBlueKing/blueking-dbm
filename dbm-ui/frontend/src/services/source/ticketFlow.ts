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

import FlowMode from '@services/model/ticket/flow';

import { messageError } from '@utils';

import { t } from '@locales/index';

import http, { type IRequestPayload } from '../http';

const path = '/apis/tickets';

// 单据层权限 / 状态类错误：不弹全局提示，交给调用方展示后端 message 并刷新单据
const TICKET_ACTION_ERROR_CODES = [8704017, 8704018];

const withTicketActionPayload = (payload: IRequestPayload = {}): IRequestPayload => ({
  ...payload,
  catchErrorCodes: [...TICKET_ACTION_ERROR_CODES, ...(payload.catchErrorCodes || [])],
});

/**
 * 单据操作错误处理：权限 / 状态类错误（已由请求层抑制全局提示）展示后端 message 并刷新单据状态与详情，
 * 按最新 allowed_actions 重渲染；其余 reject 不提示，继续 reject 让确认气泡保持打开
 */
export const handleTicketActionError = (emit: (event: string) => void) => (error: unknown) => {
  const body = error as { code?: number; message?: string } | undefined;
  if (TICKET_ACTION_ERROR_CODES.includes(Number(body?.code))) {
    messageError(body?.message || t('系统错误'));
    emit('refreshTicketStatus');
    emit('refreshTicketData');
  }
  return Promise.reject(error);
};

/**
 * 获取单据流程
 */
export function getTicketFlows<D = unknown>(params: { id: number }) {
  return http.get<FlowMode<D>[]>(`${path}/${params.id}/flows/`).then((data) => data.map((item) => new FlowMode(item)));
}

// 单据终止
export function revokeTicket(params: { remark?: string; ticket_ids: number[] }) {
  return http.post(`${path}/revoke_ticket/`, params, withTicketActionPayload());
}

// 单据流程终止
export function revokeFlow(params: { flow_id: number; id: number }) {
  return http.post(`${path}/${params.id}/revoke_flow/`, { flow_id: params.flow_id }, withTicketActionPayload());
}

// 单据流程重试
export function retryFlow(params: { flow_id: number; id: number }) {
  return http.post(`${path}/${params.id}/retry_flow/`, { flow_id: params.flow_id }, withTicketActionPayload());
}

export function processTodo(params: { action: string; id: number; params: Record<string, any>; todo_id: number }) {
  const realParams = { ...params } as { id?: number };
  delete realParams.id;

  return http.post(`${path}/${params.id}/process_todo/`, realParams, withTicketActionPayload());
}

// 获取单据数量
export function getTicketCount() {
  return http.get<{
    DONE: number;
    MY_APPROVE: number;
    pending: {
      APPROVE: number;
      CONFIRM_PENDING: number;
      FAILED: number;
      INNER_HELP: number;
      INNER_TODO: number;
      RESOURCE_REPLENISH: number;
      TIMER: 0;
      TODO: number;
    };
    SELF_MANAGE: number;
    TIMER: 0;
    to_help: {
      APPROVE: number;
      CONFIRM_PENDING: number;
      FAILED: number;
      INNER_HELP: number;
      INNER_TODO: number;
      RESOURCE_REPLENISH: number;
      TIMER: 0;
      TODO: number;
    };
  }>(`${path}/get_tickets_count/`);
}

// 批量处理单据的待办，versions 为各单据操作者所见的内容版本，后端据此拦截被他人改过的单据
export function batchProcessTicket(
  params: {
    action: 'APPROVE' | 'TERMINATE' | 'DELIVER' | 'SKIP' | 'CHANGE';
    params: { versions: Record<number, number | null> } & Record<string, any>;
    ticket_ids: number[];
  },
  payload = {} as IRequestPayload,
) {
  return http.post(`${path}/batch_process_ticket/`, params, withTicketActionPayload(payload));
}

// 批量待办处理，version 为操作者所见的单据内容版本
export function batchProcessTodo(
  params: {
    action: 'APPROVE' | 'TERMINATE' | 'SKIP' | 'CHANGE';
    operations: {
      params: { version: number | null } & Record<string, any>;
      todo_id: number;
    }[];
  },
  payload = {} as IRequestPayload,
) {
  return http.post(`${path}/batch_process_todo/`, params, withTicketActionPayload(payload));
}

// 获取单据关联任务流程信息
export function getInnerFlowInfo(params: { ticket_ids: string }) {
  return http.post<
    Record<
      number,
      {
        flow_alias: string;
        flow_id: number;
        pipeline_tree: boolean;
      }[]
    >
  >(`${path}/get_inner_flow_infos/`, params);
}

export function operateTimerFlow(params: {
  action: 'skip' | 'terminate' | 'change';
  flow_id: number;
  trigger_time?: string;
}) {
  return http.post(`${path}/operate_timer_flow/`, params, withTicketActionPayload());
}
