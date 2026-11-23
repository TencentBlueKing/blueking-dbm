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
import { useFunController } from '@stores';

import { DBTypes, TicketTypes } from '@common/const';

// 社区版仅开放这四类 DB 的组件与部署申请入口
export const ENABLED_DB_TYPES = new Set<DBTypes>([DBTypes.MYSQL, DBTypes.REDIS, DBTypes.KAFKA, DBTypes.ES]);

// function_controller 返回 community:true（社区版）时白名单才生效，其它环境保持原有行为
function isCommunityEnabled() {
  const { funControllerData } = useFunController();
  return funControllerData.community?.is_enabled === true;
}

export function checkDbEnabled(dbType: DBTypes) {
  return !isCommunityEnabled() || ENABLED_DB_TYPES.has(dbType);
}

// 部署申请单据到所属 DB 的映射，bigdata 一组混有多 DB，不能按分组整组过滤
const applyTicketDbMap: Partial<Record<TicketTypes, DBTypes>> = {
  [TicketTypes.DORIS_APPLY]: DBTypes.DORIS,
  [TicketTypes.ES_APPLY]: DBTypes.ES,
  [TicketTypes.HDFS_APPLY]: DBTypes.HDFS,
  [TicketTypes.INFLUXDB_APPLY]: DBTypes.INFLUXDB,
  [TicketTypes.K8S_QDRANT_HA_APPLY]: DBTypes.K8S_QDRANT,
  [TicketTypes.K8S_SURREALDB_HA_APPLY]: DBTypes.K8S_SURREALDB,
  [TicketTypes.K8S_SURREALDB_SINGLE_APPLY]: DBTypes.K8S_SURREALDB,
  [TicketTypes.K8S_VICTORIAMETRICS_CLUSTER_APPLY]: DBTypes.K8S_VICTORIAMETRICS,
  [TicketTypes.K8S_VICTORIAMETRICS_SELECT_APPLY]: DBTypes.K8S_VICTORIAMETRICS,
  [TicketTypes.KAFKA_APPLY]: DBTypes.KAFKA,
  [TicketTypes.MONGODB_REPLICASET_APPLY]: DBTypes.MONGODB,
  [TicketTypes.MONGODB_SHARD_APPLY]: DBTypes.MONGODB,
  [TicketTypes.MYSQL_HA_APPLY]: DBTypes.MYSQL,
  [TicketTypes.MYSQL_SINGLE_APPLY]: DBTypes.MYSQL,
  [TicketTypes.PULSAR_APPLY]: DBTypes.PULSAR,
  [TicketTypes.REDIS_CLUSTER_APPLY]: DBTypes.REDIS,
  [TicketTypes.REDIS_INS_APPLY]: DBTypes.REDIS,
  [TicketTypes.RIAK_CLUSTER_APPLY]: DBTypes.RIAK,
  [TicketTypes.SQLSERVER_HA_APPLY]: DBTypes.SQLSERVER,
  [TicketTypes.SQLSERVER_SINGLE_APPLY]: DBTypes.SQLSERVER,
  [TicketTypes.TENDBCLUSTER_APPLY]: DBTypes.TENDBCLUSTER,
};

// 未登记的单据不受 DB 白名单限制，保持原有行为
export function checkApplyTicketEnabled(ticketType: string) {
  const dbType = applyTicketDbMap[ticketType as TicketTypes];
  return dbType === undefined || checkDbEnabled(dbType);
}
