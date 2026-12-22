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
import { useRequest } from 'vue-request';
import { useRoute } from 'vue-router';

import type { DetailBase } from '@services/model/ticket/details/common';
import TicketModel from '@services/model/ticket/ticket';
import { getTicketDetails } from '@services/source/ticket';

import { useMarkChanged } from '@hooks';

import { TicketTypes } from '@common/const';

import { messageError } from '@utils';

import { t } from '@locales/index';

import { useOwnTicketModifyState } from './useTicketModify';

export function useTicketDetail<T extends DetailBase>(
  ticketType: TicketTypes,
  options: {
    onSuccess: (data: TicketModel<T>) => void;
  },
) {
  const route = useRoute();
  const { ticketId } = route.query;
  // 克隆单回填后内容视为已编辑；在弹层内时记到弹层，页面上时记到页面状态
  const markChanged = useMarkChanged();
  const getModifyState = useOwnTicketModifyState();

  if (!ticketId) {
    return;
  }

  const fillTicket = (ticketData: TicketModel) => {
    options.onSuccess(ticketData as TicketModel<T>);
    markChanged();
  };

  // refresh 重新拉取并回填，改单模式的「重置」用它回到单据当前内容
  const { refresh } = useRequest(
    (params) =>
      getTicketDetails(params, {
        cache: 1000,
        permission: 'catch',
      }),
    {
      defaultParams: [{ id: Number(ticketId) }],
      onSuccess(ticketData) {
        if (ticketType !== ticketData.ticket_type) {
          messageError(t('单据类型与当前页面不符'));
          return;
        }
        const modifyState = getModifyState();
        if (!modifyState) {
          fillTicket(ticketData);
          return;
        }
        // 改单模式等进入拦截通过再回填；未通过时页面正跳回单据详情，回填会被记为修改，触发离开确认
        modifyState.entryChecked.then((passed) => {
          if (passed) {
            fillTicket(ticketData);
          }
        });
      },
    },
  );

  return {
    refresh,
  };
}
