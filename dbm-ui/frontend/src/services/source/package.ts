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

import VersionFileModel from '@services/model/version-file/version-file';
import type { ListBase } from '@services/types';

import type { DBTypes } from '@common/const';

import http, { type IRequestPayload } from '../http';

const path = '/apis/packages';

/**
 * 查询版本列表文件
 */
export function getPackages(
  params: {
    bk_biz_id?: number;
    db_type: DBTypes;
    db_version?: string;
    keyword?: string;
    limit?: number;
    offset?: number;
    pkg_type: string;
    version?: string;
  },
  payload = {} as IRequestPayload,
) {
  return http.get<ListBase<VersionFileModel[]>>(`${path}/`, params, payload).then((data) => ({
    ...data,
    results: data.results.map(
      (item) =>
        new VersionFileModel(
          Object.assign(item, {
            permission: Object.assign({}, data.permission),
          }),
        ),
    ),
  }));
}

/**
 * 新建版本
 */
export function createPackage(params: {
  allow_biz_ids?: number[];
  db_type: DBTypes;
  md5: string;
  mode?: string;
  name: string;
  path: string;
  pkg_type: string;
  size: number;
  version: string;
}) {
  return http.post(`${path}/`, params);
}

/**
 * 删除版本
 */
export function deletePackage(params: { id: number }) {
  return http.delete(`${path}/${params.id}/`);
}

/**
 * 替换版本文件
 */
export function replacePackage(params: {
  allow_biz_ids?: number[];
  db_version?: number;
  enable?: boolean;
  id: number;
  md5: string;
  mode?: string;
  name: string;
  path: string;
  permit_os?: string[];
  permit_os_type?: string;
  priority?: number;
  size: number;
  version?: string;
}) {
  const { id, ...data } = params;
  return http.post(`${path}/${id}/replace/`, data);
}

/**
 * 更新版本文件属性
 */
export function updatePackage(params: {
  allow_biz_ids?: number[];
  db_type?: string;
  enable?: boolean;
  id: number;
  md5?: string;
  mode?: string;
  name?: string;
  path?: string;
  pkg_type?: string;
  priority?: number;
  size?: number;
  version?: string;
}) {
  return http.patch(`${path}/${params.id}/`, params);
}

/**
 * 查询组件安装包列表
 */
export function listPackages(params: { db_type: DBTypes; limit?: number; offset?: number; query_key: string }) {
  return http.get<string[]>(`${path}/list_install_packages/`, params);
}

/**
 * 查询组件安装包类型
 */
export function listPackageTypes(params: {
  db_type?: string;
  keyword?: string;
  limit?: number;
  offset?: number;
  pkg_type?: string;
  version?: string;
}) {
  return http.get<Record<string, string[]>>(`${path}/list_install_pkg_types/`, params);
}

/**
 * 获取介质支持的操作系统
 */
export function listSupportSystems() {
  return http.get<Record<string, string[]>>(`${path}/list_support_systems/`);
}

/**
 * 批量新建版本
 */
export function batchCreatePackages(params: {
  packages: {
    allow_biz_ids?: number[];
    db_type: DBTypes;
    db_version?: number;
    distribution_name?: string;
    enable?: boolean;
    full_version?: string;
    md5: string;
    mode?: string;
    name: string;
    path: string;
    permit_os?: string[];
    permit_os_type?: string;
    pkg_type: string;
    size: number;
    version: string;
  }[];
}) {
  return http.post<{ id: number }[]>(`${path}/bulk_create/`, params);
}

