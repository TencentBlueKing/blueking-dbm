<!--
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
-->

<template>
  <div class="importing-host-tip-content">
    {{ t('主机正在导入中') }}
    <a
      class="importing-host-tip-link"
      :href="getTicketHref(lastTicketId)"
      target="_blank"
      @click.stop>
      {{ t('查看详情') }}
    </a>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import { useSystemEnviron } from '@stores';

  import { getBusinessHref } from '@utils';

  interface Props {
    isCurrentBiz?: boolean;
    ticketIds: number[];
  }

  const props = withDefaults(defineProps<Props>(), {
    isCurrentBiz: false,
  });

  const { t } = useI18n();
  const router = useRouter();
  const systemEnvironStore = useSystemEnviron();

  // importing_ticket_ids 可能含历史单据，只展示最后一个
  const lastTicketId = computed(() => props.ticketIds[props.ticketIds.length - 1]);

  const getTicketHref = (ticketId: number) => {
    const routeInfo = router.resolve({
      name: 'bizTicketManage',
      params: {
        ticketId,
      },
    });
    return props.isCurrentBiz
      ? routeInfo.href
      : getBusinessHref(routeInfo.href, systemEnvironStore.urls.RESOURCE_INDEPENDENT_BIZ);
  };
</script>
<style lang="less">
  .importing-host-tip-content {
    display: flex;
    align-items: center;
    white-space: nowrap;

    .importing-host-tip-link {
      margin-left: 8px;
      color: #3a84ff;
      cursor: pointer;
    }
  }
</style>
