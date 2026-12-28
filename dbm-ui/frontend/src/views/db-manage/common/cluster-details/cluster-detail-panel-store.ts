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

const STORAGE_KEY_PREFIX = 'dbm-cluster-detail-panel';

const getStorageKey = (routeName: unknown, clusterId: number) => {
  if (typeof routeName !== 'string' || !routeName || !Number.isFinite(clusterId) || clusterId <= 0) {
    return '';
  }
  return `${STORAGE_KEY_PREFIX}:${window.PROJECT_CONFIG.BIZ_ID}:${routeName}:${clusterId}`;
};

/**
 * 读取列表内该集群最近实际选中的页签
 * 页签只保存在当前标签页的会话存储中，不写用户配置，也不保存集群数据
 */
export const getClusterDetailPanel = (routeName: unknown, clusterId: number) => {
  const key = getStorageKey(routeName, clusterId);
  if (!key) {
    return '';
  }
  try {
    return window.sessionStorage.getItem(key) || '';
  } catch {
    return '';
  }
};

/** 记录列表内该集群实际选中的页签 */
export const setClusterDetailPanel = (routeName: unknown, clusterId: number, panel: string) => {
  const key = getStorageKey(routeName, clusterId);
  if (!key || !panel) {
    return;
  }
  try {
    window.sessionStorage.setItem(key, panel);
  } catch {
    // 会话存储不可用时不影响页签本身切换
  }
};
