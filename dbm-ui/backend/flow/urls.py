"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.urls import re_path as url

from backend.flow.views.baseline_disk_benchmark import BaselineDiskBenchmarkSceneApiView
from backend.flow.views.client_set_dns_server import ClientSetDnsServerSceneApiView
from backend.flow.views.cloud_dbha_apply import CloudDBHAApplySceneApiView
from backend.flow.views.cloud_dns_bind_apply import CloudDNSApplySceneApiView
from backend.flow.views.cloud_drs_apply import CloudDRSApplySceneApiView
from backend.flow.views.cloud_nginx_apply import CloudNginxApplySceneApiView, CloudNginxReplaceSceneApiView
from backend.flow.views.cloud_redis_dts_server_apply import (
    CloudRedisDTSServerApplySceneApiView,
    CloudRedisDTSServerReduceSceneApiView,
)
from backend.flow.views.dbconsole import DbConsoleDumpApiView
from backend.flow.views.doris_apply import InstallDorisSceneApiView
from backend.flow.views.doris_destroy import DestroyDorisSceneApiView
from backend.flow.views.doris_disable import DisableDorisSceneApiView
from backend.flow.views.doris_enable import EnableDorisSceneApiView
from backend.flow.views.doris_machine_clear import DorisMachineClearApiView
from backend.flow.views.doris_reboot import RebootDorisSceneApiView
from backend.flow.views.doris_replace import ReplaceDorisSceneApiView
from backend.flow.views.doris_scale_up import ScaleUpDorisSceneApiView
from backend.flow.views.doris_shrink import ShrinkDorisSceneApiView
from backend.flow.views.doris_upgrade import UpgradeDorisSceneApiView
from backend.flow.views.download_dbactor import DownloadDbactorApiView
from backend.flow.views.download_file import DownloadFileApiView
from backend.flow.views.es_apply import InstallEsSceneApiView
from backend.flow.views.es_destroy import DestroyEsSceneApiView
from backend.flow.views.es_disable import DisableEsSceneApiView
from backend.flow.views.es_enable import EnableEsSceneApiView
from backend.flow.views.es_machine_clear import EsMachineClearApiView
from backend.flow.views.es_name_service import (
    EsClbCreateSceneApiView,
    EsClbDeleteSceneApiView,
    EsDomainBindClbIpSceneApiView,
    EsDomainUnBindClbIpSceneApiView,
    EsPolarisCreateSceneApiView,
    EsPolarisDeleteSceneApiView,
)
from backend.flow.views.es_reboot import RebootEsSceneApiView
from backend.flow.views.es_replace import ReplaceEsSceneApiView
from backend.flow.views.es_scale_up import ScaleUpEsSceneApiView
from backend.flow.views.es_shrink import ShrinkEsSceneApiView
from backend.flow.views.exec_host import ExecHostApplySceneApiView, ExecHostDestroySceneApiView
from backend.flow.views.hdfs_apply import InstallHdfsSceneApiView
from backend.flow.views.hdfs_destroy import DestroyHdfsSceneApiView
from backend.flow.views.hdfs_disable import DisableHdfsSceneApiView
from backend.flow.views.hdfs_enable import EnableHdfsSceneApiView
from backend.flow.views.hdfs_machine_clear import HdfsMachineClearApiView
from backend.flow.views.hdfs_reboot import RebootHdfsSceneApiView
from backend.flow.views.hdfs_replace import ReplaceHdfsSceneApiView
from backend.flow.views.hdfs_scale_up import ScaleUpHdfsSceneApiView
from backend.flow.views.hdfs_shrink import ShrinkHdfsSceneApiView
from backend.flow.views.import_resource_init import ImportResourceInitStepApiView
from backend.flow.views.import_sqlfile import ImportSQLFileSceneApiView
from backend.flow.views.influxdb_apply import InstallInfluxdbSceneApiView
from backend.flow.views.influxdb_destroy import DestroyInfluxdbSceneApiView
from backend.flow.views.influxdb_disable import DisableInfluxdbSceneApiView
from backend.flow.views.influxdb_enable import EnableInfluxdbSceneApiView
from backend.flow.views.influxdb_reboot import RebootInfluxdbSceneApiView
from backend.flow.views.influxdb_replace import ReplaceInfluxdbSceneApiView
from backend.flow.views.k8s_vm_apply import InstallK8sVmSceneApiView
from backend.flow.views.k8s_vm_delete import DeleteK8sVmSceneApiView
from backend.flow.views.k8s_vm_disable import DisableK8sVmSceneApiView
from backend.flow.views.k8s_vm_enable import EnableK8sVmSceneApiView
from backend.flow.views.k8s_vm_restart import RestartK8sVmSceneApiView
from backend.flow.views.k8s_vmstorage_scale_out import ScaleOutK8sVmStorageSceneApiView
from backend.flow.views.kafka_apply import InstallKafkaSceneApiView
from backend.flow.views.kafka_destroy import DestroyKafkaSceneApiView
from backend.flow.views.kafka_disable import DisableKafkaSceneApiView
from backend.flow.views.kafka_enable import EnableKafkaSceneApiView
from backend.flow.views.kafka_machine_clear import KafkaMachineClearApiView
from backend.flow.views.kafka_rebalance import RebalanceKafkaSceneApiView
from backend.flow.views.kafka_reboot import RebootKafkaSceneApiView
from backend.flow.views.kafka_replace import ReplaceKafkaSceneApiView
from backend.flow.views.kafka_scale_up import ScaleUpKafkaSceneApiView
from backend.flow.views.kafka_shrink import ShrinkKafkaSceneApiView
from backend.flow.views.machine_idle_check import MachineIdleCheckFlowApiView
from backend.flow.views.migrate_views.doris_fake_apply import FakeInstallDorisSceneApiView
from backend.flow.views.migrate_views.es_fake_apply import FakeInstallEsSceneApiView
from backend.flow.views.migrate_views.hdfs_fake_apply import FakeInstallHdfsSceneApiView
from backend.flow.views.migrate_views.influxdb_fake_apply import FakeInstallInfluxdbSceneApiView
from backend.flow.views.migrate_views.kafka_fake_apply import FakeInstallKafkaSceneApiView
from backend.flow.views.migrate_views.pulsar_fake_apply import FakeInstallPulsarSceneApiView
from backend.flow.views.migrate_views.redis_migrate import (
    RedisClusterMigrateCompair,
    RedisClusterMigrateLoad,
    RedisClusterMigratePrecheck,
)
from backend.flow.views.migrate_views.riak_migrate import RiakClusterMigrateApiView
from backend.flow.views.mongodb_scene import (
    ClusterInstallApiView,
    MongoBackupApiView,
    MongoDataExportApiView,
    MongoDBClusterAddShardView,
    MongoDBClusterMigrateView,
    MongoDBClusterReduceShardView,
    MongoDBCreateUserView,
    MongoDBDeInstallView,
    MongoDBDeleteUserView,
    MongoDBDisableClusterView,
    MongoDBEnableClusterView,
    MongoDBExecScriptView,
    MongoDBIncreaseMongoSView,
    MongoDBIncreaseNodeView,
    MongoDBInstanceDeInstallView,
    MongoDBInstanceEnsureStartView,
    MongoDBInstanceFixStatusView,
    MongoDBInstanceMigrateView,
    MongoDBInstanceRestartView,
    MongoDBReduceMongoSView,
    MongoDBReduceNodeView,
    MongoDBReplaceView,
    MongoDBScaleView,
    MongoDBStandardizationView,
    MongoFakeInstallApiView,
    MongoInstallDbmonApiView,
    MongoPitrRestoreApiView,
    MongoRemoveNsApiView,
    MongoRestoreApiView,
    MongoUpgradeVersionApiView,
    MultiReplicasetInstallApiView,
)
from backend.flow.views.mysql import MysqlMachineClearApiView
from backend.flow.views.mysql_add_slave_remote import AddMysqlSlaveRemoteSceneApiView
from backend.flow.views.mysql_backup_data_recovery_exercise import MySQLBackupDataRecoveryExerciseSceneApiView
from backend.flow.views.mysql_checksum import MysqlChecksumSceneApiView
from backend.flow.views.mysql_clb_operation import (
    MysqlClbCreateSceneApiView,
    MysqlClbDeleteSceneApiView,
    MysqlDomainBindClbIpSceneApiView,
    MysqlDomainUnBindClbIpSceneApiView,
)
from backend.flow.views.mysql_clone_cluster import MysqlCloneClusterSceneApiView
from backend.flow.views.mysql_data_migrate import MysqlDataMigrateSceneApiView
from backend.flow.views.mysql_dts_export_schema import MysqlDtsExportSchemaApiView
from backend.flow.views.mysql_dts_precheck import MysqlDtsPrecheckSceneApiView
from backend.flow.views.mysql_edit_config import MysqlEditConfigSceneApiView
from backend.flow.views.mysql_failover_drill import MysqlFailoverDrillSceneApiView
from backend.flow.views.mysql_flashback import MysqlFlashbackSceneApiView
from backend.flow.views.mysql_ha_apply import InstallMySQLHASceneApiView
from backend.flow.views.mysql_ha_db_table_backup import MySQLHADBTableBackup
from backend.flow.views.mysql_ha_destroy import (
    DestroyMySQLHASceneApiView,
    DisableMySQLHASceneApiView,
    EnableMySQLHASceneApiView,
)
from backend.flow.views.mysql_ha_full_backup import MySQLHAFullBackup
from backend.flow.views.mysql_ha_master_fail_over import MySQLHAMasterFailOverApiView
from backend.flow.views.mysql_ha_rename_database import MySQLHARenameDatabaseView
from backend.flow.views.mysql_ha_switch import MySQLHASwitchSceneApiView
from backend.flow.views.mysql_ha_truncate_data import MySQLHATruncateDataView
from backend.flow.views.mysql_migrate_cluster_remote import MysqlMigrateRemoteSceneApiView
from backend.flow.views.mysql_open_area import MysqlOpenAreaSceneApiView
from backend.flow.views.mysql_partition import MysqlPartitionSceneApiView
from backend.flow.views.mysql_partition_cron import MysqlPartitionCronSceneApiView
from backend.flow.views.mysql_porxy_reduce import ReduceMySQLProxySceneApiView
from backend.flow.views.mysql_proxy_add import AddMySQLProxySceneApiView
from backend.flow.views.mysql_proxy_rebuild import RebuildMySQLProxySceneApiView
from backend.flow.views.mysql_proxy_rescue import RescueMySQLProxySceneApiView
from backend.flow.views.mysql_proxy_switch import SwitchMySQLProxySceneApiView
from backend.flow.views.mysql_proxy_upgrade import UpgradeMySQLProxySceneApiView
from backend.flow.views.mysql_pt_table_sync import MySQLPtTableSyncApiView
from backend.flow.views.mysql_restore_local_remote import RestoreMysqlLocalRemoteSceneApiView
from backend.flow.views.mysql_restore_slave_remote import RestoreMysqlSlaveRemoteSceneApiView
from backend.flow.views.mysql_rollback_data import MysqlRollbackDataSceneApiView
from backend.flow.views.mysql_rollback_switch import MysqlRollbackSwitchSceneApiView
from backend.flow.views.mysql_rollback_to_cluster import MysqlRollbackToClusterSceneApiView
from backend.flow.views.mysql_single_apply import InstallMySQLSingleSceneApiView
from backend.flow.views.mysql_single_destroy import (
    DestroyMySQLSingleSceneApiView,
    DisableMySQLSingleSceneApiView,
    EnableMySQLSingleSceneApiView,
)
from backend.flow.views.mysql_single_rename_database import MySQLSingleRenameDatabaseView
from backend.flow.views.mysql_single_truncate_data import MySQLSingleTruncateDataView
from backend.flow.views.mysql_upgrade import (
    NonStanbySlavesDestorySceneApiView,
    NonStanbySlavesUpgradeMySQLSceneApiView,
    TendbHaMigrateUpgradeSceneApiView,
    UpgradeMySQLSceneApiView,
)
from backend.flow.views.name_service import (
    ClbCreateSceneApiView,
    ClbDeleteSceneApiView,
    DomainBindClbIpSceneApiView,
    DomainUnBindClbIpSceneApiView,
    PolarisCreateSceneApiView,
    PolarisDeleteSceneApiView,
)
from backend.flow.views.oracle_add_slave import OracleAddSlaveApiView
from backend.flow.views.oracle_add_slave_via_cascading import OracleAddSlaveViaCascadingApiView
from backend.flow.views.oracle_master_failover import OracleMasterFailoverApiView
from backend.flow.views.oracle_scene import MultiOracleExecuteScriptApiView
from backend.flow.views.pulsar_apply import InstallPulsarSceneApiView
from backend.flow.views.pulsar_destroy import DestroyPulsarSceneApiView
from backend.flow.views.pulsar_disable import DisablePulsarSceneApiView
from backend.flow.views.pulsar_enable import EnablePulsarSceneApiView
from backend.flow.views.pulsar_machine_clear import PulsarMachineClearApiView
from backend.flow.views.pulsar_reboot import RebootPulsarSceneApiView
from backend.flow.views.pulsar_replace import ReplacePulsarSceneApiView
from backend.flow.views.pulsar_scale_up import ScaleUpPulsarSceneApiView
from backend.flow.views.pulsar_shrink import ShrinkPulsarSceneApiView
from backend.flow.views.qdrant_apply import InstallK8sQdrantSceneApiView
from backend.flow.views.qdrant_delete import DeleteK8sQdrantSceneApiView
from backend.flow.views.qdrant_disable import DisableK8sQdrantSceneApiView
from backend.flow.views.qdrant_enable import EnableK8sQdrantSceneApiView
from backend.flow.views.qdrant_restart import RestartK8sQdrantSceneApiView
from backend.flow.views.redis_cluster import (
    InstallPredixyClusterSceneApiView,
    InstallPredixyTendisPlusInsSceneApiView,
    InstallRedisInstanceSceneApiView,
    InstallTwemproxyClusterSceneApiView,
    RedisAddDtsServerSceneApiView,
    RedisBackendScaleSceneApiView,
    RedisClusterAddSlaveApiView,
    RedisClusterBackupSceneApiView,
    RedisClusterDataCheckRepairApiView,
    RedisClusterDataCopySceneApiView,
    RedisClusterInsMigrateApiView,
    RedisClusterOpenCloseSceneApiView,
    RedisClusterProxysUpgradeApiView,
    RedisClusterShardNumUpdateSceneApiView,
    RedisClusterShutdownSceneApiView,
    RedisClusterTypeUpdateSceneApiView,
    RedisClusterVersionUpdateOnlineApiView,
    RedisDataStructureSceneApiView,
    RedisDataStructureTaskDeleteSceneApiView,
    RedisFlushDataSceneApiView,
    RedisInsShutdownSceneApiView,
    RedisKeystatApiView,
    RedisProxyScaleSceneApiView,
    RedisRemoveDtsServerSceneApiView,
    RedisRollbackSceneApiView,
    RedisSingleInsMigrateApiView,
    RedisSlotsMigrateForHotkeySceneApiView,
    RedisSlotsMigrateScaleSceneApiView,
    SingleProxyShutdownSceneApiView,
)
from backend.flow.views.redis_keys import RedisKeysDeleteSceneApiView, RedisKeysExtractSceneApiView
from backend.flow.views.redis_scene import (
    RedisClusterCompleteReplaceSceneApiView,
    RedisClusterMSSwitchSceneApiView,
    RedisClusterReinstallDbmonSceneApiView,
    RedisFailoverDrillApiView,
    RedisInstallDbmonSceneApiView,
)
from backend.flow.views.redis_value_extract import RedisValueExtractSceneApiView
from backend.flow.views.riak_apply import RiakApplySceneApiView
from backend.flow.views.riak_destroy import RiakClusterDestroyApiView
from backend.flow.views.riak_disable import RiakClusterDisableApiView
from backend.flow.views.riak_enable import RiakClusterEnableApiView
from backend.flow.views.riak_reboot import RiakRebootApiView
from backend.flow.views.riak_scale_in import RiakClusterScaleInApiView
from backend.flow.views.riak_scale_out import RiakClusterScaleOutApiView
from backend.flow.views.spider_add_mnt import AddSpiderMNTSceneApiView
from backend.flow.views.spider_add_nodes import AddSpiderNodesSceneApiView
from backend.flow.views.spider_checksum import SpiderChecksumSceneApiView
from backend.flow.views.spider_cluster_apply import InstallSpiderClusterSceneApiView
from backend.flow.views.spider_cluster_database_table_backup import TenDBClusterDatabaseTableBackupView
from backend.flow.views.spider_cluster_destroy import (
    DestroySpiderClusterSceneApiView,
    DisableSpiderSceneApiView,
    EnableSpiderSceneApiView,
)
from backend.flow.views.spider_cluster_flashback import TenDBClusterFlashbackView
from backend.flow.views.spider_cluster_full_backup import TenDBClusterFullBackupView
from backend.flow.views.spider_cluster_rename_database import TenDBClusterRenameDatabaseView
from backend.flow.views.spider_cluster_truncate_database import TenDBClusterTruncateDatabaseView
from backend.flow.views.spider_layer_disaster_recover import SpiderLayerDisasterRecoverSceneApiView
from backend.flow.views.spider_partition import SpiderPartitionSceneApiView
from backend.flow.views.spider_partition_cron import SpiderPartitionCronSceneApiView
from backend.flow.views.spider_rebuild_nodes import RebuildSpiderNodesSceneApiView
from backend.flow.views.spider_reduce_mnt import ReduceSpiderMNTSceneApiView
from backend.flow.views.spider_reduce_nodes import ReduceSpiderNodesSceneApiView
from backend.flow.views.spider_schema_check import SpiderSchemaCheckSceneApiView
from backend.flow.views.spider_schema_repair import SpiderSchemaRepairSceneApiView
from backend.flow.views.spider_semantic_check import SpiderSemanticCheckSceneApiView
from backend.flow.views.spider_slave_apply import InstallSpiderSlaveClusterSceneApiView
from backend.flow.views.spider_slave_destroy import DestroySpiderSlaveClusterSceneApiView
from backend.flow.views.spider_sql_import import SpiderSqlImportSceneApiView
from backend.flow.views.sql_semantic_check import SqlSemanticCheckSceneApiView
from backend.flow.views.sqlserver import (
    SqlserverAddSlaveSceneApiView,
    SqlserverBackupDBSSceneApiView,
    SqlserverCleanDBSSceneApiView,
    SqlserverDataConstructSceneApiView,
    SqlserverDBBuildSyncSceneApiView,
    SqlserverDestroySceneApiView,
    SqlserverDisableSceneApiView,
    SqlserverEnableSceneApiView,
    SqlserverFullDtsSceneApiView,
    SqlserverHAApplySceneApiView,
    SqlserverHAFailOverSceneApiView,
    SqlserverHASwitchSceneApiView,
    SqlserverIncrDtsSceneApiView,
    SqlserverRebuildInLocalSceneApiView,
    SqlserverRebuildInNewSlaveSceneApiView,
    SqlserverRenameDBSSceneApiView,
    SqlserverResetSceneApiView,
    SqlserverSingleApplySceneApiView,
    SqlserverSQLFileExecuteSceneApiView,
    SqlserverStandardizationSceneApiView,
)
from backend.flow.views.surrealdb_apply import InstallK8sSurrealdbHASceneApiView
from backend.flow.views.surrealdb_destroy import DestroySurrealDBSceneApiView
from backend.flow.views.surrealdb_disable import DisableSurrealDBSceneApiView
from backend.flow.views.surrealdb_enable import EnableSurrealDBSceneApiView
from backend.flow.views.surrealdb_restart import RestartSurrealDBSceneApiView
from backend.flow.views.surrealdb_single_apply import InstallSurrealDBSingleSceneApiView
from backend.flow.views.tbinlogdumper_add import (
    DisableTBinlogDumperSceneApiView,
    EnableTBinlogDumperSceneApiView,
    InstallTBinlogDumperSceneApiView,
)
from backend.flow.views.tbinlogdumper_reduce import ReduceTBinlogDumperSceneApiView
from backend.flow.views.tbinlogdumper_switch import SwitchTBinlogDumperSceneApiView
from backend.flow.views.tendb_cluster_remote_fail_over import RemoteFailOverSceneApiView
from backend.flow.views.tendb_cluster_remote_local_recover import RemoteLocalRecoverSceneApiView
from backend.flow.views.tendb_cluster_remote_migrate import RemoteMigrateSceneApiView
from backend.flow.views.tendb_cluster_remote_rebalance import RemoteRebalanceSceneApiView
from backend.flow.views.tendb_cluster_remote_slave_recover import RemoteSlaveRecoverSceneApiView
from backend.flow.views.tendb_cluster_remote_switch import RemoteSwitchSceneApiView
from backend.flow.views.tendb_cluster_rollback_data import TendbClusterRollbackDataSceneApiView
from backend.flow.views.tendbcluster_upgrade import (
    SpiderKeywordCheckSceneApiView,
    UpgradeTendbClusterRemoteSceneApiView,
    UpgradeTendbClusterSpiderSceneApiView,
    UpgradeTendbClusterTdbctlSceneApiView,
)
from backend.flow.views.vm_apply import InstallVmSceneApiView
from backend.flow.views.vm_destroy import DestroyVmSceneApiView
from backend.flow.views.vm_disable import DisableVmSceneApiView
from backend.flow.views.vm_enable import EnableVmSceneApiView
from backend.flow.views.vm_machine_clear import VmMachineClearApiView
from backend.flow.views.vm_reboot import RebootVmSceneApiView
from backend.flow.views.vm_replace import ReplaceVmSceneApiView
from backend.flow.views.vm_scale_up import ScaleUpVmSceneApiView
from backend.flow.views.vm_shrink import ShrinkVmSceneApiView

urlpatterns = [
    #  redis api url begin
    url(r"^scene/install_redis_cache_cluster_apply$", InstallTwemproxyClusterSceneApiView.as_view()),
    url(r"^scene/install_redis_ssd_cluster_apply$", InstallTwemproxyClusterSceneApiView.as_view()),
    url(r"^scene/install_tendisplus_cluster_apply$", InstallPredixyClusterSceneApiView.as_view()),
    url(r"^scene/install_predixy_tendisplus_ins_apply$", InstallPredixyTendisPlusInsSceneApiView.as_view()),
    url(r"^scene/install_redis_cluster_apply$", InstallPredixyClusterSceneApiView.as_view()),
    url(r"^scene/install_redis_instance_apply$", InstallRedisInstanceSceneApiView.as_view()),
    url(r"^scene/redis_keys_extract$", RedisKeysExtractSceneApiView.as_view()),
    url(r"^scene/redis_value_extract$", RedisValueExtractSceneApiView.as_view()),
    url(r"^scene/redis_keys_delete$", RedisKeysDeleteSceneApiView.as_view()),
    url(r"^scene/redis_backup$", RedisClusterBackupSceneApiView.as_view()),
    url(r"^scene/redis_open_close$", RedisClusterOpenCloseSceneApiView.as_view()),
    url(r"^scene/redis_shutdown$", RedisClusterShutdownSceneApiView.as_view()),
    url(r"^scene/redis_flush_data$", RedisFlushDataSceneApiView.as_view()),
    url(r"^scene/redis_proxy_scale$", RedisProxyScaleSceneApiView.as_view()),
    url(r"^scene/redis_backend_scale$", RedisBackendScaleSceneApiView.as_view()),
    url(r"^scene/redis_cluster_ins_migrate$", RedisClusterInsMigrateApiView.as_view()),
    url(r"^scene/redis_single_ins_migrate$", RedisSingleInsMigrateApiView.as_view()),
    url(r"^scene/redis_ins_shutdown$", RedisInsShutdownSceneApiView.as_view()),
    url(r"^scene/single_proxy_shutdown$", SingleProxyShutdownSceneApiView.as_view()),
    url(r"^scene/cutoff/redis_cluster$", RedisClusterCompleteReplaceSceneApiView.as_view()),
    url(r"^scene/switch/redis_cluster$", RedisClusterMSSwitchSceneApiView.as_view()),
    url(r"^scene/redis_failover_drill$", RedisFailoverDrillApiView.as_view()),
    url(r"^scene/install/dbmon$", RedisInstallDbmonSceneApiView.as_view()),
    url(r"^scene/redis_clusters_reinstall_dbmon$", RedisClusterReinstallDbmonSceneApiView.as_view()),
    url(r"^scene/redis_cluster_data_copy$", RedisClusterDataCopySceneApiView.as_view()),
    url(r"^scene/redis_cluster_shard_num_update$", RedisClusterShardNumUpdateSceneApiView.as_view()),
    url(r"^scene/redis_cluster_type_update$", RedisClusterTypeUpdateSceneApiView.as_view()),
    url(r"^scene/redis_cluster_data_check_repair$", RedisClusterDataCheckRepairApiView.as_view()),
    url(r"^scene/redis_add_dts_server$", RedisAddDtsServerSceneApiView.as_view()),
    url(r"^scene/redis_remove_dts_server$", RedisRemoveDtsServerSceneApiView.as_view()),
    url(r"^scene/redis_data_structure$", RedisDataStructureSceneApiView.as_view()),
    url(r"^scene/redis_data_structure_task_delete$", RedisDataStructureTaskDeleteSceneApiView.as_view()),
    url(r"^scene/redis_rollback$", RedisRollbackSceneApiView.as_view()),
    url(r"^scene/redis_cluster_add_slave$", RedisClusterAddSlaveApiView.as_view()),
    url(r"^scene/redis_migrate_precheck$", RedisClusterMigratePrecheck.as_view()),
    url(r"^scene/redis_migrate_load$", RedisClusterMigrateLoad.as_view()),
    url(r"^scene/redis_migrate_compair$", RedisClusterMigrateCompair.as_view()),
    url(r"^scene/redis_cluster_version_update_online$", RedisClusterVersionUpdateOnlineApiView.as_view()),
    url(r"^scene/redis_cluster_proxys_upgrade$", RedisClusterProxysUpgradeApiView.as_view()),
    url(r"^scene/redis_slots_migrate_for_hotkey$", RedisSlotsMigrateForHotkeySceneApiView.as_view()),
    url(r"^scene/redis_slots_migrate_scale$", RedisSlotsMigrateScaleSceneApiView.as_view()),
    url(r"^scene/redis_keystat$", RedisKeystatApiView.as_view()),
    # redis api url end
    # dns api
    url(r"^scene/client_set_dns_server$", ClientSetDnsServerSceneApiView.as_view()),
    # name_service start
    # name_service clb
    url(r"^scene/nameservice_clb_create$", ClbCreateSceneApiView.as_view()),
    url(r"^scene/nameservice_clb_delete$", ClbDeleteSceneApiView.as_view()),
    url(r"^scene/nameservice_domain_bind_clb_ip$", DomainBindClbIpSceneApiView.as_view()),
    url(r"^scene/nameservice_domain_unbind_clb_ip$", DomainUnBindClbIpSceneApiView.as_view()),
    url(r"^scene/es/nameservice_clb_create$", EsClbCreateSceneApiView.as_view()),
    url(r"^scene/es/nameservice_clb_delete$", EsClbDeleteSceneApiView.as_view()),
    url(r"^scene/es/nameservice_domain_bind_clb_ip$", EsDomainBindClbIpSceneApiView.as_view()),
    url(r"^scene/es/nameservice_domain_unbind_clb_ip$", EsDomainUnBindClbIpSceneApiView.as_view()),
    # name_service polaris
    url(r"^scene/nameservice_polaris_create$", PolarisCreateSceneApiView.as_view()),
    url(r"^scene/nameservice_polaris_delete$", PolarisDeleteSceneApiView.as_view()),
    url(r"^scene/es/nameservice_polaris_create$", EsPolarisCreateSceneApiView.as_view()),
    url(r"^scene/es/nameservice_polaris_delete$", EsPolarisDeleteSceneApiView.as_view()),
    # name_service end
    # mongodb start
    url(r"^scene/multi_replicaset_create$", MultiReplicasetInstallApiView.as_view()),
    url(r"^scene/cluster_create$", ClusterInstallApiView.as_view()),
    url(r"^scene/mongo_backup$", MongoBackupApiView.as_view()),
    url(r"^scene/mongo_data_export$", MongoDataExportApiView.as_view()),
    url(r"^scene/mongo_restore$", MongoRestoreApiView.as_view()),
    url(r"^scene/mongo_pitr_restore$", MongoPitrRestoreApiView.as_view()),
    url(r"^scene/mongo_upgrade_version$", MongoUpgradeVersionApiView.as_view()),
    url(r"^scene/mongo_remove_ns$", MongoRemoveNsApiView.as_view()),
    url(r"^scene/mongo_install_dbmon$", MongoInstallDbmonApiView.as_view()),
    url(r"^scene/install_rs_fake$", MongoFakeInstallApiView.as_view()),
    url(r"^scene/multi_cluster_create_user$", MongoDBCreateUserView.as_view()),
    url(r"^scene/multi_cluster_delete_user$", MongoDBDeleteUserView.as_view()),
    url(r"^scene/multi_cluster_exec_script$", MongoDBExecScriptView.as_view()),
    url(r"^scene/multi_instance_restart$", MongoDBInstanceRestartView.as_view()),
    url(r"^scene/mongo_instance_ensure_start$", MongoDBInstanceEnsureStartView.as_view()),
    url(r"^scene/multi_hosts_replace$", MongoDBReplaceView.as_view()),
    url(r"^scene/multi_cluster_increase_mongos$", MongoDBIncreaseMongoSView.as_view()),
    url(r"^scene/multi_cluster_reduce_mongos$", MongoDBReduceMongoSView.as_view()),
    url(r"^scene/cluster_deinstall$", MongoDBDeInstallView.as_view()),
    url(r"^scene/cluster_scale$", MongoDBScaleView.as_view()),
    url(r"^scene/multi_cluster_increase_node$", MongoDBIncreaseNodeView.as_view()),
    url(r"^scene/multi_cluster_reduce_node$", MongoDBReduceNodeView.as_view()),
    url(r"^scene/multi_cluster_enable$", MongoDBEnableClusterView.as_view()),
    url(r"^scene/multi_cluster_disable$", MongoDBDisableClusterView.as_view()),
    url(r"^scene/multi_cluster_migrate_meta$", MongoDBClusterMigrateView.as_view()),
    url(r"^scene/multi_instance_deinstall$", MongoDBInstanceDeInstallView.as_view()),
    url(r"^scene/multi_cluster_add_shard$", MongoDBClusterAddShardView.as_view()),
    url(r"^scene/multi_cluster_reduce_shard$", MongoDBClusterReduceShardView.as_view()),
    url(r"^scene/multi_instance_migrate$", MongoDBInstanceMigrateView.as_view()),
    url(r"^scene/mongo_instance_fix_status$", MongoDBInstanceFixStatusView.as_view()),
    url(r"^scene/mongo_cluster_standardization$", MongoDBStandardizationView.as_view()),
    # mongodb end
    # oracle start
    url(r"^scene/multi_oracle_execute_script$", MultiOracleExecuteScriptApiView.as_view()),
    url(r"^scene/oracle_add_slave$", OracleAddSlaveApiView.as_view()),
    url(r"^scene/oracle_add_slave_via_cascading$", OracleAddSlaveViaCascadingApiView.as_view()),
    url(r"^scene/oracle_master_failover$", OracleMasterFailoverApiView.as_view()),
    # oracle end
    # mysql upgrade
    url(r"^scene/upgrade_mysql_proxy$", UpgradeMySQLProxySceneApiView.as_view()),
    url(r"^scene/upgrade_mysql$", UpgradeMySQLSceneApiView.as_view()),
    url(r"^scene/migrate_upgrade_tendbha_cluster$", TendbHaMigrateUpgradeSceneApiView.as_view()),
    url(r"^scene/non_stanby_slave_upgrade_mysql$", NonStanbySlavesUpgradeMySQLSceneApiView.as_view()),
    url(r"^scene/uninstall_non_standby_slave$", NonStanbySlavesDestorySceneApiView.as_view()),
    # tendbcluster upgrade
    url(r"^scene/tendbcluster/upgrade_spider$", UpgradeTendbClusterSpiderSceneApiView.as_view()),
    url(r"^scene/tendbcluster/upgrade_remote$", UpgradeTendbClusterRemoteSceneApiView.as_view()),
    url(r"^scene/tendbcluster/upgrade_tdbctl$", UpgradeTendbClusterTdbctlSceneApiView.as_view()),
    url(r"^scene/tendbcluster/spider_keyword_check$", SpiderKeywordCheckSceneApiView.as_view()),
    # mysql clb operation
    url(r"^scene/mysql/clb_create$", MysqlClbCreateSceneApiView.as_view()),
    url(r"^scene/mysql/clb_delete$", MysqlClbDeleteSceneApiView.as_view()),
    url(r"^scene/mysql/domain_bind_clb_ip$", MysqlDomainBindClbIpSceneApiView.as_view()),
    url(r"^scene/mysql/domain_unbind_clb_ip$", MysqlDomainUnBindClbIpSceneApiView.as_view()),
    # mysql backup file recovery exercise
    url(r"^scene/mysql/backup/recovery/exercise$", MySQLBackupDataRecoveryExerciseSceneApiView.as_view()),
    # mysql
    url(r"^scene/dbconsole_dump$", DbConsoleDumpApiView.as_view()),
    url(r"^scene/install_mysql_apply$", InstallMySQLSingleSceneApiView.as_view()),
    url(r"^scene/install_mysql_ha_apply$", InstallMySQLHASceneApiView.as_view()),
    url(r"^scene/destroy_mysql_ha$", DestroyMySQLHASceneApiView.as_view()),
    url(r"^scene/destroy_mysql_single$", DestroyMySQLSingleSceneApiView.as_view()),
    url(r"^scene/disable_mysql_single$", DisableMySQLSingleSceneApiView.as_view()),
    url(r"^scene/enable_mysql_single$", EnableMySQLSingleSceneApiView.as_view()),
    url(r"^scene/mysql_checksum$", MysqlChecksumSceneApiView.as_view()),
    url(r"^scene/mysql_partition$", MysqlPartitionSceneApiView.as_view()),
    url(r"^scene/mysql_partition_cron$", MysqlPartitionCronSceneApiView.as_view()),
    url(r"^scene/spider_partition$", SpiderPartitionSceneApiView.as_view()),
    url(r"^scene/spider_partition_cron$", SpiderPartitionCronSceneApiView.as_view()),
    url(r"^scene/tendbha_truncate_data$", MySQLHATruncateDataView.as_view()),
    url(r"^scene/import_sqlfile$", ImportSQLFileSceneApiView.as_view()),
    url(r"^scene/switch_mysql_proxy$", SwitchMySQLProxySceneApiView.as_view()),
    url(r"^scene/rescue_mysql_proxy$", RescueMySQLProxySceneApiView.as_view()),
    url(r"^scene/reduce_mysql_proxy$", ReduceMySQLProxySceneApiView.as_view()),
    url(r"^scene/add_mysql_proxy$", AddMySQLProxySceneApiView.as_view()),
    url(r"^scene/rebuild_mysql_proxy$", RebuildMySQLProxySceneApiView.as_view()),
    url(r"^scene/install_influxdb$", InstallInfluxdbSceneApiView.as_view()),
    url(r"^scene/enable_influxdb$", EnableInfluxdbSceneApiView.as_view()),
    url(r"^scene/disable_influxdb$", DisableInfluxdbSceneApiView.as_view()),
    url(r"^scene/destroy_influxdb$", DestroyInfluxdbSceneApiView.as_view()),
    url(r"^scene/reboot_influxdb$", RebootInfluxdbSceneApiView.as_view()),
    url(r"^scene/replace_influxdb$", ReplaceInfluxdbSceneApiView.as_view()),
    url(r"^scene/fake_install_influxdb$", FakeInstallInfluxdbSceneApiView.as_view()),
    url(r"^scene/install_kafka$", InstallKafkaSceneApiView.as_view()),
    url(r"^scene/fake_install_kafka$", FakeInstallKafkaSceneApiView.as_view()),
    url(r"^scene/scale_up_kafka$", ScaleUpKafkaSceneApiView.as_view()),
    url(r"^scene/enable_kafka$", EnableKafkaSceneApiView.as_view()),
    url(r"^scene/disable_kafka$", DisableKafkaSceneApiView.as_view()),
    url(r"^scene/destroy_kafka$", DestroyKafkaSceneApiView.as_view()),
    url(r"^scene/shrink_kafka$", ShrinkKafkaSceneApiView.as_view()),
    url(r"^scene/replace_kafka$", ReplaceKafkaSceneApiView.as_view()),
    url(r"^scene/reboot_kafka$", RebootKafkaSceneApiView.as_view()),
    url(r"^scene/rebalance_kafka$", RebalanceKafkaSceneApiView.as_view()),
    url(r"^scene/kafka_machine_clear$", KafkaMachineClearApiView.as_view()),
    url(r"^scene/install_es$", InstallEsSceneApiView.as_view()),
    url(r"^scene/fake_install_es$", FakeInstallEsSceneApiView.as_view()),
    url(r"^scene/scale_up_es$", ScaleUpEsSceneApiView.as_view()),
    url(r"^scene/shrink_es$", ShrinkEsSceneApiView.as_view()),
    url(r"^scene/enable_es$", EnableEsSceneApiView.as_view()),
    url(r"^scene/disable_es$", DisableEsSceneApiView.as_view()),
    url(r"^scene/destroy_es$", DestroyEsSceneApiView.as_view()),
    url(r"^scene/reboot_es$", RebootEsSceneApiView.as_view()),
    url(r"^scene/replace_es$", ReplaceEsSceneApiView.as_view()),
    url(r"^scene/es_machine_clear$", EsMachineClearApiView.as_view()),
    url(r"^scene/redis_keys_delete$", RedisKeysDeleteSceneApiView.as_view()),
    url(r"^scene/sql_semantic_check$", SqlSemanticCheckSceneApiView.as_view()),
    url(r"^scene/tendbha_rename_database", MySQLHARenameDatabaseView.as_view()),
    url(r"^scene/redis_backup$", RedisClusterBackupSceneApiView.as_view()),
    url(r"^scene/tendbha_db_table_backup", MySQLHADBTableBackup.as_view()),
    url(r"^scene/install_hdfs$", InstallHdfsSceneApiView.as_view()),
    url(r"^scene/import_sqlfile$", ImportSQLFileSceneApiView.as_view()),
    url(r"^scene/mysql_failover_drill$", MysqlFailoverDrillSceneApiView.as_view()),
    # 从节点数据恢复(接入备份系统)
    url(r"^scene/restore_slave_remote$", RestoreMysqlSlaveRemoteSceneApiView.as_view()),
    url(r"^scene/add_slave_remote$", AddMysqlSlaveRemoteSceneApiView.as_view()),
    url(r"^scene/restore_local_slave_remote$", RestoreMysqlLocalRemoteSceneApiView.as_view()),
    url(r"^scene/migrate_cluster_remote$", MysqlMigrateRemoteSceneApiView.as_view()),
    url(r"^scene/mysql/clone_cluster$", MysqlCloneClusterSceneApiView.as_view()),
    url(r"^scene/mysql_rollback_data", MysqlRollbackDataSceneApiView.as_view()),
    url(r"^scene/mysql_rollback_to_cluster", MysqlRollbackToClusterSceneApiView.as_view()),
    url(r"^scene/mysql_rollback_switch", MysqlRollbackSwitchSceneApiView.as_view()),
    url(r"^scene/install_es$", InstallEsSceneApiView.as_view()),
    url(r"^scene/redis_keys_delete$", RedisKeysDeleteSceneApiView.as_view()),
    url(r"^scene/disable_mysql_ha$", DisableMySQLHASceneApiView.as_view()),
    url(r"^scene/enable_mysql_ha$", EnableMySQLHASceneApiView.as_view()),
    url(r"^scene/scale_up_hdfs$", ScaleUpHdfsSceneApiView.as_view()),
    url(r"^scene/enable_hdfs$", EnableHdfsSceneApiView.as_view()),
    url(r"^scene/disable_hdfs$", DisableHdfsSceneApiView.as_view()),
    url(r"^scene/destroy_hdfs$", DestroyHdfsSceneApiView.as_view()),
    url(r"^scene/shrink_hdfs$", ShrinkHdfsSceneApiView.as_view()),
    url(r"^scene/reboot_hdfs$", RebootHdfsSceneApiView.as_view()),
    url(r"^scene/replace_hdfs$", ReplaceHdfsSceneApiView.as_view()),
    url(r"^scene/fake_install_hdfs$", FakeInstallHdfsSceneApiView.as_view()),
    url(r"^scene/hdfs_machine_clear$", HdfsMachineClearApiView.as_view()),
    url(r"^scene/switch_mysql_ha$", MySQLHASwitchSceneApiView.as_view()),
    url(r"^scene/master_ha_master_fail_over$", MySQLHAMasterFailOverApiView.as_view()),
    url(r"^scene/master_pt_table_sync$", MySQLPtTableSyncApiView.as_view()),
    url(r"^scene/mysql_flashback", MysqlFlashbackSceneApiView.as_view()),
    url(r"scene/tendbha_full_backup", MySQLHAFullBackup.as_view()),
    url(r"^scene/mysql_edit_config", MysqlEditConfigSceneApiView.as_view()),
    url(r"^scene/dns_apply$", CloudDNSApplySceneApiView.as_view()),
    url(r"^scene/dbha_apply$", CloudDBHAApplySceneApiView.as_view()),
    url(r"^scene/nginx_apply$", CloudNginxApplySceneApiView.as_view()),
    url(r"^scene/nginx_replace$", CloudNginxReplaceSceneApiView.as_view()),
    url(r"^scene/drs_apply$", CloudDRSApplySceneApiView.as_view()),
    url(r"^scene/redis_dts_server_apply$", CloudRedisDTSServerApplySceneApiView.as_view()),
    url(r"^scene/redis_dts_server_reduce$", CloudRedisDTSServerReduceSceneApiView.as_view()),
    url(r"^scene/install_pulsar$", InstallPulsarSceneApiView.as_view()),
    url(r"^scene/scale_up_pulsar$", ScaleUpPulsarSceneApiView.as_view()),
    url(r"^scene/enable_pulsar$", EnablePulsarSceneApiView.as_view()),
    url(r"^scene/disable_pulsar$", DisablePulsarSceneApiView.as_view()),
    url(r"^scene/destroy_pulsar$", DestroyPulsarSceneApiView.as_view()),
    url(r"^scene/reboot_pulsar$", RebootPulsarSceneApiView.as_view()),
    url(r"^scene/replace_pulsar$", ReplacePulsarSceneApiView.as_view()),
    url(r"^scene/shrink_pulsar$", ShrinkPulsarSceneApiView.as_view()),
    url(r"^scene/fake_install_pulsar$", FakeInstallPulsarSceneApiView.as_view()),
    url(r"^scene/pulsar_machine_clear$", PulsarMachineClearApiView.as_view()),
    url(r"^scene/import_resource_init$", ImportResourceInitStepApiView.as_view()),
    url(r"^scene/machine_idle_check$", MachineIdleCheckFlowApiView.as_view()),
    url(r"^scene/baseline_disk_benchmark$", BaselineDiskBenchmarkSceneApiView.as_view()),
    url("^scene/mysql_data_migrate$", MysqlDataMigrateSceneApiView.as_view()),
    url("^scene/mysql_dts_export_schema$", MysqlDtsExportSchemaApiView.as_view()),
    url("^scene/mysql_machine_clear$", MysqlMachineClearApiView.as_view()),
    # spider
    url(r"^scene/add_spider_mnt$", AddSpiderMNTSceneApiView.as_view()),
    url(r"^scene/install_tendb_cluster$", InstallSpiderClusterSceneApiView.as_view()),
    url(r"^scene/destroy_tendb_cluster$", DestroySpiderClusterSceneApiView.as_view()),
    url(r"^scene/spider_checksum$", SpiderChecksumSceneApiView.as_view()),
    url(r"^scene/spider_schema_check$", SpiderSchemaCheckSceneApiView.as_view()),
    url(r"^scene/spider_schema_repair$", SpiderSchemaRepairSceneApiView.as_view()),
    url(r"^scene/disable_spider_cluster$", DisableSpiderSceneApiView.as_view()),
    url(r"^scene/enable_spider_cluster$", EnableSpiderSceneApiView.as_view()),
    url(r"^scene/install_tendb_slave_cluster$", InstallSpiderSlaveClusterSceneApiView.as_view()),
    url(r"^scene/spider_semantic_check$", SpiderSemanticCheckSceneApiView.as_view()),
    url(r"^scene/spider_sql_import$", SpiderSqlImportSceneApiView.as_view()),
    # tendbsingle 清档
    url(r"^scene/tendbsingle_truncate_data$", MySQLSingleTruncateDataView.as_view()),
    # tendbsingle db重命名
    url(r"^scene/tendbsingle_rename_database$", MySQLSingleRenameDatabaseView.as_view()),
    # tendbcluster db重命名
    url(r"^scene/tendbcluster_rename_database$", TenDBClusterRenameDatabaseView.as_view()),
    # tendbcluster 清档
    url(r"^scene/tendbcluster_truncate_data$", TenDBClusterTruncateDatabaseView.as_view()),
    # tendbcluster 库表备份
    url(r"^scene/tendbcluster_database_table_backup$", TenDBClusterDatabaseTableBackupView.as_view()),
    # spider 添加
    url(r"^scene/add_spider_nodes$", AddSpiderNodesSceneApiView.as_view()),
    url(r"^scene/tendbcluster_full_backup$", TenDBClusterFullBackupView.as_view()),
    # spider 减少
    url(r"^scene/reduce_spider_nodes$", ReduceSpiderNodesSceneApiView.as_view()),
    # spider 重建
    url(r"^scene/rebuild_spider_nodes$", RebuildSpiderNodesSceneApiView.as_view()),
    # tendbcluster spider layer DR (debug; POST body same as ticket_data)
    url(r"^scene/spider_layer_disaster_recover$", SpiderLayerDisasterRecoverSceneApiView.as_view()),
    # riak
    url(r"^scene/riak_cluster_apply$", RiakApplySceneApiView.as_view()),
    url(r"^scene/tendbcluster_flashback$", TenDBClusterFlashbackView.as_view()),
    url(r"^scene/riak_cluster_scale_out$", RiakClusterScaleOutApiView.as_view()),
    url(r"^scene/riak_cluster_scale_in$", RiakClusterScaleInApiView.as_view()),
    url(r"^scene/riak_cluster_destroy$", RiakClusterDestroyApiView.as_view()),
    url(r"^scene/riak_cluster_enable$", RiakClusterEnableApiView.as_view()),
    url(r"^scene/riak_cluster_disable$", RiakClusterDisableApiView.as_view()),
    url(r"^scene/riak_reboot$", RiakRebootApiView.as_view()),
    url(r"^scene/riak_cluster_migrate$", RiakClusterMigrateApiView.as_view()),
    # tendbcluster 切换类
    url(r"^scene/tendb_cluster_remote_switch$", RemoteSwitchSceneApiView.as_view()),
    url(r"^scene/tendb_cluster_remote_fail_over$", RemoteFailOverSceneApiView.as_view()),
    # remote 节点扩缩容
    url(r"^scene/tendb_cluster_remote_rebalance$", RemoteRebalanceSceneApiView.as_view()),
    url(r"^scene/tendb_cluster_remote_migrate$", RemoteMigrateSceneApiView.as_view()),
    url(r"^scene/tendb_cluster_rollback_data$", TendbClusterRollbackDataSceneApiView.as_view()),
    url("^scene/destroy_tendb_slave_cluster$", DestroySpiderSlaveClusterSceneApiView.as_view()),
    url("^scene/reduce_spider_mnt$", ReduceSpiderMNTSceneApiView.as_view()),
    url(r"^scene/tendb_cluster_remote_slave_recover$", RemoteSlaveRecoverSceneApiView.as_view()),
    url(r"^scene/tendb_cluster_remote_local_recover$", RemoteLocalRecoverSceneApiView.as_view()),
    # tbinlogdumper
    url("^scene/install_tbinlogumper$", InstallTBinlogDumperSceneApiView.as_view()),
    url("^scene/reduce_tbinlogumper$", ReduceTBinlogDumperSceneApiView.as_view()),
    url("^scene/switch_tbinlogumper$", SwitchTBinlogDumperSceneApiView.as_view()),
    url("^scene/enable_tbinlogumper$", EnableTBinlogDumperSceneApiView.as_view()),
    url("^scene/disable_tbinlogumper$", DisableTBinlogDumperSceneApiView.as_view()),
    url("^scene/mysql_open_area$", MysqlOpenAreaSceneApiView.as_view()),
    # sqlserver
    url("^scene/sqlserver_single_apply$", SqlserverSingleApplySceneApiView.as_view()),
    url("^scene/sqlserver_ha_apply$", SqlserverHAApplySceneApiView.as_view()),
    url("^scene/sqlserver_sql_file_execute$", SqlserverSQLFileExecuteSceneApiView.as_view()),
    url("^scene/sqlserver_backup_dbs$", SqlserverBackupDBSSceneApiView.as_view()),
    url("^scene/sqlserver_rename_dbs$", SqlserverRenameDBSSceneApiView.as_view()),
    url("^scene/sqlserver_clean_dbs$", SqlserverCleanDBSSceneApiView.as_view()),
    url("^scene/sqlserver_ha_switch$", SqlserverHASwitchSceneApiView.as_view()),
    url("^scene/sqlserver_ha_fail_over$", SqlserverHAFailOverSceneApiView.as_view()),
    url("^scene/sqlserver_build_db_sync$", SqlserverDBBuildSyncSceneApiView.as_view()),
    url("^scene/sqlserver_cluster_disable$", SqlserverDisableSceneApiView.as_view()),
    url("^scene/sqlserver_cluster_enable$", SqlserverEnableSceneApiView.as_view()),
    url("^scene/sqlserver_cluster_reset$", SqlserverResetSceneApiView.as_view()),
    url("^scene/sqlserver_cluster_destroy$", SqlserverDestroySceneApiView.as_view()),
    url("^scene/sqlserver_add_slave$", SqlserverAddSlaveSceneApiView.as_view()),
    url("^scene/sqlserver_rebuild_in_local$", SqlserverRebuildInLocalSceneApiView.as_view()),
    url("^scene/sqlserver_rebuild_in_new_slave$", SqlserverRebuildInNewSlaveSceneApiView.as_view()),
    url("^scene/sqlserver_full_dts$", SqlserverFullDtsSceneApiView.as_view()),
    url("^scene/sqlserver_incr_dts$", SqlserverIncrDtsSceneApiView.as_view()),
    url("^scene/sqlserver_data_construct$", SqlserverDataConstructSceneApiView.as_view()),
    url("^scene/sqlserver_standardization$", SqlserverStandardizationSceneApiView.as_view()),
    # doris
    url(r"^scene/install_doris$", InstallDorisSceneApiView.as_view()),
    url(r"^scene/scale_up_doris$", ScaleUpDorisSceneApiView.as_view()),
    url(r"^scene/enable_doris$", EnableDorisSceneApiView.as_view()),
    url(r"^scene/disable_doris$", DisableDorisSceneApiView.as_view()),
    url(r"^scene/destroy_doris$", DestroyDorisSceneApiView.as_view()),
    url(r"^scene/reboot_doris$", RebootDorisSceneApiView.as_view()),
    url(r"^scene/shrink_doris$", ShrinkDorisSceneApiView.as_view()),
    url(r"^scene/replace_doris$", ReplaceDorisSceneApiView.as_view()),
    url(r"^scene/upgrade_doris$", UpgradeDorisSceneApiView.as_view()),
    url("^scene/mysql_data_migrate$", MysqlDataMigrateSceneApiView.as_view()),
    url("^scene/download_dbactor$", DownloadDbactorApiView.as_view()),
    url("^scene/download_file$", DownloadFileApiView.as_view()),
    url("^scene/doris_machine_clear$", DorisMachineClearApiView.as_view()),
    url(r"^scene/fake_install_doris$", FakeInstallDorisSceneApiView.as_view()),
    # vm
    url(r"^scene/install_vm$", InstallVmSceneApiView.as_view()),
    url(r"^scene/scale_up_vm$", ScaleUpVmSceneApiView.as_view()),
    url(r"^scene/enable_vm$", EnableVmSceneApiView.as_view()),
    url(r"^scene/disable_vm$", DisableVmSceneApiView.as_view()),
    url(r"^scene/destroy_vm$", DestroyVmSceneApiView.as_view()),
    url(r"^scene/reboot_vm$", RebootVmSceneApiView.as_view()),
    url(r"^scene/shrink_vm$", ShrinkVmSceneApiView.as_view()),
    url(r"^scene/replace_vm$", ReplaceVmSceneApiView.as_view()),
    url("^scene/vm_machine_clear$", VmMachineClearApiView.as_view()),
    # qdrant
    url(r"^scene/install_k8s_qdrant$", InstallK8sQdrantSceneApiView.as_view()),
    url(r"^scene/enable_k8s_qdrant$", EnableK8sQdrantSceneApiView.as_view()),
    url(r"^scene/disable_k8s_qdrant$", DisableK8sQdrantSceneApiView.as_view()),
    url(r"^scene/delete_k8s_qdrant$", DeleteK8sQdrantSceneApiView.as_view()),
    url(r"^scene/restart_k8s_qdrant$", RestartK8sQdrantSceneApiView.as_view()),
    # k8s vm
    url(r"^scene/install_k8s_vm$", InstallK8sVmSceneApiView.as_view()),
    url(r"^scene/enable_k8s_vm$", EnableK8sVmSceneApiView.as_view()),
    url(r"^scene/disable_k8s_vm$", DisableK8sVmSceneApiView.as_view()),
    url(r"^scene/delete_k8s_vm$", DeleteK8sVmSceneApiView.as_view()),
    url(r"^scene/restart_k8s_vm$", RestartK8sVmSceneApiView.as_view()),
    url(r"^scene/scale_out_k8s_vmstorage$", ScaleOutK8sVmStorageSceneApiView.as_view()),
    # surrealdb
    url(r"^scene/install_k8s_surrealdb_single$", InstallSurrealDBSingleSceneApiView.as_view()),
    url(r"^scene/restart_k8s_surrealdb$", RestartSurrealDBSceneApiView.as_view()),
    url(r"^scene/disable_k8s_surrealdb$", DisableSurrealDBSceneApiView.as_view()),
    url(r"^scene/enable_k8s_surrealdb$", EnableSurrealDBSceneApiView.as_view()),
    url(r"^scene/delete_k8s_surrealdb$", DestroySurrealDBSceneApiView.as_view()),
    url(r"^scene/install_k8s_surrealdb_ha$", InstallK8sSurrealdbHASceneApiView.as_view()),
    url(r"^scene/mysql_dts_precheck$", MysqlDtsPrecheckSceneApiView.as_view()),
    url(r"^scene/exec_host_apply$", ExecHostApplySceneApiView.as_view()),
    url(r"^scene/exec_host_destroy$", ExecHostDestroySceneApiView.as_view()),
]
