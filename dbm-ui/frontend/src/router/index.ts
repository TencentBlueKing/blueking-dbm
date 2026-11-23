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
import _ from 'lodash';
import { createRouter, createWebHistory, type Router, type RouteRecordRaw } from 'vue-router';

import { connectToMain, rootPath } from '@blueking/sub-saas';

import { useGlobalBizs } from '@stores';

import BizPermission from '@views/BizPermission.vue';

import {
  checkApplyTicketEnabled,
  checkCommunityController,
  checkDbConsole,
  resetChangeConfirm,
  routeLeaveConfirm,
  siteBasePath,
} from '@utils';

// 各模块的路由由自身 routes.ts 默认导出的函数调用 registerModule / registerBusinessModule 注册
// deployment-plan、尚未接入路由，排除
const routeModules = import.meta.glob<{ default: () => void }>(['../views/*/routes.ts'], {
  eager: true,
});

let appRouter: Router;

const renderPageWithComponent = (route: RouteRecordRaw, component: typeof BizPermission) => {
  if (route.component) {
    // eslint-disable-next-line no-param-reassign
    route.component = component;
  }
  if (route.children) {
    route.children.forEach((item) => {
      renderPageWithComponent(item, component);
    });
  }
};

const moduleList: RouteRecordRaw[] = [];
export const registerModule = (routeList: RouteRecordRaw[]) => {
  moduleList.push(...routeList);
};

const businessModuleList: RouteRecordRaw[] = [];
export const registerBusinessModule = (routeList: RouteRecordRaw[]) => {
  businessModuleList.push(...routeList);
};

export default () => {
  // 解析业务id
  // 1,url中包含业务id
  // 2,本地缓存中包含业务id
  // 3,业务列表中的第一个业务
  const { bizs: bizList } = useGlobalBizs();
  // 路由 path 不含站点根路径，解析业务 id 前需先剥掉
  const pathBiz = window.location.pathname.slice(siteBasePath.length).match(/^\/(\d+)\/?/);
  let currentBiz = '';
  if (pathBiz) {
    [, currentBiz] = pathBiz;
  } else {
    const localCacheBizId = Number(localStorage.getItem('lastBizId'));
    if (localCacheBizId) {
      currentBiz = `${localCacheBizId}`;
    } else {
      const headBiz = _.head(bizList);
      if (headBiz) {
        currentBiz = `${headBiz.bk_biz_id}`;
      }
    }
  }
  useGlobalBizs().changeBizId(Number(currentBiz));
  window.PROJECT_CONFIG.BIZ_ID = Number(currentBiz);
  localStorage.setItem('lastBizId', currentBiz);

  let bizPermission = false;
  const bizInfo = _.find(bizList, (item) => item.bk_biz_id === Number(currentBiz));
  if (bizInfo?.permission.db_manage) {
    bizPermission = true;
  }

  Object.values(routeModules).forEach((routeModule) => {
    routeModule.default();
  });

  const routes = [
    {
      children: [
        ...moduleList,
        {
          component: () => import('@/demo/Index.vue'),
          path: 'demo',
        },
      ],
      name: 'index',
      path: rootPath,
      redirect: {
        name: checkDbConsole('personalWorkbench.serviceApply') ? 'MyTodos' : 'DatabaseTendbha',
      },
    },
    {
      children: [...businessModuleList],
      path: `${rootPath}${currentBiz}`,
    },
    {
      component: () => import('@views/404.vue'),
      name: '404',
      path: '/:pathMatch(.*)*',
    },
  ];

  console.log('routes = ', routes);

  if (!bizPermission) {
    renderPageWithComponent(routes[1]!, BizPermission);
  }

  appRouter = createRouter({
    history: createWebHistory(siteBasePath || '/'),
    routes,
  });
  connectToMain(appRouter);

  /**
   * 站内跳转的离开确认（菜单、面包屑、router.push、浏览器前进后退）。
   * 只改 query / hash 的同页跳转（Tab 切换、?open= 直达链接）页面不卸载，不拦截
   */
  appRouter.beforeEach((to, from) => {
    // 再次提单的直达参数也受功能开关与 DB 白名单限制，不影响历史单据查看。
    const ticketTypes = [to.query.ticketType].flat();
    if (
      ticketTypes.some(
        (type) =>
          typeof type === 'string' && (!checkCommunityController(type) || !checkApplyTicketEnabled(type)),
      )
    ) {
      return { path: '/404' };
    }
    if (to.path === from.path) {
      return true;
    }
    return routeLeaveConfirm();
  });
  // 真正离开页面后清空离开确认状态（新页面从未编辑开始）；导航被取消或失败时页面还在，保留状态
  appRouter.afterEach((to, from, failure) => {
    if (failure || to.path === from.path) {
      return;
    }
    resetChangeConfirm();
  });

  let lastRouterHrefCache = '/';
  const routerPush = appRouter.push;
  const routerReplace = appRouter.replace;

  appRouter.push = (params) => {
    lastRouterHrefCache = appRouter.resolve(params).href;
    return routerPush(params);
  };
  appRouter.replace = (params) => {
    lastRouterHrefCache = appRouter.resolve(params).href;
    return routerReplace(params);
  };

  if (import.meta.env.MODE === 'production') {
    appRouter.onError((error: any) => {
      if (/Failed to fetch dynamically imported module/.test(error.message)) {
        window.location.href = lastRouterHrefCache;
      }
    });
  }

  return appRouter;
};

export const getRouter = () => appRouter;
