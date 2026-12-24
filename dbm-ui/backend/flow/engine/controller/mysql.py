# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from deprecated import deprecated

from backend.db_meta.enums import ClusterType
from backend.flow.engine.bamboo.scene.common.account_rule_manage import AccountRulesFlows
from backend.flow.engine.bamboo.scene.common.download_dbactor import DownloadDbactorFlow
from backend.flow.engine.bamboo.scene.common.download_file import DownloadFileFlow
from backend.flow.engine.bamboo.scene.common.failover_drill_flow import FailoverDrillFlow
from backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz import TransferMySQLClusterToOtherBizFlow
from backend.flow.engine.bamboo.scene.mysql.autofix.mysql_dbha_af_event_register_flow import (
    MySQLDBHAAFEventRegisterFlow,
)
from backend.flow.engine.bamboo.scene.mysql.autofix.mysql_dbha_af_repair_replicate import (
    MySQLDBHAAFRepairROSlaveReplicateFlow,
)
from backend.flow.engine.bamboo.scene.mysql.dbconsole import DbConsoleDumpSqlFlow
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.flow import MySQLStandardizeFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_cluster_apply import MysqlDtsClusterApplyFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_cluster_destroy import MysqlDtsClusterDestroyFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_cluster_reinstall import MysqlDtsClusterReinstallFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema import MysqlDtsExportSchemaFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_ha_to_cluster_migrate import MysqlHaToClusterMigrateFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_rename_migrate import MysqlRenameMigrateFlow
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_to_mysql_migrate import MysqlToMysqlMigrateFlow
from backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck import MysqlDtsPrecheckFlow
from backend.flow.engine.bamboo.scene.mysql.import_sqlfile_flow import ImportSQLFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_authorize_rules import MySQLAuthorizeRulesFlows
from backend.flow.engine.bamboo.scene.mysql.mysql_checksum import MysqlChecksumFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_clone_cluster_flow import MySQLCloneClusterFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_data_migrate_flow import MysqlDataMigrateFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_db_table_backup import MySQLDBTableBackupFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_edit_config_flow import MysqlEditConfigFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_fake_sql_semantic_check import MySQLFakeSemanticCheck
from backend.flow.engine.bamboo.scene.mysql.mysql_flashback_flow import MysqlFlashbackFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_full_backup_flow import MySQLFullBackupFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_ha_apply_flow import MySQLHAApplyFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_ha_destroy_flow import MySQLHADestroyFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_ha_disable_flow import MySQLHADisableFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow import MySQLHAEnableFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_local_upgrade_flow import MySQLLocalUpgradeFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_machine_clear_flow import ClearMysqlMachineFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_master_fail_over import MySQLMasterFailOverFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_master_slave_switch import MySQLMasterSlaveSwitchFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_migrate_cluster_remote_flow import MySQLMigrateClusterRemoteFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_migrate_single_flow import MySQLMigrateSingleFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_migrate_upgrade_flow import TenDBHAMigrateUpgradeFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_non_standby_slave_destroy_flow import DestroyNonStanbySlaveMySQLFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_open_area_flow import MysqlOpenAreaFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_partition import MysqlPartitionFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_partition_cron import MysqlPartitionCronFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_partition_v2_flow import MysqlPartitionV2Flow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_cluster_add import MySQLProxyClusterAddFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_cluster_reduce import MySQLProxyClusterReduceFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_cluster_switch import MySQLProxyClusterSwitchFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_rebuild import MySQLProxyRebuildFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_switch_for_extend import ProxySwitchForExtendFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_switch_for_migrate import ProxySwitchForMigrateFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_upgrade import MySQLProxyLocalUpgradeFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_random_password import MySQLRandomizePassword
from backend.flow.engine.bamboo.scene.mysql.mysql_rename_database_flow import MySQLRenameDatabaseFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_restore_slave_remote_flow import MySQLRestoreSlaveRemoteFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_rollback_data_flow import MySQLRollbackDataFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_rollback_switch_flow import MysqlRollbackSwitchFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_single_apply_flow import MySQLSingleApplyFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_single_destroy_flow import MySQLSingleDestroyFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_single_disable_flow import MySQLSingleDisableFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_single_enable_flow import MySQLSingleEnableFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_truncate_flow import MySQLTruncateFlow
from backend.flow.engine.bamboo.scene.mysql.pt_table_sync import PtTableSyncFlow
from backend.flow.engine.bamboo.scene.mysql.revoke.mysql_dts_migrate_revoke_flow import MysqlDtsMigrateRevokeFlow
from backend.flow.engine.bamboo.scene.mysql.revoke.mysql_revoke_flows import (
    MysqlAddSlaveRevokeFlow,
    MysqlFixpointRollbackRevokeFlow,
    MysqlHaApplyRevokeFlow,
    MysqlMigrateClusterRevokeFlow,
    MysqlMigrateSingleRevokeFlow,
    MysqlMigrateUpgradeRevokeFlow,
    MysqlProxyAddRevokeFlow,
    MysqlProxyRescueRevokeFlow,
    MysqlProxySwitchRevokeFlow,
    MysqlRestoreSlaveRevokeFlow,
    MysqlSingleApplyRevokeFlow,
)
from backend.flow.engine.bamboo.scene.mysql.sync_to_spider_checksum import SyncToSpiderChecksumFlow
from backend.flow.engine.bamboo.scene.mysql.validate.dbconsole_dump_validator import DbConsoleDumpFlowValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator import MysqlDtsMigrateFlowValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_local_upgrade_validator import MySQLLocalUpgradeValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_add_validator import MySQLProxyClusterAddFlowValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_rebuild_validator import (
    MySQLProxyRebuildFlowValidator,
)
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_reduce_validator import (
    MySQLProxyClusterReduceFlowValidator,
)
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_rescue_validator import MySQLProxyRescueValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_switch_for_extend_validator import (
    MySQLProxySwitchForExtendValidator,
)
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_switch_for_migrate_ins_validator import (
    MySQLProxySwitchForMigrateInsValidator,
)
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_switch_for_migrate_validator import (
    MySQLProxySwitchForMigrateValidator,
)
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_switch_validator import MySQLProxySwitchValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_proxy_upgrade_validator import MySQLProxyUpgradeValidator
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_rollback_validator import TenDbHaRollbackFlowValidator
from backend.flow.engine.bamboo.scene.mysql.validate.tendbha_upgrade_validator import TenDBHAUpgradeValidator
from backend.flow.engine.bamboo.scene.mysql.validate.tendbsingle_migrate_validator import (
    TendbSingleMigrateFlowValidator,
)
from backend.flow.engine.controller.base import BaseController
from backend.flow.engine.revoke.base import revoke_with
from backend.flow.engine.validate.base_validate import validates_with


class MySQLController(BaseController):
    """
    mysql实例相关调用
    """

    @revoke_with(MysqlSingleApplyRevokeFlow)
    def mysql_single_apply_scene(self):
        """
        部署tenDB(mysql)单实例场景(新flow编排)
        """
        flow = MySQLSingleApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.deploy_flow()

    #  mysql 从节点恢复(接入备份系统)
    @revoke_with(MysqlRestoreSlaveRevokeFlow)
    def mysql_restore_slave_remote_scene(self):
        """
        tenDB slave 恢复流程编排
        """
        flow = MySQLRestoreSlaveRemoteFlow(root_id=self.root_id, tick_data=self.ticket_data)
        flow.tendb_ha_restore_slave_flow()

    @revoke_with(MysqlAddSlaveRevokeFlow)
    def mysql_add_slave_remote_scene(self):
        """
        仅添加 slave 流程编排
        """
        self.ticket_data["add_slave_only"] = True
        flow = MySQLRestoreSlaveRemoteFlow(root_id=self.root_id, tick_data=self.ticket_data)
        flow.tendb_ha_restore_slave_flow()

    def mysql_restore_local_remote_scene(self):
        """
        tenDB slave 原地恢复流程编排
        """
        flow = MySQLRestoreSlaveRemoteFlow(root_id=self.root_id, tick_data=self.ticket_data)
        flow.restore_local_slave_flow()

    @revoke_with(MysqlHaApplyRevokeFlow)
    def mysql_ha_apply_scene(self):
        """
        部署tenDB(mysql) HA集群场景(新flow编排)
        """
        flow = MySQLHAApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.deploy_mysql_ha_flow_with_manual()

    def mysql_ha_destroy_scene(self):
        """
            下架tenDB(mysql) HA集群场景(新flow编排)
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "force": ture/false,
            "ticket_type": "MYSQL_HA_DESTROY",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLHADestroyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.destroy_mysql_ha_flow()

    def mysql_ha_disable_scene(self):
        """
            禁用tenDB(mysql) HA集群场景(新flow编排)
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_HA_DISABLE",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLHADisableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.disable_mysql_ha_flow()

    def mysql_ha_enable_scene(self):
        """
            启动tenDB(mysql) HA集群场景(新flow编排)，针对已被禁用的集群
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_HA_ENABLE",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLHAEnableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.enable_mysql_ha_flow()

    def mysql_single_destroy_scene(self):
        """
            下架tenDB(mysql) single集群场景(新flow编排)，针对已被禁用的集群
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "force": ture/false,
            "ticket_type": "MYSQL_SINGLE_DESTROY",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLSingleDestroyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.destroy_mysql_single_flow()

    def mysql_single_disable_scene(self):
        """
            禁用tenDB(mysql) single集群场景(新flow编排)
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_SINGLE_DISABLE",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLSingleDisableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.disable_mysql_single_flow()

    def mysql_single_enable_scene(self):
        """
            启动tenDB(mysql) single集群场景(新flow编排)， 针对已被禁用的集群
            ticket_data 参数结构体样例
            {
            "uid": "2022051612120001",
            "creator": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_SINGLE_ENABLE",
            "cluster_ids": [1,2,3]
        }
        """
        flow = MySQLSingleEnableFlow(root_id=self.root_id, data=self.ticket_data)
        flow.enable_mysql_single_flow()

    def mysql_authorize_rules(self):
        """授权mysql权限场景"""

        flow = MySQLAuthorizeRulesFlows(root_id=self.root_id, data=self.ticket_data)
        flow.authorize_mysql_rules()

    def mysql_authorize_rules_v2(self):
        """授权mysql权限场景"""

        flow = MySQLAuthorizeRulesFlows(root_id=self.root_id, data=self.ticket_data)
        flow.authorize_mysql_rules_v2()

    def mysql_clone_rules(self):
        """
        权限克隆mysql场景：
        - 实例间权限克隆
        - 客户端权限克隆
        """

        flow = MySQLAuthorizeRulesFlows(root_id=self.root_id, data=self.ticket_data)
        flow.clone_mysql_rules()

    def mysql_account_rules_change(self):
        """修改mysql账号规则模板场景"""

        flow = AccountRulesFlows(root_id=self.root_id, data=self.ticket_data)
        flow.modify_account_rule()

    def mysql_account_rules_delete(self):
        """修改mysql账号规则模板场景"""

        flow = AccountRulesFlows(root_id=self.root_id, data=self.ticket_data)
        flow.delete_account_rule()

    @revoke_with(MysqlProxyAddRevokeFlow)
    @validates_with(MySQLProxyClusterAddFlowValidator)
    def mysql_proxy_add_scene(self):
        """
        添加mysql_proxy实例场景(新flow编排)
        """

        flow = MySQLProxyClusterAddFlow(root_id=self.root_id, data=self.ticket_data)
        flow.add_mysql_cluster_proxy_flow()

    @validates_with(MySQLProxyRebuildFlowValidator)
    def mysql_proxy_rebuild_scene(self):
        """
        原地重建mysql_proxy实例场景(新flow编排)
        """

        flow = MySQLProxyRebuildFlow(root_id=self.root_id, data=self.ticket_data)
        flow.rebuild_mysql_cluster_proxy_flow()

    def mysql_ha_truncate_data_scene(self):
        """
        TenDBHA 清档
        ticket_data 参数结构体样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_HA_TRUNCATE_DATA",
        "infos": [
            {
                "cluster_id": str,
                "db_patterns": ["db1%", "db2%"],
                "ignore_dbs": ["db11", "db12", "db23"],
                "table_patterns": ["tb_role%", "tb_mail%", "*"],
                "ignore_tables": ["tb_role1", "tb_mail10"],
                "truncate_data_type": "drop_database"
                "force": ture/false
            },
            ...
            ...
            ]
        }

        truncate_data_type 为枚举的 value

        class TruncateDataTypeEnum(StrStructuredEnum):
            TRUNCATE_TABLE = EnumField('truncate_table', _('truncate_table'))
            DROP_DATABASE = EnumField('drop_database', _('drop_database'))
            DROP_TABLE = EnumField('drop_table', _('drop_table'))
        """

        flow = MySQLTruncateFlow(root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBHA.value)
        flow.truncate_flow()

    @revoke_with(MysqlProxySwitchRevokeFlow)
    @validates_with(MySQLProxySwitchValidator)
    def mysql_proxy_switch_scene(self):
        """
        proxy 替换单据调用flow的入口，
        整机替换
        """
        flow = MySQLProxyClusterSwitchFlow(root_id=self.root_id, data=self.ticket_data)
        flow.switch_mysql_cluster_proxy_flow()

    @revoke_with(MysqlProxySwitchRevokeFlow)
    @validates_with(MySQLProxySwitchForExtendValidator)
    def mysql_proxy_switch_for_extend_scene(self):
        """
        proxy 扩缩容单据调用flow的入口
        整个集群、整个机器扩缩容
        """
        flow = ProxySwitchForExtendFlow(root_id=self.root_id, data=self.ticket_data)
        flow.switch_proxy_for_extend_flow()

    @revoke_with(MysqlProxySwitchRevokeFlow)
    @validates_with(MySQLProxySwitchForMigrateValidator)
    def mysql_proxy_switch_for_migrate_scene(self):
        """
        proxy 拆分单据调用flow的入口
        整个集群维度操作
        """
        flow = ProxySwitchForMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.switch_proxy_for_migrate_flow()

    @revoke_with(MysqlProxySwitchRevokeFlow)
    @validates_with(MySQLProxySwitchForMigrateInsValidator)
    def mysql_proxy_switch_for_migrate_ins_scene(self):
        """
        proxy 拆分单据调用flow的入口
        可以细化到实例维度拆分，旧产物单据，为了修复集群同机关联的正确性，未来会回收掉
        """
        flow = ProxySwitchForMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.switch_proxy_for_migrate_flow()

    def mysql_import_sqlfile_scene(self):
        flow = ImportSQLFlow(root_id=self.root_id, data=self.ticket_data)
        flow.import_sqlfile_flow()

    def mysql_sql_semantic_check_scene(self):
        """
        SQL语义检查场景
        """
        flow = ImportSQLFlow(root_id=self.root_id, data=self.ticket_data)
        flow.sql_semantic_check_flow()

    def mysql_checksum(self):
        """
        mysql 数据校验
        """
        flow = MysqlChecksumFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_checksum_flow()

    def mysql_partition(self):
        """
        mysql 表分区
        """
        flow = MysqlPartitionFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_partition_flow()

    def mysql_partition_cron(self):
        """
        mysql 表分区
        """
        flow = MysqlPartitionCronFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_partition_cron_flow()

    def mysql_fake_sql_semantic_check_scene(self):
        """
        测试专用，模拟SQL语义检查场景
        """
        flow = MySQLFakeSemanticCheck(root_id=self.root_id, data=self.ticket_data)
        flow.fake_semantic_check()

    @deprecated
    def mysql_ha_rename_database_scene(self):
        """
        TenDBHA 重命名数据库
        ticket_data 参数结构体样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_HA_RENAME_DATABASE",
        "infos": [
            {
                "cluster_id": int,
                "from_database": str,
                "to_database": str
                "force": bool
            },
            ...
            ...
            ]
        }
        """
        flow = MySQLRenameDatabaseFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBHA.value
        )
        flow.rename_database()

    @revoke_with(MysqlMigrateClusterRevokeFlow)
    def mysql_migrate_remote_scene(self):
        """
        主从成对迁移flow编排
        """
        flow = MySQLMigrateClusterRemoteFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.migrate_cluster_flow()

    @revoke_with(MysqlMigrateSingleRevokeFlow)
    @validates_with(TendbSingleMigrateFlowValidator)
    def mysql_migrate_single_scene(self):
        """
        主从成对迁移flow编排
        """
        flow = MySQLMigrateSingleFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.migrate_single_flow()

    def mysql_db_table_backup_scene(self):
        """
        MySQL 库表备份
        ticket_data 参数结构样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_DB_TABLE_BACKUP",
        "infos": [
            {
                "cluster_id": int,
                "db_patterns": ["db1%", "db2%"],
                "ignore_dbs": ["db11", "db12", "db23"],
                "table_patterns": ["tb_role%", "tb_mail%", "*"],
                "ignore_tables": ["tb_role1", "tb_mail10"],
            },
            ...
            ...
        ]
        }
        """
        flow = MySQLDBTableBackupFlow(root_id=self.root_id, data=self.ticket_data)
        flow.backup_flow()

    def mysql_ha_switch_scene(self):
        """
        mysql主从切换单据场景（整机切换）
        ticket_data 参数结构体样例
        {
            "uid": "2022051612120001",
            "create_by": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_MASTER_SLAVE_SWITCH",
            "infos":[
              "cluster_ids": [1,2,3],
              "master_ip": {"ip":"1.1.1.1", "bk_cloud_id": 0},
              "slave_ip": {"ip":"2.2.2.2", "bk_cloud_id": 0},
              "is_safe": ture
            ]
        }
        """
        flow = MySQLMasterSlaveSwitchFlow(root_id=self.root_id, data=self.ticket_data)
        flow.master_slave_switch_flow()

    def mysql_ha_master_fail_over_scene(self):
        """
        mysql主库故障切换单据场景（整机切换）
        ticket_data 参数结构体样例
        {
            "uid": "2022051612120001",
            "create_by": "xxx",
            "bk_biz_id": "152",
            "ticket_type": "MYSQL_MASTER_FAIL_OVER",
            "switch_infos":[
              "cluster_ids": [1,2,3],
              "master_ip": {"ip":"1.1.1.1", "bk_cloud_id": 0},
              "slave_ip": {"ip":"2.2.2.2", "bk_cloud_id": 0},
              "is_safe": ture
            ]
        }
        """
        flow = MySQLMasterFailOverFlow(root_id=self.root_id, data=self.ticket_data)
        flow.master_fail_over_flow()

    @revoke_with(MysqlFixpointRollbackRevokeFlow)
    @validates_with(TenDbHaRollbackFlowValidator)
    def mysql_rollback_data_cluster_scene(self):
        """
        数据定点回档
        """
        flow = MySQLRollbackDataFlow(root_id=self.root_id, data=self.ticket_data)
        flow.rollback_data_flow()

    @validates_with(TenDbHaRollbackFlowValidator)
    def mysql_rollback_to_cluster_scene(self):
        """
        数据定点回档
        """
        flow = MySQLRollbackDataFlow(root_id=self.root_id, data=self.ticket_data)
        flow.rollback_to_cluster_flow()

    def mysql_rollback_switch_scene(self):
        """
        新机回档关联的集群间互切
        """
        flow = MysqlRollbackSwitchFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_rollback_switch_flow()

    def mysql_pt_table_sync_scene(self):
        """
        mysql数据修复场景
        """
        flow = PtTableSyncFlow(root_id=self.root_id, data=self.ticket_data)
        flow.exec_pt_table_sync_flow()

    def mysql_flashback_scene(self):
        flow = MysqlFlashbackFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_flashback_flow()

    def mysql_full_backup_scene(self):
        flow = MySQLFullBackupFlow(root_id=self.root_id, data=self.ticket_data)
        flow.full_backup_flow()

    def mysql_edit_config_scene(self):
        flow = MysqlEditConfigFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_edit_config_flow()

    def mysql_single_truncate_data_scene(self):
        """
        TenDBSingle 清档
        ticket_data 参数结构体样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_SINGLE_TRUNCATE_DATA",
        "infos": [
            {
                "cluster_id": str,
                "db_patterns": ["db1%", "db2%"],
                "ignore_dbs": ["db11", "db12", "db23"],
                "table_patterns": ["tb_role%", "tb_mail%", "*"],
                "ignore_tables": ["tb_role1", "tb_mail10"],
                "truncate_data_type": "drop_database"
                "force": ture/false
            },
            ...
            ...
            ]
        }

        truncate_data_type 为枚举的 value

        class TruncateDataTypeEnum(StrStructuredEnum):
            TRUNCATE_TABLE = EnumField('truncate_table', _('truncate_table'))
            DROP_DATABASE = EnumField('drop_database', _('drop_database'))
            DROP_TABLE = EnumField('drop_table', _('drop_table'))
        """

        flow = MySQLTruncateFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBSingle.value
        )
        flow.truncate_flow()

    @deprecated
    def mysql_single_rename_database_scene(self):
        """
        TenDBHA 重命名数据库
        ticket_data 参数结构体样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_SINGLE_RENAME_DATABASE",
        "infos": [
            {
                "cluster_id": int,
                "from_database": str,
                "to_database": str
                "force": bool
            },
            ...
            ...
            ]
        }
        """
        flow = MySQLRenameDatabaseFlow(
            root_id=self.root_id, data=self.ticket_data, cluster_type=ClusterType.TenDBSingle.value
        )
        flow.rename_database()

    def mysql_randomize_password(self):
        flow = MySQLRandomizePassword(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_randomize_password()

    def mysql_open_area_scene(self):
        flow = MysqlOpenAreaFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_open_area_flow()

    @validates_with(MySQLProxyUpgradeValidator)
    def mysql_proxy_upgrade_scene(self):
        """
        添加mysql_proxy实例场景(新flow编排)
        ticket_data 参数结构体样例
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_PROXY_UPGRADE",
        "infos":[
                {
                    "cluster_ids: [1,2,3],
                    "new_proxy_version": "0.82.14"
                }
                {
                    "cluster_ids: [4],
                    "new_proxy_version": "0.82.15"
                }
            ]
        }
        """

        flow = MySQLProxyLocalUpgradeFlow(root_id=self.root_id, data=self.ticket_data)
        flow.upgrade_mysql_proxy_flow()

    @validates_with(MySQLLocalUpgradeValidator)
    def mysql_local_upgrade_scene(self):
        """
        mysql实例本地升级场景(新flow编排)
        ticket_data 参数结构体样例
        必须选择关联主机的所有集群
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "MYSQL_UPGRADE",
        "infos":[
                {
                    "new_mysql_version": "MySQL-5.7",
                    "cluster_ids":[1001,1002,1003],
                },
                {
                    "new_mysql_version": "MySQL-5.7",
                    "cluster_ids":[2001,2002,2003],
                }
            ]
        }
        """
        flow = MySQLLocalUpgradeFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.upgrade_mysql_flow()

    def mysql_data_migrate_scene(self):
        """
        mysql数据迁移
        从源集群导出数据 导入目标集群
        @return:
        """
        flow = MysqlDataMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_data_migrate_flow()

    def download_dbactor_scene(self):
        """
        下载dbactor
        """
        flow = DownloadDbactorFlow(root_id=self.root_id, data=self.ticket_data)
        flow.download_dbactor_flow()

    @validates_with(DbConsoleDumpFlowValidator)
    def dbconsole_dump_scene(self):
        """
        dbconsole dump sql
        """
        flow = DbConsoleDumpSqlFlow(root_id=self.root_id, data=self.ticket_data)
        flow.dump_flow()

    def download_file_scene(self):
        """
        下载文件
        """
        flow = DownloadFileFlow(root_id=self.root_id, data=self.ticket_data)
        flow.download_file_flow()

    def tranfer_biz_scene(self):
        """
        转移集群到其他业务
        """
        flow = TransferMySQLClusterToOtherBizFlow(root_id=self.root_id, data=self.ticket_data)
        flow.transfer_to_other_biz_flow()

    def non_standby_slaves_upgrade_scene(self):
        """
        非Standby从库升级
        """
        flow = TenDBHAMigrateUpgradeFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.upgrade_ro_slaves()

    @revoke_with(MysqlMigrateUpgradeRevokeFlow)
    @validates_with(TenDBHAUpgradeValidator)
    def tendbha_upgrade_scene(self):
        """
        tendbha 迁移升级,兼容一主多从的场景
        """
        flow = TenDBHAMigrateUpgradeFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.upgrade_tendbha_cluster()

    def non_standby_slaves_destroy_scene(self):
        """
        非Standby从库销毁
        """
        flow = DestroyNonStanbySlaveMySQLFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.destroy()

    def mysql_machine_clear_scene(self):
        """
        清理mysql机器
        """
        flow = ClearMysqlMachineFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    @validates_with(MySQLProxyClusterReduceFlowValidator)
    def mysql_proxy_reduce_scene(self):
        """
        清理mysql机器
        """
        flow = MySQLProxyClusterReduceFlow(root_id=self.root_id, data=self.ticket_data)
        flow.reduce_mysql_proxy_flow()

    @revoke_with(MysqlProxyRescueRevokeFlow)
    @validates_with(MySQLProxyRescueValidator)
    def mysql_proxy_rescue_scene(self):
        """
        TendbHA Proxy 救援流程（多集群并行模式）

        用于所有 Proxy 都故障无法恢复的极端情况，支持同时救援多个集群（每个集群作为独立子流程并行执行）。
        执行步骤：
        1. 上架新 Proxy 实例
        2. 配置 Proxy 后端
        3. 从 Master 恢复白名单
        4. 更新域名/CLB 解析
        5. 人工确认新 Proxy 工作正常
        6. （可选）下架旧 Proxy

        ⚠️ 安全限制: 仅在集群所有 Proxy 状态都是 UNAVAILABLE 且确实不可连接时才能执行

        ticket_data 参数结构体样例（多集群模式）:
        {
            "uid": "2022051612120001",
            "created_by": "xxx",
            "bk_biz_id": 152,
            "ticket_type": "MYSQL_PROXY_RESCUE",
            "infos": [
                {
                    "cluster_id": 456,
                    "new_proxies": [
                        {"ip": "127.0.0.1", "bk_host_id": 1, "bk_cloud_id": 0, "bk_biz_id": 152,
                         "spec": {"id": 1, "name": "S4.2XLARGE16"}},
                        {"ip": "127.0.0.2", "bk_host_id": 2, "bk_cloud_id": 0, "bk_biz_id": 152,
                         "spec": {"id": 1, "name": "S4.2XLARGE16"}}
                    ],
                    "proxy_port": 10000,
                    "proxy_version": "0.82.10",
                    "auto_cleanup_old_proxies": true
                }
            ]
        }
        """
        from backend.flow.engine.bamboo.scene.mysql.mysql_proxy_rescue_flow import MySQLProxyRescueFlow

        flow = MySQLProxyRescueFlow(root_id=self.root_id, data=self.ticket_data)
        flow.rescue_proxy_flow()

    def cluster_standardize(self):
        flow = MySQLStandardizeFlow(root_id=self.root_id, data=self.ticket_data)
        flow.new_bill()

    def dbha_autofix_register_scene(self):
        """
        mysql 自愈
        只是把自愈信息入库
        """
        flow = MySQLDBHAAFEventRegisterFlow(root_id=self.root_id, data=self.ticket_data)
        flow.autofix_register()

    def dbha_autofix_repair_replicate_scene(self):
        flow = MySQLDBHAAFRepairROSlaveReplicateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.do_repair()

    def mysql_rename_database_scene(self):
        """
        tendbsingle 和 tendbha db 重命名
        """
        flow = MySQLRenameDatabaseFlow(
            root_id=self.root_id, data=self.ticket_data  # , cluster_type=ClusterType.TenDBSingle.value
        )
        flow.rename_database()

    def mysql_failover_scene(self):
        flow = FailoverDrillFlow(root_id=self.root_id, data=self.ticket_data)
        flow.failover_drill()

    def mysql_partition_scene_v2(self):
        flow = MysqlPartitionV2Flow(root_id=self.root_id, data=self.ticket_data)
        flow.mysql_partition_v2_flow()

    def mysql_clone_cluster_scene(self):
        """
        MySQL 集群克隆 flow 编排

        将源集群的数据克隆到已存在的目标集群，主要步骤包括：
        1. 前置校验：版本和字符集一致性校验、目标集群空集群校验
        2. 数据恢复：从源集群备份恢复数据到目标集群的 master 和 slave
        3. 人工确认后断开同步：目标集群 master 执行 reset slave all 断开与源集群的同步关系

        ticket_data 参数结构体样例:
        {
            "uid": "2022051612120001",
            "created_by": "xxx",
            "bk_biz_id": "152",
            "backup_source": "REMOTE",  # REMOTE 或 LOCAL，默认 REMOTE
            "infos": [
                {
                    "cluster_ids": [1, 2, 3],  # 源集群ID列表
                    "dest_cluster_id": 100,    # 目标集群ID
                }
            ]
        }

        注意事项：
        - 源集群和目标集群的版本和字符集必须一致
        - 目标集群必须为空集群（不含用户数据库）
        """
        flow = MySQLCloneClusterFlow(root_id=self.root_id, ticket_data=self.ticket_data)
        flow.clone_cluster_flow()

    def mysql_dts_cluster_apply_scene(self):
        flow = MysqlDtsClusterApplyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def mysql_dts_cluster_destroy_scene(self):
        flow = MysqlDtsClusterDestroyFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def mysql_dts_cluster_reinstall_scene(self):
        flow = MysqlDtsClusterReinstallFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    @revoke_with(MysqlDtsMigrateRevokeFlow)
    @validates_with(MysqlDtsMigrateFlowValidator)
    def mysql_to_mysql_migrate_scene(self):
        flow = MysqlToMysqlMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    @revoke_with(MysqlDtsMigrateRevokeFlow)
    @validates_with(MysqlDtsMigrateFlowValidator)
    def mysql_ha_to_cluster_migrate_scene(self):
        flow = MysqlHaToClusterMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def mysql_dts_export_schema_scene(self):
        # 导出表结构：前端直接触发，独立 flow 不与迁移流程串联
        flow = MysqlDtsExportSchemaFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    @revoke_with(MysqlDtsMigrateRevokeFlow)
    @validates_with(MysqlDtsMigrateFlowValidator)
    def mysql_rename_migrate_scene(self):
        flow = MysqlRenameMigrateFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def mysql_dts_precheck_scene(self):
        flow = MysqlDtsPrecheckFlow(root_id=self.root_id, data=self.ticket_data)
        flow.run_flow()

    def sync_to_spider_checksum_scene(self):
        flow = SyncToSpiderChecksumFlow(root_id=self.root_id, data=self.ticket_data)
        flow.checksum_flow()
