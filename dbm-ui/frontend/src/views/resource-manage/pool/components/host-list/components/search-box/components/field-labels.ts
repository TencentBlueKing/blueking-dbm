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

import { t } from '@locales/index';

export default {
  agent_status: t('Agent 状态'),
  bk_cloud_ids: t('管控区域'),
  bk_cloud_region: t('地域'),
  bk_cloud_zone: t('可用区'),
  city: t('城市'),
  cpu: t('CPU（核）'),
  device_class: t('机型'),
  disk: t('数据盘（G）'),
  disk_type: t('数据盘类型'),
  for_biz: t('所属业务'),
  hosts: 'IP',
  idle_days: t('闲置时长'),
  label_names: t('标签'),
  mem: t('内存（G）'),
  mount_point: t('数据盘挂载点'),
  os_names: t('操作系统名称'),
  os_type: t('操作系统类型'),
  resource_type: t('所属DB类型'),
  spec_id: t('规格'),
  status: t('资源状态'),
  subzone_ids: t('园区'),
} as Record<string, string>;
