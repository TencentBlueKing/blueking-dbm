<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License athttps://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<template>
  <a
    :href="businessHref"
    rel="noopener noreferrer"
    target="_blank">
    {{ t('分析报告') }}
  </a>
</template>

<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import { TicketTypes } from '@common/const';

  import { getBusinessHref } from '@utils';

  interface Props {
    bizId: number;
    ticketType: TicketTypes.REDIS_HOT_KEY_ANALYSIS | TicketTypes.REDIS_KEYSTAT;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();
  const router = useRouter();

  const routeMap: Record<Props['ticketType'], string> = {
    [TicketTypes.REDIS_HOT_KEY_ANALYSIS]: 'RedisHotKeyAnalysisList',
    [TicketTypes.REDIS_KEYSTAT]: 'RedisMemoryAnalysisList',
  };

  const { href } = router.resolve({
    name: routeMap[props.ticketType],
    query: {
      from: 'flow',
    },
  });
  const businessHref = getBusinessHref(href, props.bizId);
</script>
