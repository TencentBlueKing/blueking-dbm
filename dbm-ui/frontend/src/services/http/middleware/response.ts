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
import type { AxiosError, AxiosInterceptorManager, AxiosResponse } from 'axios';

import { showLoginModal } from '@blueking/login-modal';

import IamApplyDataModel from '@services/model/iam/apply-data';

import { useEventBus } from '@hooks';

import { downloadFile, messageError, parseURL, permissionDialog } from '@utils';

import RequestError from '../lib/request-error';

// 标记已经登录过状态
// 第一次登录跳转登录页面，之后弹框登录
window.HAS_LOGGED_IN = false;

const redirectLogin = (loginUrl: string) => {
  const { host, pathname, protocol } = parseURL(loginUrl);
  const domain = `${protocol}://${host}${pathname}`;

  if (window.HAS_LOGGED_IN) {
    showLoginModal({
      loginUrl: `${domain}?is_from_logout=1&c_url=${decodeURIComponent(`${window.location.origin}${window.PROJECT_STATIC_PATH}login-success.html`)}`,
    });
  } else {
    // 回跳地址必须编码，否则其中第一个 & 之后的参数会被当成登录页的参数丢掉
    window.location.href = `${domain}?is_from_logout=1&c_url=${encodeURIComponent(window.location.href)}`;
  }
};

const handlePermission = (error: RequestError) => {
  const { emit } = useEventBus();

  const requestPayload = error.response.config.payload;

  const iamResult = new IamApplyDataModel(error.response.data.data || {});
  if (requestPayload.permission === 'page') {
    // 配合 jb-router-view（@components/audit-router-view）全局展示没权限提示
    emit('permission-page', iamResult);
  } else if (requestPayload.permission === 'catch') {
    // 配合 apply-section （@components/apply-permission/catch）使用，局部展示没权限提示
    emit('permission-catch', iamResult);
  } else if (requestPayload.permission === 'silent') {
    // 后台探测类请求，鉴权失败由调用方自行降级，不弹框也不发事件
  } else {
    // 弹框展示没权限提示
    permissionDialog(iamResult);
  }
};

export default (interceptors: AxiosInterceptorManager<AxiosResponse>) => {
  interceptors.use(
    (response: AxiosResponse) => {
      // 处理http响应成功，后端返回逻辑
      switch (response.data.code) {
        // 后端业务逻辑处理成功
        case 0:
        case 200:
        case 'success':
          window.HAS_LOGGED_IN = true;
          return response.data;
        default: {
          // 文件的字节流
          if (response.headers['content-type'] === 'application/octet-stream') {
            downloadFile(response, {
              // payload 由 lib/request 挂在 axios config 上，axios 类型里没有该字段
              keepFileName: Boolean(
                (response.config as { payload?: { keepFileName?: boolean } }).payload?.keepFileName,
              ),
            });
            return response.data;
          }
          // 后端逻辑处理报错
          const { code, message = '系统错误' } = response.data;
          throw new RequestError(code, message, response);
        }
      }
    },
    (error: { __CANCEL__: any } & AxiosError<{ message: string }>) => {
      // 超时取消
      // eslint-disable-next-line no-underscore-dangle
      if (error.__CANCEL__) {
        return Promise.reject(new RequestError('CANCEL', '请求已取消'));
      }
      // 处理 http 错误响应逻辑
      if (error.response) {
        // 登录状态失效
        if (error.response.status === 401) {
          return Promise.reject(new RequestError(401, '登录状态失效', error.response));
        }
        // 默认使用 http 错误描述，
        // 如果 response body 里面有自定义错误描述优先使用
        let errorMessage = error.response.statusText;
        if (error.response.data?.message) {
          errorMessage = error.response.data.message as string;
        }
        return Promise.reject(new RequestError(error.response.status || -1, errorMessage, error.response));
      }
      return Promise.reject(new RequestError(-1, `${window.BK_AJAX_URL} 无法访问`));
    },
  );

  // 统一错误处理逻辑
  interceptors.use(undefined, (error: RequestError) => {
    switch (error.code) {
      // 未登陆
      case 401:
        redirectLogin(error.response.data.login_url);
        break;
      case 403:
        handlePermission(error);
        break;
      case 'CANCEL':
        return Promise.reject(error);
      // 网络超时
      case 'ECONNABORTED':
        messageError('请求超时');
        break;
      case 9900403:
        handlePermission(error);
        break;
      // po 环境静默此错误码
      case 8718002:
        break;
      default:
        if (
          !error.response.config.payload.catchError &&
          !error.response.config.payload.catchErrorCodes?.includes(Number(error.code))
        ) {
          messageError(error.message);
        }
    }
    return Promise.reject(error.response.data);
  });
};
