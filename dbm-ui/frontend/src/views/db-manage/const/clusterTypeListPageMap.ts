import { ClusterTypes } from '@common/const';

// redis
const redisClusterTypePageMap = {
  [ClusterTypes.PREDIXY_REDIS_CLUSTER]: 'redisClusterDetail',
  [ClusterTypes.PREDIXY_TENDISPLUS_CLUSTER]: 'redisClusterDetail',
  [ClusterTypes.PREDIXY_TENDISPLUS_INSTANCE]: 'redisClusterDetail',
  [ClusterTypes.REDIS_INSTANCE]: 'redisClusterHaDetail',
  [ClusterTypes.TWEMPROXY_REDIS_INSTANCE]: 'redisClusterDetail',
  [ClusterTypes.TWEMPROXY_TENDIS_SSD_INSTANCE]: 'redisClusterDetail',
};

// mysql
const mysqlClusterTypePageMap = {
  [ClusterTypes.TENDBHA]: 'tendbHaDetail',
  [ClusterTypes.TENDBSINGLE]: 'tendbsingleDetail',
};

// oracle
const oracleClusterTypePageMap = {
  [ClusterTypes.ORACLE_PRIMARY_STANDBY]: 'OracleHaDetail',
  [ClusterTypes.ORACLE_SINGLE_NONE]: 'OracleSingleDetail',
};

// pulsar
const pulsarClusterTypePageMap = {
  [ClusterTypes.PULSAR]: 'PulsarDetail',
};

// riak
const riakClusterTypePageMap = {
  [ClusterTypes.RIAK]: 'riakDetail',
};

// sqlserver
const sqlserverClusterTypePageMap = {
  [ClusterTypes.SQLSERVER_HA]: 'SqlServerHaClusterDetail',
  [ClusterTypes.SQLSERVER_SINGLE]: 'SqlServerSingleClusterDetail',
};

// tendbcluster
const tendbclusterClusterTypePageMap = {
  [ClusterTypes.TENDBCLUSTER]: 'tendbClusterDetail',
};

// mongodb
const mongodbClusterTypePageMap = {
  [ClusterTypes.MONGO_REPLICA_SET]: 'MongoDBReplicaSetDetail',
  [ClusterTypes.MONGO_SHARED_CLUSTER]: 'MongoDBSharedClusterDetail',
};

// es
const esClusterTypePageMap = {
  [ClusterTypes.ES]: 'esDetail',
};

// hdfs
const hdfsClusterTypePageMap = {
  [ClusterTypes.HDFS]: 'hdfsDetail',
};

// kafka
const kafkaClusterTypePageMap = {
  [ClusterTypes.KAFKA]: 'KafkaDetail',
};

// doris
const dorisClusterTypePageMap = {
  [ClusterTypes.DORIS]: 'DorisDetail',
};

// surrealdb
const surrealdbClusterTypePageMap = {
  [ClusterTypes.K8S_SURREALDB_HA]: 'SurrealdbHaDetail',
  [ClusterTypes.K8S_SURREALDB_SINGLE]: 'SurrealdbSingleDetail',
};

// qdrant
const qdrantClusterTypePageMap = {
  [ClusterTypes.K8S_QDRANT_HA]: 'QdrantHaDetail',
};

// victoriametrics
const victoriametricsClusterTypePageMap = {
  [ClusterTypes.K8S_VICTORIAMETRICS_CLUSTER]: 'VictoriametricsClusterDetail',
  // 查询集群详情路由名为 VictoriametricsSelectDetail（victoriametrics/routes.ts），没有 QueryDetail 这个名字
  [ClusterTypes.K8S_VICTORIAMETRICS_SELECT]: 'VictoriametricsSelectDetail',
};

/**
 * 集群类型 -> 集群详情页路由名，供「查看集群」类入口 router.resolve 使用。
 *
 * 未登记的集群类型查表会得到 undefined，调用方必须判空后安全返回，
 * 不能把空值直接交给 router.resolve，否则会抛未捕获异常。
 *
 * 以下集群类型有意不登记，因为在本系统里没有以 clusterId 为参数的集群详情页：
 * - influxdb：bigdata 模块只有实例管理（influxdb/routes.ts 的 InfluxDBInstances / InfluxDBInstDetails），
 *   详情页参数是 instId 而非 clusterId，套用这里的调用方式取不到页面。
 * - TendisplusCluster / TendisplusInstance / TendisSSDInstance / TwemproxyTendisplusInstance：
 *   属于 redis 历史架构，未在 clusterTypesInfos/redis.ts 中登记，没有对应集群详情页路由。
 *   （RedisCluster 不在此列，它在 db-configure 的关联集群里复用 redisClusterHaDetail。）
 */
export const clusterTypeListPageMap: Record<string, string> = {
  ...redisClusterTypePageMap,
  ...mysqlClusterTypePageMap,
  ...oracleClusterTypePageMap,
  ...qdrantClusterTypePageMap,
  ...surrealdbClusterTypePageMap,
  ...victoriametricsClusterTypePageMap,
  ...pulsarClusterTypePageMap,
  ...riakClusterTypePageMap,
  ...sqlserverClusterTypePageMap,
  ...tendbclusterClusterTypePageMap,
  ...esClusterTypePageMap,
  ...hdfsClusterTypePageMap,
  ...kafkaClusterTypePageMap,
  ...mongodbClusterTypePageMap,
  ...dorisClusterTypePageMap,
};
