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

import { InfoBox } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useCreateTicket } from '@hooks';

import { ClusterTypes, TicketTypes } from '@common/const';

const ticketTypeMap = {
  [ClusterTypes.ES]: {
    bind: TicketTypes.ES_DNS_BIND_CLB,
    unbind: TicketTypes.ES_DNS_UNBIND_CLB,
  },
  [ClusterTypes.REDIS_CLUSTER]: {
    bind: TicketTypes.REDIS_PLUGIN_DNS_BIND_CLB,
    unbind: TicketTypes.REDIS_PLUGIN_DNS_UNBIND_CLB,
  },
  [ClusterTypes.TENDBCLUSTER]: {
    bind: TicketTypes.TENDBCLUSTER_CLB_BIND_DOMAIN,
    unbind: TicketTypes.TENDBCLUSTER_CLB_UNBIND_DOMAIN,
  },
  [ClusterTypes.TENDBHA]: {
    bind: TicketTypes.MYSQL_CLB_BIND_DOMAIN,
    unbind: TicketTypes.MYSQL_CLB_UNBIND_DOMAIN,
  },
} as const;

export function useBindOrUnbindClb<T>(clusterType: keyof typeof ticketTypeMap) {
  const { t } = useI18n();
  const { run: createTicketRun } = useCreateTicket<T>(undefined, {
    isToolbox: false,
    successMessage: t('操作提交成功'),
  });

  /**
   * 绑定 / 解绑 CLB
   * @param isDnsToClb 域名当前是否已指向 CLB（各调用方传的都是 data.dns_to_clb）。
   *   为 true 说明当前已指向 CLB，本次动作是「恢复指向 Proxy」，走 unbind 单据
   */
  const handleBindOrUnbindClb = (formData: { details: T; remark?: string }, isDnsToClb: boolean) => {
    const title = isDnsToClb ? t('确认恢复 DNS 域名指向？') : t('确认将 DNS 域名指向 CLB ?');
    const content = isDnsToClb ? t('DNS 域名恢复指向 Proxy') : t('业务不需要更换原域名也可实现负载均衡');
    const ticketType = isDnsToClb ? ticketTypeMap[clusterType].unbind : ticketTypeMap[clusterType].bind;

    InfoBox({
      content,
      onConfirm: () => {
        createTicketRun({
          details: formData.details,
          remark: formData.remark,
          ticket_type: ticketType,
        });
      },
      title,
      width: 400,
    });
  };

  return {
    handleBindOrUnbindClb,
  };
}
