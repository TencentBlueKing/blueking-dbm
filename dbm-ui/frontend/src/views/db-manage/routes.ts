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

import type { RouteRecordRaw } from 'vue-router';

import FunctionControllModel from '@services/model/function-controller/functionController';

import { registerBusinessModule, registerModule } from '@router';

import { useFunController } from '@stores';

import { DBTypes } from '@common/const';

import { checkDbEnabled } from '@utils';

import { t } from '@locales/index';

import { getRoutes as getTodoRoutes } from './todo/routes';

const modules = import.meta.glob<{ default: (params: FunctionControllModel) => RouteRecordRaw[] }>(
  ['./*/routes.ts', '!./todo/routes.ts'],
  {
    eager: true,
  },
);

const dbaModules = import.meta.glob<{ default: (params: FunctionControllModel) => RouteRecordRaw[] }>(
  './*/dba-manage/routes.ts',
  {
    eager: true,
  },
);

// dba 工具箱路由目录名到 DB 类型，用于社区版注册时过滤
const dbaRouteDbTypeMap: Record<string, DBTypes> = {
  mysql: DBTypes.MYSQL,
  redis: DBTypes.REDIS,
  sqlserver: DBTypes.SQLSERVER,
  'tendb-cluster': DBTypes.TENDBCLUSTER,
};

export default function getRoutes() {
  const { funControllerData } = useFunController();

  // 业务路由
  registerBusinessModule([
    {
      path: 'db-manage',
      name: 'DbManage',
      meta: {
        navName: t('数据库管理'),
      },
      component: () => import('@views/db-manage/Index.vue'),
      children: Object.values(modules).reduce((result, item) => {
        const routes = item.default(funControllerData);
        if (Array.isArray(routes) && routes.length > 0) {
          result.push(routes[0]!);
        }
        return result;
      }, [] as RouteRecordRaw[]),
    },
  ]);

  // 全局路由
  registerModule([
    {
      path: 'dba-manage',
      name: 'DbaManage',
      meta: {
        fullscreen: true,
        navName: t('DBA 工具箱'),
      },
      component: () => import('@views/db-manage/Index.vue'),
      children: Object.values(dbaModules).reduce((result, item) => {
        const routes = item.default(funControllerData);
        const dbType = dbaRouteDbTypeMap[routes[0]?.path as string];
        if (Array.isArray(routes) && routes.length > 0 && dbType && checkDbEnabled(dbType)) {
          result.push(routes[0]);
        }
        return result;
      }, [] as RouteRecordRaw[]),
    },
    getTodoRoutes(),
  ]);
}
