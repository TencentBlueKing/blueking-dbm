"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from backend.db_meta.enums import ClusterType
from backend.flow.engine.bamboo.scene.mysql.mysql_machine_clear_flow import ClearMysqlMachineFlow
from backend.flow.engine.bamboo.scene.mysql.revoke.mysql_dts_migrate_revoke_flow import MysqlDtsMigrateRevokeFlow
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator import MysqlDtsMigrateFlowValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_rollback_validator import TenDbClusterRollbackFlowValidator
from backend.flow.engine.bamboo.scene.spider.append_deploy_ctl_flow import AppendDeployCTLFlow
from backend.flow.engine.bamboo.scene.spider.db_table_backup import TenDBClusterDBTableBackupFlow
from backend.flow.engine.bamboo.scene.spider.dts.spider_dts_data_migrate import TenDBClusterDtsDataMigrateFlow
from backend.flow.engine.bamboo.scene.spider.full_backup import TenDBClusterFullBackupFlow
from backend.flow.engine.bamboo.scene.spider.import_sqlfile_flow import ImportSQLFlow
from backend.flow.engine.bamboo.scene.spider.remote_master_fail_over import RemoteMasterFailOverFlow
from backend.flow.engine.bamboo.scene.spider.remote_master_instance_fail_over import RemoteMasterInstanceFailOverFlow
from backend.flow.engine.bamboo.scene.spider.remote_master_slave_swtich import RemoteMasterSlaveSwitchFlow
from backend.flow.engine.bamboo.scene.spider.revoke.spider_revoke_flows import (
    SpiderAddNodesRevokeFlow,
    SpiderConfUpDownRevokeFlow,
    SpiderLayerDisasterRecoverRevokeFlow,
    SpiderMigrateClusterRevokeFlow,
    SpiderMntApplyRevokeFlow,
    SpiderNodeRebalanceRevokeFlow,
    SpiderRestoreSlaveRevokeFlow,
    SpiderSlaveApplyRevokeFlow,
    SpiderSwitchNodesRevokeFlow,
    SpiderUpgradeRevokeFlow,
    TenDBClusterApplyRevokeFlow,
    TenDBClusterMigrateUpgradeRevokeFlow,
    TenDBClusterRollbackTempApplyRevokeFlow,
)
from backend.flow.engine.bamboo.scene.spider.spider_add_mnt import TenDBClusterAddSpiderMNTFlow
from backend.flow.engine.bamboo.scene.spider.spider_add_nodes import TenDBClusterAddNodesFlow
from backend.flow.engine.bamboo.scene.spider.spider_checksum import SpiderChecksumFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_deploy import TenDBClusterApplyFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_destroy import TenDBClusterDestroyFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_disable import SpiderClusterDisableFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_enable import SpiderClusterEnableFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_flashback import TenDBClusterFlashbackFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_rollback_flow import TenDBRollBackDataFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_truncate_database import SpiderTruncateDatabaseFlow
from backend.flow.engine.bamboo.scene.spider.spider_keyword_check_flow import SpiderKeywordCheckFlow
from backend.flow.engine.bamboo.scene.spider.spider_layer_disaster_recover_flow import (
    TenDBClusterSpiderLayerDisasterRecoverFlow,
)
from backend.flow.engine.bamboo.scene.spider.spider_nodes_change_spec import TenDBClusterNodesChangeSpecFlow
from backend.flow.engine.bamboo.scene.spider.spider_partition import SpiderPartitionFlow
from backend.flow.engine.bamboo.scene.spider.spider_partition_cron import SpiderPartitionCronFlow
from backend.flow.engine.bamboo.scene.spider.spider_rebuild_nodes import TenDBClusterRebuildNodesFlow
from backend.flow.engine.bamboo.scene.spider.spider_reduce_mnt import TenDBClusterReduceMNTFlow
from backend.flow.engine.bamboo.scene.spider.spider_reduce_nodes import TenDBClusterReduceNodesFlow
from backend.flow.engine.bamboo.scene.spider.spider_remote_local_slave_recover import TenDBRemoteSlaveLocalRecoverFlow
from backend.flow.engine.bamboo.scene.spider.spider_remote_master_slave_migrate import TendbClusterMigrateRemoteFlow
from backend.flow.engine.bamboo.scene.spider.spider_remote_slave_recover import TenDBRemoteSlaveRecoverFlow
from backend.flow.engine.bamboo.scene.spider.spider_remotedb_rebalance_flow import TenDBRemoteRebalanceFlow
from backend.flow.engine.bamboo.scene.spider.spider_rename_database_flow import SpiderRenameDatabaseFlow
from backend.flow.engine.bamboo.scene.spider.spider_schema_check import SpiderSchemaCheckFlow
from backend.flow.engine.bamboo.scene.spider.spider_schema_repair import SpiderSchemaRepairFlow
from backend.flow.engine.bamboo.scene.spider.spider_slave_cluster_deploy import TenDBSlaveClusterApplyFlow
from backend.flow.engine.bamboo.scene.spider.spider_slave_cluster_destroy import TenDBSlaveClusterDestroyFlow
from backend.flow.engine.bamboo.scene.spider.spider_switch_nodes import TenDBClusterSwitchNodesFlow
from backend.flow.engine.bamboo.scene.spider.upgrade.upgrade_backend_storage import UpgradeRemoteFlow
from backend.flow.engine.bamboo.scene.spider.upgrade.upgrade_spider_node import UpgradeSpiderFlow
from backend.flow.engine.bamboo.scene.spider.upgrade.upgrade_tdbctl import UpgradeTdbctlFlow
from backend.flow.engine.bamboo.scene.spider.validate.remote_upgrade_validate import TenDBClusterRemoteUpgradeValidator
from backend.flow.engine.bamboo.scene.spider.validate.spider_add_nodes_validate import (
    TenDBClusterAddNodesFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_layer_disaster_recover_validate import (
    TenDBClusterSpiderLayerDisasterRecoverFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_migrate_cluster_validate import (
    TendbClusterMigrateClusterFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_mnt_apply_validate import (
    TendbClusterAddSpiderMntFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_node_rebalance_validate import (
    TendbClusterNodeRebalanceFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_nodes_change_spec_validate import (
    TenDBClusterNodesChangeSpecValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_online_ddl_validate import TenDBClusterOnlineDDLValidator
from backend.flow.engine.bamboo.scene.spider.validate.spider_rebuild_nodes_validate import (
    TenDBClusterRebuildNodesFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_reduce_nodes_validate import (
    TenDBClusterReduceNodesFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_slave_apply_validate import (
    TendbClusterSpiderSlaveApplyFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_slave_recover_validate import (
    TendbClusterSlaveLocalRecoverFlowValidator,
    TendbClusterSlaveRecoverFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_switch_nodes_validate import (
    TenDBClusterSwitchNodesFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_truncate_database_validate import (
    SpiderTruncateDatabaseFlowValidator,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_upgrade_validate import TenDBClusterSpiderUpgradeValidator
from backend.flow.engine.controller.base import BaseController
from backend.flow.engine.revoke.base import revoke_with
from backend.flow.engine.validate.base_validate import validates_with


class SpiderController(BaseController):
    """
    spider相关调用
    """

    @revoke_with(TenDBClusterApplyRevokeFlow)
    def spider_cluster_apply_scene(self):
        """
        部署tenDB cluster(spider cluster) 部署场景
        """
        flow = TenDBClusterApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.deploy_cluster()

    # 回档临时集群部署（BUILD_INTO_NEW_CLUSTER 前置 flow）：ticket_data 与 SPIDER_CLUSTER_APPLY
    # 完全同构，终止时复用部署类 Extractor 退回新申领机器
    @revoke_with(TenDBClusterRollbackTempApplyRevokeFlow)
    def spider_cluster_apply_no_slave(self):
        """
        部署tenDB cluster(spider cluster) 部署场景，没有remote slave 单节点中控节点
        """
        flow = TenDBClusterApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.deploy_cluster_no_slave()

    def spider_cluster_destroy_scene(self):
        """
        下架tenDB cluster(spider cluster) 部署场景
        """
        flow = TenDBClusterDestroyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.destroy_cluster()

    @validates_with(TendbClusterAddSpiderMntFlowValidator)
    @revoke_with(SpiderMntApplyRevokeFlow)
    def add_spider_mnt_scene(self):
        flow = TenDBClusterAddSpiderMNTFlow(root_id=self.root_id, data=self.ticket_data)
        flow.add_spider_mnt()

    def spider_checksum(self):
        """
        mysql 数据校验
        """
        flow = SpiderChecksumFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_checksum_flow()

    def spider_schema_check_scene(self):
        """
        spider 集群表结构校验场景
        """
        flow = SpiderSchemaCheckFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_schema_check_flow()

    def spider_schema_repair_scene(self):
        """
        spider 集群表结构修复场景
        """
        flow = SpiderSchemaRepairFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_schema_repair_flow()

    def spider_partition(self):
        """
        spider 表分区
        """
        flow = SpiderPartitionFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_partition_flow()

    def spider_partition_cron(self):
        """
        spider 表分区定时任务
        """
        flow = SpiderPartitionCronFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_partition_cron_flow()

    def spider_cluster_disable_scene(self):
        """
        禁用spider集群场景
        """
        flow = SpiderClusterDisableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.disable_spider_cluster_flow()

    def spider_cluster_enable_scene(self):
        """
        启用spider集群场景
        """
        flow = SpiderClusterEnableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.enable_spider_cluster_flow()

    @validates_with(TendbClusterSpiderSlaveApplyFlowValidator)
    @revoke_with(SpiderSlaveApplyRevokeFlow)
    def spider_slave_cluster_apply_scene(self):
        """
        调用tenDB slave cluster(spider slave cluster) 部署场景
        """
        flow = TenDBSlaveClusterApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.deploy_slave_cluster()

    def rename_database(self):
        flow = SpiderRenameDatabaseFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBCluster.value
        )
        flow.rename_database()

    def spider_semantic_check_scene(self):
        """
        spider语义测试场景
        """
        flow = ImportSQLFlow(root_id=self.root_id, data=self.ticket_data)
        flow.sql_semantic_check_flow()

    @validates_with(TenDBClusterOnlineDDLValidator)
    def spider_sql_import_scene(self):
        flow = ImportSQLFlow(root_id=self.root_id, data=self.ticket_data)
        flow.import_sqlfile_flow()

    @validates_with(SpiderTruncateDatabaseFlowValidator)
    def truncate_database(self):
        flow = SpiderTruncateDatabaseFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBCluster.value
        )
        flow.truncate_database()

    def database_table_backup(self):
        flow = TenDBClusterDBTableBackupFlow(root_id=self.root_id, data=self.ticket_data)
        flow.backup_flow()

    @revoke_with(SpiderAddNodesRevokeFlow)
    @validates_with(TenDBClusterAddNodesFlowValidator)
    def add_spider_nodes_scene(self):
        """
        扩容接入层的场景
        """
        flow = TenDBClusterAddNodesFlow(root_id=self.root_id, data=self.ticket_data)
        flow.add_spider_nodes()

    def full_backup(self):
        flow = TenDBClusterFullBackupFlow(root_id=self.root_id, data=self.ticket_data)
        flow.full_backup_flow()

    @validates_with(TenDBClusterReduceNodesFlowValidator)
    def reduce_spider_nodes_scene(self):
        """
        缩容接入层的场景
        """
        flow = TenDBClusterReduceNodesFlow(root_id=self.root_id, data=self.ticket_data)
        flow.reduce_spider_nodes()

    @validates_with(TenDBClusterRebuildNodesFlowValidator)
    def rebuild_spider_nodes_scene(self):
        """
        重建接入层的场景
        """
        flow = TenDBClusterRebuildNodesFlow(root_id=self.root_id, data=self.ticket_data)
        flow.rebuild_spider_nodes()

    def flashback(self):
        flow = TenDBClusterFlashbackFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBCluster.value
        )
        flow.flashback()

    def tendb_cluster_remote_switch_scene(self):
        """
        remote端互切的场景
        """
        flow = RemoteMasterSlaveSwitchFlow(root_id=self.root_id, data=self.ticket_data)
        flow.remote_switch()

    def tendbcluster_remote_fail_over_scene(self):
        """
        remote端主故障切换的场景
        """
        flow = RemoteMasterFailOverFlow(root_id=self.root_id, data=self.ticket_data)
        flow.remote_fail_over()

    def tendbcluster_inst_failover_scene(self):
        """
        remote端主库实例故障切换的场景
        """
        flow = RemoteMasterInstanceFailOverFlow(root_id=self.root_id, data=self.ticket_data)
        flow.remote_instance_fail_over()

    @validates_with(TendbClusterNodeRebalanceFlowValidator)
    @revoke_with(SpiderNodeRebalanceRevokeFlow)
    def tendb_cluster_remote_rebalance(self):
        """
        remote 节点扩缩容同步数据(重均衡)
        """
        flow = TenDBRemoteRebalanceFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.tendb_migrate()

    @validates_with(TendbClusterMigrateClusterFlowValidator)
    @revoke_with(SpiderMigrateClusterRevokeFlow)
    def tendb_cluster_remote_migrate(self):
        """
        remote 节点主从成对迁移
        """
        flow = TendbClusterMigrateRemoteFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.migrate_master_slave_flow()

    @validates_with(TendbClusterSlaveRecoverFlowValidator)
    @revoke_with(SpiderRestoreSlaveRevokeFlow)
    def tendb_cluster_remote_slave_recover(self):
        """
        remote 远程slave节点恢复
        """
        flow = TenDBRemoteSlaveRecoverFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.tendb_remote_slave_recover()

    @validates_with(TendbClusterSlaveLocalRecoverFlowValidator)
    def tendb_cluster_remote_local_recover(self):
        """
        remote 本地恢复
        """
        flow = TenDBRemoteSlaveLocalRecoverFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.tendb_remote_slave_local_recover()

    @validates_with(TenDbClusterRollbackFlowValidator)
    def tendb_cluster_rollback_data(self):
        """
        tendb cluster 定点回档
        """
        flow = TenDBRollBackDataFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.tendb_rollback_data()

    def destroy_tendb_slave_cluster(self):
        """
        tendb cluster 只读接入层下架
        """
        flow = TenDBSlaveClusterDestroyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.destroy_slave_cluster()

    def reduce_spider_mnt_scene(self):
        """
        tendb cluster 运维节点下架
        """
        flow = TenDBClusterReduceMNTFlow(root_id=self.root_id, data=self.ticket_data)
        flow.reduce_spider_mnt()

    def append_deploy_ctl_scene(self):
        """
        转移spider cluster 从Gcs到dbm 系统需要的操作
        """
        flow = AppendDeployCTLFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run()

    def tendbcluster_machine_clear_scene(self):
        """
        清理mysql机器
        """
        flow = ClearMysqlMachineFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    @revoke_with(SpiderUpgradeRevokeFlow)
    @validates_with(TenDBClusterSpiderUpgradeValidator)
    def tendbcluster_spider_upgrade(self):
        """
        tendbcluster spider 节点升级
        """
        flow = UpgradeSpiderFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run()

    @revoke_with(TenDBClusterMigrateUpgradeRevokeFlow)
    @validates_with(TenDBClusterRemoteUpgradeValidator)
    def tendbcluster_remote_upgrade(self):
        """
        tendbcluster backend 节点升级
        """
        flow = UpgradeRemoteFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run()

    @revoke_with(SpiderSwitchNodesRevokeFlow)
    @validates_with(TenDBClusterSwitchNodesFlowValidator)
    def tendbcluster_switch_nodes_scene(self):
        """
        tendbcluster spider节点替换
        """
        flow = TenDBClusterSwitchNodesFlow(root_id=self.root_id, data=self.ticket_data)
        flow.switch_spider_nodes()

    @revoke_with(SpiderLayerDisasterRecoverRevokeFlow)
    @validates_with(TenDBClusterSpiderLayerDisasterRecoverFlowValidator)
    def tendbcluster_spider_layer_disaster_recover_scene(self):
        """
        tendbcluster 接入层全毁灾难恢复
        """
        flow = TenDBClusterSpiderLayerDisasterRecoverFlow(root_id=self.root_id, data=self.ticket_data)
        flow.spider_layer_disaster_recover()

    @revoke_with(SpiderConfUpDownRevokeFlow)
    @validates_with(TenDBClusterNodesChangeSpecValidator)
    def tendbcluster_nodes_change_spec_scene(self):
        """
        tendbcluster spider整体升降配
        """
        flow = TenDBClusterNodesChangeSpecFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def spider_keyword_check_scene(self):
        """
        spider关键字检查场景
        """
        flow = SpiderKeywordCheckFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run()

    def tendbcluster_tdbctl_upgrade(self):
        """
        tendbcluster tdbctl（中控）升级
        """
        flow = UpgradeTdbctlFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run()

    @revoke_with(MysqlDtsMigrateRevokeFlow)
    @validates_with(MysqlDtsMigrateFlowValidator)
    def tendbcluster_dts_data_migrate_scene(self):
        """
        TenDBCluster DTS 数据迁移（同名 / 改名共用场景，migrate_type=cluster_to_cluster）
        """
        flow = TenDBClusterDtsDataMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()
