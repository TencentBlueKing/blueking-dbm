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

export type AddonsFunctions = 'redis_nameservice';
export type MySQLFunctions = 'toolbox' | 'tendbsingle' | 'tendbha' | 'tendbcluster' | 'tendbcluster_toolbox';
export type RedisFunctions =
  | 'PredixyTendisplusCluster'
  | 'PredixyTendisplusInstance'
  | 'TwemproxyRedisInstance'
  | 'TwemproxyTendisSSDInstance'
  | 'PredixyRedisCluster'
  | 'RedisInstance'
  | 'toolbox';
export type BigdataFunctions = 'es' | 'kafka' | 'hdfs' | 'influxdb' | 'pulsar' | 'riak' | 'doris';
export type K8sFunctions = 'k8s_surrealdb' | 'k8s_qdrant' | 'k8s_victoriametrics';
export type MonitorFunctions = 'duty_rule' | 'monitor_policy' | 'notice_group';
export type MongoFunctions = 'mongodb' | 'replicaSetList' | 'sharedClusterList' | 'toolbox';
export type SqlServerFunctions = 'sqlserverCluster' | 'sqlserver_single' | 'sqlserver_ha' | 'sqlserver_tool';
export type OracleFunctions = 'oracle_single_none' | 'oracle_primary_standby' | 'toolbox';
export type DashboardFunctions = 'dashboard';
export type FunctionKeys =
  | AddonsFunctions
  | MySQLFunctions
  | RedisFunctions
  | BigdataFunctions
  | MonitorFunctions
  | OracleFunctions
  | SqlServerFunctions
  | MongoFunctions
  | K8sFunctions
  | DashboardFunctions;

export interface ControllerBaseInfo {
  children: Record<string, ControllerBaseInfo>;
  is_enabled: boolean;
}

interface ControllerItem<T extends string> {
  children: Record<T, ControllerBaseInfo>;
  is_enabled: boolean;
}

export type ExtractedControllerDataKeys = Extract<keyof FunctionController, string>;

export default class FunctionController {
  addons: ControllerItem<AddonsFunctions>;
  bigdata: ControllerItem<BigdataFunctions>;
  bizConfigManage: ControllerItem<string>;
  'bizConfigManage.alarmGroup': ControllerItem<string>;
  'bizConfigManage.backupStorageConfig': ControllerItem<string>;
  'bizConfigManage.businessClusterTag': ControllerItem<string>;
  'bizConfigManage.businessResourceTag': ControllerItem<string>;
  'bizConfigManage.bussinessDashboard': ControllerItem<string>;
  'bizConfigManage.dbConfigure': ControllerItem<string>;
  'bizConfigManage.monitorStrategy': ControllerItem<string>;
  'bizConfigManage.StaffManage': ControllerItem<string>;
  'bizConfigManage.ticketCooperationSetting': ControllerItem<string>;
  'bizConfigManage.ticketFlowSetting': ControllerItem<string>;
  'bizConfigManage.ticketNoticeSetting': ControllerItem<string>;

  // 通用开关，涉及多个功能页面
  common: ControllerItem<string>;
  'common.clb': ControllerItem<string>;
  'common.dorisColdResource': ControllerItem<string>;
  'common.hcmRecycle': ControllerItem<string>;
  'common.polaris': ControllerItem<string>;
  'common.specCostEstimate': ControllerItem<string>;
  community: ControllerItem<string>;
  dashboard: ControllerItem<DashboardFunctions>;
  databaseManage: ControllerItem<string>;
  'databaseManage.missionManage': ControllerItem<string>;
  'databaseManage.temporaryPaasswordModify': ControllerItem<string>;
  'databaseManage.whitelistManage': ControllerItem<string>;
  'doris.clusterManage.baseInfo': ControllerItem<string>;
  'doris.clusterManage.changeLog': ControllerItem<string>;
  'doris.clusterManage.clusterTopo': ControllerItem<string>;
  'doris.clusterManage.nodeList': ControllerItem<string>;
  'es.clusterManage.baseInfo': ControllerItem<string>;
  'es.clusterManage.changeLog': ControllerItem<string>;
  'es.clusterManage.clusterTopo': ControllerItem<string>;
  'es.clusterManage.nodeList': ControllerItem<string>;
  globalConfigManage: ControllerItem<string>;
  'globalConfigManage.alarmGroup': ControllerItem<string>;
  'globalConfigManage.dbConfig': ControllerItem<string>;
  'globalConfigManage.monitorStrategy': ControllerItem<string>;
  'globalConfigManage.passwordSafe': ControllerItem<string>;
  'globalConfigManage.rotationManage': ControllerItem<string>;
  'globalConfigManage.staffManage': ControllerItem<string>;
  'globalConfigManage.ticketFlowSetting': ControllerItem<string>;
  'globalConfigManage.todoRemind': ControllerItem<string>;
  'globalConfigManage.versionFile': ControllerItem<string>;
  'globalConfigManage.whitelistManage': ControllerItem<string>;
  'hdfs.clusterManage.baseInfo': ControllerItem<string>;
  'hdfs.clusterManage.changeLog': ControllerItem<string>;
  'hdfs.clusterManage.clusterTopo': ControllerItem<string>;
  'hdfs.clusterManage.nodeList': ControllerItem<string>;
  k8s: ControllerItem<K8sFunctions>;
  'kafka.clusterManage.baseInfo': ControllerItem<string>;
  'kafka.clusterManage.changeLog': ControllerItem<string>;
  'kafka.clusterManage.clusterTopo': ControllerItem<string>;
  'kafka.clusterManage.nodeList': ControllerItem<string>;
  mongodb: ControllerItem<MongoFunctions>;
  'mongodb.permissionManage': ControllerItem<string>;
  'mongodb.replicaSetInstanceManage': ControllerItem<string>;
  'mongodb.replicaSetList.basicInfo': ControllerItem<string>;
  'mongodb.replicaSetList.changeLog': ControllerItem<string>;
  'mongodb.replicaSetList.clusterTopo': ControllerItem<string>;
  'mongodb.sharedClusterInstanceManage': ControllerItem<string>;
  'mongodb.sharedClusterList.basicInfo': ControllerItem<string>;
  'mongodb.sharedClusterList.changeLog': ControllerItem<string>;
  'mongodb.sharedClusterList.clusterTopo': ControllerItem<string>;
  monitor: ControllerItem<MonitorFunctions>;
  mysql: ControllerItem<MySQLFunctions>;
  'mysql.clb': ControllerItem<string>;
  'mysql.dataSubscription': ControllerItem<string>;
  'mysql.haClusterList.basicInfo': ControllerItem<string>;
  'mysql.haClusterList.changeLog': ControllerItem<string>;
  'mysql.haClusterList.clusterTopo': ControllerItem<string>;
  'mysql.haInstanceList': ControllerItem<string>;
  'mysql.partitionManage': ControllerItem<string>;
  'mysql.permissionManage': ControllerItem<string>;
  'mysql.singleClusterList.basicInfo': ControllerItem<string>;
  'mysql.singleClusterList.changeLog': ControllerItem<string>;
  'mysql.singleClusterList.clusterTopo': ControllerItem<string>;
  'mysql.toolbox.checksum': ControllerItem<string>;
  'mysql.toolbox.clientPermissionClone': ControllerItem<string>;
  'mysql.toolbox.dbBackup': ControllerItem<string>;
  'mysql.toolbox.dbClear': ControllerItem<string>;
  'mysql.toolbox.dbInstancePermissionClone': ControllerItem<string>;
  'mysql.toolbox.dbRename': ControllerItem<string>;
  'mysql.toolbox.dbTableBackup': ControllerItem<string>;
  'mysql.toolbox.dtsDataMigrate': ControllerItem<string>;
  'mysql.toolbox.flashback': ControllerItem<string>;
  'mysql.toolbox.masterFailover': ControllerItem<string>;
  'mysql.toolbox.masterSlaveClone': ControllerItem<string>;
  'mysql.toolbox.masterSlaveSwap': ControllerItem<string>;
  'mysql.toolbox.openareaTemplate': ControllerItem<string>;
  'mysql.toolbox.proxyAdd': ControllerItem<string>;
  'mysql.toolbox.proxyReplace': ControllerItem<string>;
  'mysql.toolbox.rollback': ControllerItem<string>;
  'mysql.toolbox.slaveAdd': ControllerItem<string>;
  'mysql.toolbox.slaveRebuild': ControllerItem<string>;
  'mysql.toolbox.sqlExecute': ControllerItem<string>;
  observableManage: ControllerItem<string>;
  'observableManage.DBHASwitchEvents': ControllerItem<string>;
  'observableManage.healthReport': ControllerItem<string>;
  oracle: ControllerItem<string>;
  // dbconsole 路由有关的开关
  personalWorkbench: ControllerItem<string>;
  'personalWorkbench.clusterDisableTodo': ControllerItem<string>;
  'personalWorkbench.hostTodo': ControllerItem<string>;
  'personalWorkbench.myTickets': ControllerItem<string>;
  'personalWorkbench.myTickets.viewDetails': ControllerItem<string>;
  'personalWorkbench.myTodos': ControllerItem<string>;
  'personalWorkbench.serviceApply': ControllerItem<string>;
  platformManage: ControllerItem<string>;
  'pulsar.clusterManage.baseInfo': ControllerItem<string>;
  'pulsar.clusterManage.changeLog': ControllerItem<string>;
  'pulsar.clusterManage.clusterTopo': ControllerItem<string>;
  'pulsar.clusterManage.nodeList': ControllerItem<string>;
  redis: ControllerItem<RedisFunctions>;
  'redis.clb': ControllerItem<string>;
  'redis.clusterManage.baseInfo': ControllerItem<string>;
  'redis.clusterManage.changeLog': ControllerItem<string>;
  'redis.clusterManage.clusterTopo': ControllerItem<string>;
  'redis.clusterManage.delete': ControllerItem<string>;
  'redis.clusterManage.disable': ControllerItem<string>;
  'redis.clusterManage.DNSDomainToCLB': ControllerItem<string>;
  'redis.clusterManage.enable': ControllerItem<string>;
  'redis.clusterManage.enableCLB': ControllerItem<string>;
  'redis.clusterManage.enablePolaris': ControllerItem<string>;
  'redis.clusterManage.getAccess': ControllerItem<string>;
  'redis.haClusterManage': ControllerItem<string>;
  'redis.haClusterManage.baseInfo': ControllerItem<string>;
  'redis.haClusterManage.changeLog': ControllerItem<string>;
  'redis.haClusterManage.clusterTopo': ControllerItem<string>;
  'redis.haInstanceManage': ControllerItem<string>;
  'redis.instanceManage': ControllerItem<string>;
  'redis.toolbox.capacityChange': ControllerItem<string>;
  'redis.toolbox.clusterShardChange': ControllerItem<string>;
  'redis.toolbox.clusterTypeChange': ControllerItem<string>;
  'redis.toolbox.dataCopy': ControllerItem<string>;
  'redis.toolbox.dataCopyRecord': ControllerItem<string>;
  'redis.toolbox.dbReplace': ControllerItem<string>;
  'redis.toolbox.installModule': ControllerItem<string>;
  'redis.toolbox.keyShardQuery': ControllerItem<string>;
  'redis.toolbox.masterSlaveSwap': ControllerItem<string>;
  'redis.toolbox.memoryAnalysis': ControllerItem<string>;
  'redis.toolbox.memoryAnalysisList': ControllerItem<string>;
  'redis.toolbox.proxyScaleDown': ControllerItem<string>;
  'redis.toolbox.proxyScaleUp': ControllerItem<string>;
  'redis.toolbox.recoverFromInstance': ControllerItem<string>;
  'redis.toolbox.rollback': ControllerItem<string>;
  'redis.toolbox.rollbackRecord': ControllerItem<string>;
  'redis.toolbox.slaveRebuild': ControllerItem<string>;
  'redis.toolbox.versionUpgrade': ControllerItem<string>;
  resourceManage: ControllerItem<string>;
  'resourceManage.allHost': ControllerItem<string>;
  'resourceManage.dirtyHostManage': ControllerItem<string>;
  'resourceManage.faultPool': ControllerItem<string>;
  'resourceManage.replenishList': ControllerItem<string>;
  'resourceManage.replenishList.replenishListRowOperation': ControllerItem<string>;
  'resourceManage.replenishRecord': ControllerItem<string>;
  'resourceManage.resourceOperationRecord': ControllerItem<string>;
  'resourceManage.resourcePool': ControllerItem<string>;
  'resourceManage.resourceSpec': ControllerItem<string>;
  'resourceManage.resourceTagsManagement': ControllerItem<string>;
  'resourceManage.specListReplenish': ControllerItem<string>;
  'resourceManage.toRecyclePool': ControllerItem<string>;
  'riak.clusterManage.baseInfo': ControllerItem<string>;
  'riak.clusterManage.changeLog': ControllerItem<string>;
  'riak.clusterManage.clusterTopo': ControllerItem<string>;
  'riak.clusterManage.nodeList': ControllerItem<string>;
  sqlserver: ControllerItem<SqlServerFunctions>;
  'sqlserver.haClusterList.basicInfo': ControllerItem<string>;
  'sqlserver.haClusterList.changeLog': ControllerItem<string>;
  'sqlserver.haClusterList.clusterTopo': ControllerItem<string>;
  'sqlserver.singleClusterList.basicInfo': ControllerItem<string>;
  'sqlserver.singleClusterList.changeLog': ControllerItem<string>;
  'sqlserver.singleClusterList.clusterTopo': ControllerItem<string>;
  'tendbCluster.clusterManage.basicInfo': ControllerItem<string>;
  'tendbCluster.clusterManage.changeLog': ControllerItem<string>;
  'tendbCluster.clusterManage.clusterTopo': ControllerItem<string>;
  'tendbCluster.clusterManage.disable': ControllerItem<string>;
  'tendbCluster.clusterManage.proxyScaleDown': ControllerItem<string>;
  'tendbCluster.clusterManage.proxyScaleUp': ControllerItem<string>;
  'tendbCluster.clusterManage.removeMNTNode': ControllerItem<string>;
  'tendbCluster.clusterManage.removeReadonlyNode': ControllerItem<string>;
  'tendbCluster.instanceManage': ControllerItem<string>;
  'tendbCluster.partitionManage': ControllerItem<string>;
  'tendbCluster.permissionManage': ControllerItem<string>;
  'tendbCluster.toolbox.addMnt': ControllerItem<string>;
  'tendbCluster.toolbox.capacityChange': ControllerItem<string>;
  'tendbCluster.toolbox.checksum': ControllerItem<string>;
  'tendbCluster.toolbox.clientPermissionClone': ControllerItem<string>;
  'tendbCluster.toolbox.dbBackup': ControllerItem<string>;
  'tendbCluster.toolbox.dbClear': ControllerItem<string>;
  'tendbCluster.toolbox.dbInstancePermissionClone': ControllerItem<string>;
  'tendbCluster.toolbox.dbRename': ControllerItem<string>;
  'tendbCluster.toolbox.dbTableBackup': ControllerItem<string>;
  'tendbCluster.toolbox.flashback': ControllerItem<string>;
  'tendbCluster.toolbox.masterFailover': ControllerItem<string>;
  'tendbCluster.toolbox.masterSlaveClone': ControllerItem<string>;
  'tendbCluster.toolbox.masterSlaveSwap': ControllerItem<string>;
  'tendbCluster.toolbox.openareaTemplate': ControllerItem<string>;
  'tendbCluster.toolbox.proxyScaleDown': ControllerItem<string>;
  'tendbCluster.toolbox.proxyScaleUp': ControllerItem<string>;
  'tendbCluster.toolbox.proxySlaveApply': ControllerItem<string>;
  'tendbCluster.toolbox.rollback': ControllerItem<string>;
  'tendbCluster.toolbox.rollbackRecord': ControllerItem<string>;
  'tendbCluster.toolbox.slaveRebuild': ControllerItem<string>;
  'tendbCluster.toolbox.sqlExecute': ControllerItem<string>;

  constructor(payload = {} as FunctionController) {
    this.addons = payload.addons;
    this.mysql = payload.mysql;
    this.common = payload.common;
    this.redis = payload.redis;
    this.mongodb = payload.mongodb;
    this.bigdata = payload.bigdata;
    this.monitor = payload.monitor;
    this.oracle = payload.oracle;
    this.sqlserver = payload.sqlserver;
    this.k8s = payload.k8s;
    this.personalWorkbench = payload.personalWorkbench;
    this.observableManage = payload.observableManage;
    this.globalConfigManage = payload.globalConfigManage;
    this.resourceManage = payload.resourceManage;
    this.bizConfigManage = payload.bizConfigManage;
    this.databaseManage = payload.databaseManage;
    this.platformManage = payload.platformManage;
    this.dashboard = payload.dashboard;

    // 批处理 dbconsole 的开关
    Object.assign(this, payload);
  }

  getFlatData<T extends FunctionKeys, K extends ExtractedControllerDataKeys>(key: K) {
    const item = this[key] as ControllerItem<T>;

    if (!item) {
      return {} as Record<string, boolean>;
    }

    const flatData = {
      [key]: item.is_enabled,
    } as Record<string, boolean>;

    const { children } = item;
    const keys = Object.keys(children) as T[];
    return keys.reduce((res, childKey) => {
      return Object.assign(res, {
        [childKey]: children[childKey].is_enabled,
      });
    }, flatData);
  }
}
