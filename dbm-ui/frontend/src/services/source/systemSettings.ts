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

import { DBTypes } from '@common/const';

import http from '../http';

const path = '/apis/conf/system_settings';

/**
 * 查询环境变量
 */
export function getSystemEnviron() {
  return http.get<{
    AFFINITY: {
      label: string;
      value: string;
    }[];
    APP_CODE: string;
    APP_VERSION: string;
    BK_AIDEV_LOG_ANALYSIS_URL: string;
    BK_AIDEV_URL: string;
    BK_CMDB_URL: string;
    BK_COMPONENT_API_URL: string;
    BK_DBM_URL: string;
    BK_DOMAIN: string;
    BK_HCM_URL: string;
    BK_HELPER_URL: string;
    BK_IAM_URL: string;
    BK_NODEMAN_URL: string;
    BK_SCR_URL: string;
    BK_USER_MANAGE_URL: string;
    BKDATA_FRONTEND_REPORT_URL: string;
    BKMONITOR_URL: string;
    // 蓝鲸共享资源地址，用于加载平台统一配置（站点名称、favicon 等）
    BKPAAS_SHARED_RES_URL: string;
    CC_IDLE_MODULE_ID: string;
    CC_MANAGE_TOPO: {
      dirty_module_id: number;
      resource_module_id: number;
      set_id: number;
    };
    CLUSTER_DOMAIN_SUFFIX: string;
    DBA_APP_BK_BIZ_ID: number;
    DBA_APP_BK_BIZ_NAME: number;
    // DB 模块主 DBA 配置
    DBA_ROBOT?: Record<DBTypes, string>;
    // 当前环境是否开放域名服务（仅内部上云环境）
    DNS_DOMAIN_SERVICE_ENABLED?: boolean;
    ENABLE_DBM_AI: boolean;
    ENABLE_EXTERNAL_PROXY: boolean;
    RES0URCE_INDEPENDENT_BIZ_NAME: string;
    RESOURCE_INDEPENDENT_BIZ: number;
    RUM_APP_NAME?: string;
    RUM_ENABLED?: boolean;
    RUM_TOKEN?: string;
    RUM_URL?: string;
    USER_MANAGE_FRONTEND_APIGW_DOMAIN: string;
  }>(`${path}/environ/`);
}

// 查询机型类型
export function getDeviceClassList() {
  return http.get<string[]>(`${path}/device_classes/`);
}

// 查询主机属性开关配置
export const getMachineProperty = function () {
  return http.get<{
    bk_cloud_region: boolean; // 云地域
    bk_cloud_zone: boolean; // 云可用区
    city_meta: boolean; // 城市
    device_class: boolean; // 机型
    os_name: boolean; // 操作系统
    rack_id: boolean; // 机架
    storage_device: boolean; // 磁盘
    sub_zone_meta: boolean; // 园区
  }>(`${path}/machine_property/`);
};

// 查询平台常用SQL语句
export function getCommonSqls(params: { db_type: DBTypes; is_proxy?: boolean }) {
  return http.get<
    {
      name: string;
      sql: string;
    }[]
  >(`${path}/common_sqls/`, params);
}

// 查询内置标签
export function getBuiltinLabels() {
  return http.get<string[]>(`${path}/builtin_labels/`);
}
