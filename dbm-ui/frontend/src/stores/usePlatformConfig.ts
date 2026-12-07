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

import { defineStore } from 'pinia';
import urlJoin from 'url-join';

import type { PlatformConfig } from '@blueking/platform-config';
import { getPlatformConfig, setShortcutIcon } from '@blueking/platform-config';

import { useSystemEnviron } from '@stores';

import NavLogo from '@images/nav-logo.png';

/**
 * 拼接远程平台配置地址
 * 约定形如 `${BKPAAS_SHARED_RES_URL}/{app_code}/base.js`；地址本身已给到 base.js 时直接使用
 */
const resolveConfigUrl = (sharedResUrl: string, appCode: string) => {
  const normalizedUrl = sharedResUrl.replace(/\/+$/, '');
  if (normalizedUrl.endsWith('.js')) {
    return normalizedUrl;
  }
  return urlJoin(normalizedUrl, appCode, 'base.js');
};

/**
 * 平台信息（站点名称、favicon、页脚等）统一由蓝鲸共享资源下发
 */
export const usePlatformConfig = defineStore('PlatformConfig', {
  state: () => ({
    config: {} as Partial<PlatformConfig>,
  }),
  actions: {
    /**
     * 应用与文档外观相关的配置项（favicon）
     * 标题随语言变化，由 App.vue 统一设置
     */
    applyPlatformConfig() {
      const { favicon } = this.config;
      if (favicon) {
        setShortcutIcon(favicon);
      }
    },
    /**
     * 拉取远程平台配置
     * 未配置共享资源地址时不发请求，页面继续使用内置的平台信息
     */
    fetchPlatformConfig() {
      const systemEnvironStore = useSystemEnviron();
      const { APP_CODE, APP_VERSION, BKPAAS_SHARED_RES_URL } = systemEnvironStore.urls;
      if (!BKPAAS_SHARED_RES_URL) {
        return Promise.resolve(this.config);
      }
      // version 参与请求，避免取到浏览器缓存的旧配置
      // 默认值与内置的平台信息一致：站点名称、品牌名参与标题拼接，logo 与 favicon 失败时兜底
      return getPlatformConfig(resolveConfigUrl(BKPAAS_SHARED_RES_URL, APP_CODE), {
        appLogo: NavLogo,
        brandName: '腾讯蓝鲸智云',
        brandNameEn: 'Tencent BlueKing',
        // 该全局函数由 index.html 定义，名字自带下划线，用计算属性访问以避开 no-underscore-dangle
        favicon: window['__loadAssetsUrl__']('favicon.png'),
        name: '数据库管理',
        nameEn: 'DBM',
        productName: '数据库管理',
        productNameEn: 'Database Management',
        version: APP_VERSION,
      })
        .then((config) => {
          this.config = config;
          return config;
        })
        .catch(() => this.config);
    },
  },
});
