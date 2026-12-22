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

import copy
import logging
import pathlib
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Dict, Optional

from django.db.models import Q
from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _

from backend import env
from backend.components.dbresource.client import DBResourceApi
from backend.configuration.constants import MYSQL_DATA_RESTORE_TIME, DBType
from backend.db_dirty.constants import MachineEventType
from backend.db_meta.enums import ClusterType, InstanceInnerRole, VersionPhase
from backend.db_meta.enums.comm import SystemTagEnum
from backend.db_meta.models import Cluster
from backend.db_package.exceptions import DBPackageBaseException
from backend.db_package.models import Package
from backend.db_periodic_task.models import MySQLBackupRecoverTask, TaskStatus
from backend.db_services.cmdb.biz import get_or_create_resource_module, get_resource_biz
from backend.db_services.ipchooser.constants import BkOsType
from backend.flow.consts import DBA_ROOT_USER, MediumEnum, MysqlVersionToDBBackupForMap, RollbackType
from backend.flow.engine.bamboo.scene.common.builder import Builder, Conditions, SubBuilder
from backend.flow.engine.bamboo.scene.common.machine_os_init import insert_host_event
from backend.flow.engine.bamboo.scene.mysql.common.domain_util import generate_valid_domain
from backend.flow.engine.bamboo.scene.mysql.common.get_master_config import get_cluster_config
from backend.flow.engine.bamboo.scene.mysql.common.mysql_restore_download_sub_flow import (
    mysql_restore_download_sub_flow,
)
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import DeployPeripheralToolsDepart
from backend.flow.engine.bamboo.scene.mysql.mysql_single_apply_flow import MySQLSingleApplyFlow
from backend.flow.engine.bamboo.scene.mysql.mysql_single_destroy_flow import MySQLSingleDestroyFlow
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.delay import DelayComponent
from backend.flow.plugins.components.collections.common.external_service import ExternalServiceComponent
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.flow.plugins.components.collections.common.sa_idle_check import CheckMachineIdleComponent
from backend.flow.plugins.components.collections.common.transfer_host_service import TransferHostServiceComponent
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.exec_switch_for_source_act import (
    ExecRollbackActForSourceComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_backup_recovery_exercise import (
    MySQLBackupRecoverTaskMetaComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_exercise_binlog_query import (
    MysqlExerciseBinlogDownloadComponent,
    MysqlExerciseBinlogQueryComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_os_init import (
    CleanDataBakDirComponent,
    CleanDbExporterComponent,
)
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.act_payload.mysql.peripheraltools import PeripheralToolsPayload
from backend.flow.utils.mysql.common.mysql_cluster_info import get_version_and_charset
from backend.flow.utils.mysql.mysql_act_dataclass import (
    DownloadBackupFileKwargs,
    DownloadMediaKwargs,
    ExecActuatorKwargs,
)
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import MySQLRollbackExerciseContext
from backend.utils.time import datetime2str, str2datetime

logger = logging.getLogger("flow")

# V2 备份介质取自 version_series.name=beta（非 latest）；优先 alpha，无则兼容 release
_BACKUP_VERSION_SERIES_NAME = "beta"
_BACKUP_PHASE_PRIORITY = [VersionPhase.ALPHA.value, VersionPhase.RELEASE.value]
# 演练 binlog 前滚固定窗口：备份结束时间 + 1 小时
EXERCISE_BINLOG_WINDOW = timedelta(hours=1)


def calc_exercise_binlog_rollback_time(backup_end_time) -> str:
    """前滚终点 = 全备结束时间 + 固定 1 小时窗口。"""
    if not backup_end_time:
        return ""
    return datetime2str(str2datetime(backup_end_time) + EXERCISE_BINLOG_WINDOW)


def _get_v2_package_by_phase(
    db_type: str,
    pkg_type: str,
    phase: str,
    permit_os_type: str = BkOsType.LINUX.value,
) -> Optional[Package]:
    """
    获取指定数据库类型、介质类型和版本阶段（phase）的 V2 备份介质包

    逻辑说明：
    - 根据给定的 db_type、pkg_type、phase 检索可用、并启用的备份包，限定 version_series 名称为 beta
    - 默认按 permit_os_type=Linux 过滤介质包
    - 若存在多个备份包，优先选择 full_version 数值最大者；
      同一版本时，优先选择 recommend 和 priority 高的包

    返回：
    - 若找到符合条件的 Package 实例则返回，否则返回 None
    """
    packages = list(
        Package.objects.filter(
            enable=True,
            permit_os_type=permit_os_type,
            db_version__phase=phase,
            db_version__enable=True,
            db_version__version_series__name=_BACKUP_VERSION_SERIES_NAME,
            db_version__version_series__distribution__db_type=db_type,
            db_version__version_series__distribution__pkg_type=pkg_type,
        ).select_related("db_version")
    )
    if not packages:
        return None
    # 按 full_version 数值比较取最大版本，recommend/priority 作为同版本时的 tiebreaker
    return max(
        packages,
        key=lambda pkg: (pkg.db_version.full_version_n, pkg.db_version.recommend, pkg.priority),
    )


def _resolve_v2_backup_package(db_type: str, pkg_type: str, permit_os_type: str = BkOsType.LINUX.value) -> Package:
    for phase in _BACKUP_PHASE_PRIORITY:
        pkg = _get_v2_package_by_phase(db_type, pkg_type, phase, permit_os_type=permit_os_type)
        if pkg:
            logger.info(
                _("V2 备份包命中 series={}, phase={}, pkg_type={}, package_id={}").format(
                    _BACKUP_VERSION_SERIES_NAME, phase, pkg_type, pkg.id
                )
            )
            return pkg
    raise DBPackageBaseException(
        _("未找到 V2 备份介质: series={}, pkg_type={}, permit_os_type={}").format(
            _BACKUP_VERSION_SERIES_NAME, pkg_type, permit_os_type
        )
    )


class MySQLRollbackExerciseFlow(object):
    """
    MySQL Rollback Exercise Flow

    This class implements the complete workflow for MySQL database rollback exercise.
    It handles the following operations:
    1. Deploying a temporary MySQL instance for rollback testing
    2. Restoring backup data to the temporary instance
    3. Verifying the rollback results
    4. Cleaning up resources after exercise

    The workflow consists of multiple sub-pipelines executed in sequence:
    - MySQL instance deployment
    - Backup data restoration
    - Resource cleanup
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        Initialize the rollback exercise flow

        Args:
            root_id (str): Unique identifier for the workflow instance
            data (Dict): Ticket data containing rollback parameters:
                {
                    "ticket_type": "MYSQL_ROLLBACK_EXERCISE",  # Ticket type identifier
                    "exercise_cluster_id": 1,  # ID of cluster to rollback
                    "backup_id": "xxx",  # Backup ID to restore from
                    "rollback_host": {  # Target host for rollback exercise
                        "ip": "127.0.0.1",  # IP address
                        "bk_host_id": 1212,  # Host ID in CMDB
                        "bk_cloud_id": 0  # Cloud area ID
                    },
                    "bk_biz_id": 123,  # Target business ID
                    "backupinfo": {},  # Backup metadata
                    "labels": [""]  # Resource labels
                }
        """
        self.root_id = root_id
        self.ticket_data = data
        self.data = {}
        self.rollback_port = 20000
        self.rollback_host = self.ticket_data["rollback_host"]
        self.rollback_to_bk_biz_id = self.ticket_data["bk_biz_id"]
        self.labels = self.ticket_data.get("labels", [])
        self.pause_after_restore = self.ticket_data.get("pause_after_restore", False)

    def run(self):
        """
        Execute the complete rollback exercise workflow

        The workflow consists of the following steps:
        1. Prepare temporary MySQL instance:
            - Get cluster metadata
            - Generate unique cluster name
            - Prepare installation parameters
            - Deploy temporary MySQL instance

        2. Perform backup restoration:
            - Create backup directory
            - Restore backup data
            - Update task status

        3. Clean up resources:
            - Destroy temporary instance
            - Return host to resource pool
            - Update final task status

        The workflow uses Bamboo pipeline to orchestrate all steps with proper
        error handling and status tracking.
        """
        pipeline = Builder(
            root_id=self.root_id,
            data=copy.deepcopy(self.ticket_data),
        )
        sub_flow = self.build_rollback_exercise_flow()
        pipeline.add_sub_pipeline(sub_flow)
        # run pipeline
        pipeline.run_pipeline(init_trans_data_class=MySQLRollbackExerciseContext())

    def build_rollback_exercise_flow(self):
        sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.ticket_data))
        cluster_class = Cluster.objects.get(id=self.ticket_data["exercise_cluster_id"])
        if cluster_class.cluster_type == ClusterType.TenDBCluster.value:
            shard0 = cluster_class.tendbclusterstorageset_set.filter(shard_id=0).first()
            master = shard0.storage_instance_tuple.ejector
        else:
            filters = Q(
                cluster__cluster_type=ClusterType.TenDBSingle.value, instance_inner_role=InstanceInnerRole.ORPHAN.value
            )
            filters = filters | Q(
                cluster__cluster_type=ClusterType.TenDBHA.value, instance_inner_role=InstanceInnerRole.MASTER.value
            )
            master = cluster_class.storageinstance_set.filter(filters).first()
        self.data = copy.deepcopy(self.ticket_data)
        self.data["bk_cloud_id"] = cluster_class.bk_cloud_id
        self.data["db_module_id"] = cluster_class.db_module_id
        self.data["time_zone"] = cluster_class.time_zone
        self.data["created_by"] = self.ticket_data["created_by"]
        self.data["module"] = cluster_class.db_module_id
        self.data["ticket_type"] = self.ticket_data["ticket_type"]
        self.data["uid"] = self.ticket_data["uid"]
        self.data["city"] = cluster_class.region
        self.data["package"] = Package.get_latest_package(
            version=cluster_class.major_version, pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
        ).name
        self.data["charset"], self.data["db_version"] = get_version_and_charset(
            cluster_class.bk_biz_id,
            db_module_id=self.data["db_module_id"],
            cluster_type=cluster_class.cluster_type,
        )
        install_ticket = copy.deepcopy(self.data)
        datetime_str = datetime.strftime(datetime.now(), "%Y%m%d%H%M%S%f")
        cluster_name = "{}-{}".format(cluster_class.name, datetime_str).replace("_", "")
        if len(cluster_name) > 48:
            cluster_name = get_random_string(24)

        # 生成符合规则的域名
        master_domain = generate_valid_domain(cluster_name, prefix="rb", suffix="db", max_length=48)

        install_ticket["start_mysql_port"] = self.rollback_port
        install_ticket["inst_num"] = 1
        install_ticket["ticket_type"] = self.ticket_data["ticket_type"]
        sql = """show global variables where Variable_name in ('sql_mode','max_allowed_packet','lower_case_table_names',
        'innodb_strict_mode','max_heap_table_size','tmp_table_size','character_set_server','collation_server',
        'default_storage_engine','default-storage-engine','log_bin_trust_function_creators','innodb_large_prefix',
        'innodb_file_format','innodb_default_row_format')"""
        old_instance_configs = get_cluster_config(cluster_class, query_cmds=sql)
        install_ticket["apply_infos"] = [
            {
                "new_ip": self.rollback_host,
                "old_instance_configs": {str(self.rollback_port): old_instance_configs},
                "clusters": [{"name": cluster_name, "master": master_domain}],
            }
        ]
        # 初始化安装mysql
        sub_pipeline.add_sub_pipeline(
            MySQLSingleApplyFlow(root_id=self.root_id, data=install_ticket).deploy_mysql_single_flow(
                origin_cluster_domain=cluster_class.immute_domain,
                with_collect_sysinfo=False,
                with_push_config=False,
                with_exporter_config=False,
                skip_add_domain=True,
                skip_install_bk_plugin=True,
                # 演练临时实例不接入 dbha，标准化子流程去掉「探针升级」
                with_probe=False,
                builtin_cluster_tags=(SystemTagEnum.EXERCISE,),
            )
        )
        sub_pipeline.add_sub_pipeline(self._build_reinstall_v2_dbbackup_subflow(cluster_class))
        # 屏蔽告警
        sub_pipeline.add_act(
            act_name=_("屏蔽集群 {} 告警12小时").format(cluster_class.name),
            act_component_code=AddAlarmShieldComponent.code,
            kwargs={
                "duration_seconds": 12 * 3600,
                "description": _("集群 {} MySQL回档演练操作").format(cluster_class.immute_domain),
                "dimensions": [
                    {
                        "name": "instance_host",
                        "values": [self.rollback_host["ip"]],
                    }
                ],
            },
        )
        # 更新任务状态
        sub_pipeline.add_act(
            act_name=_("更新演练任务状态"),
            act_component_code=MySQLBackupRecoverTaskMetaComponent.code,
            kwargs={
                "task_id": self.root_id,
                "task_status": TaskStatus.DEPLOY_SUCCESS,
                "update_recover_time": False,
            },
        )
        my_cluster = {
            "bk_cloud_id": cluster_class.bk_cloud_id,
            "databases": ["*"],
            "tables": ["*"],
            "databases_ignore": [],
            "tables_ignore": [],
            "charset": self.data["charset"],
            "change_master": False,
            "cluster_type": cluster_class.cluster_type,
            "file_target_path": "/data/dbbak/{}/{}".format(self.root_id, master.port),
            "skip_local_exists": True,
            "rollback_ip": self.rollback_host["ip"],
            "rollback_port": self.rollback_port,
            "rollback_type": self.ticket_data.get("rollback_type", RollbackType.REMOTE_AND_BACKUPID),
        }
        # 创建目录
        exec_act_kwargs = ExecActuatorKwargs(
            bk_cloud_id=cluster_class.bk_cloud_id,
            cluster_type=None,
            cluster=my_cluster,
        )
        exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.mysql_mkdir_dir.__name__
        exec_act_kwargs.exec_ip = self.rollback_host["ip"]
        sub_pipeline.add_act(
            act_name=_("创建目录 {}".format(my_cluster["file_target_path"])),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(exec_act_kwargs),
        )
        backup_info = self.data.get("backup_record", {})
        backup_download_node_ids = []
        download_sub = mysql_restore_download_sub_flow(
            root_id=self.root_id,
            uid=self.ticket_data["uid"],
            bk_cloud_id=cluster_class.bk_cloud_id,
            file_target_path=my_cluster["file_target_path"],
            task_ids=backup_info["task_ids"],
            dest_ips=[my_cluster["rollback_ip"]],
            source_ip=None,
            download_node_ids=backup_download_node_ids,
        )
        sub_pipeline.add_sub_pipeline(sub_flow=download_sub)
        # 恢复数据
        my_cluster["change_master"] = False
        my_cluster["backupinfo"] = backup_info
        my_cluster["recover_binlog"] = False
        exec_act_kwargs = ExecActuatorKwargs(
            bk_cloud_id=cluster_class.bk_cloud_id,
            cluster_type=cluster_class.cluster_type,
            cluster=copy.deepcopy(my_cluster),
            job_timeout=MYSQL_DATA_RESTORE_TIME,
            exec_ip=my_cluster["rollback_ip"],
            get_mysql_payload_func=MysqlActPayload.get_rollback_data_restore_payload.__name__,
        )
        source_act = sub_pipeline.add_act(
            act_name=_("恢复数据 {}").format(my_cluster["rollback_ip"]),
            act_component_code=ExecRollbackActForSourceComponent.code,
            kwargs=asdict(exec_act_kwargs),
            write_payload_var="rollback_error_info",
            error_ignorable=True,
            extend=False,
        )

        my_cluster["backup_time"] = backup_info.get("backup_time") or backup_info.get("backup_consistent_time")
        my_cluster["rollback_time"] = calc_exercise_binlog_rollback_time(backup_info.get("backup_end_time"))
        success_act = self._build_binlog_forward_subflow(cluster_class, my_cluster, backup_info)
        failed_act = self._add_task_status_act(sub_pipeline, _("更新演练任务状态为失败"), TaskStatus.RECOVER_FAILED)

        # 添加条件网关：根据回档执行结果选择不同分支
        sub_pipeline.add_conditional_subs(
            source_act=source_act,
            conditions=[
                Conditions(act_object=success_act, express="==0"),
                Conditions(act_object=failed_act, express="==1"),
            ],
            conditions_param="rollback_code",
            name=_("判断恢复数据状态"),
        )
        if self.pause_after_restore:
            sub_pipeline.add_act(
                act_name=_("暂停"),
                act_component_code=PauseComponent.code,
                kwargs={},
            )
        # 回档成功,回收资源
        uninstall_data = copy.deepcopy(self.data)
        uninstall_data["force"] = True
        sub_pipeline.add_sub_pipeline(
            MySQLSingleDestroyFlow(root_id=self.root_id, data=uninstall_data).destroy_mysql_single_subflow(
                ip=self.rollback_host["ip"],
                port=self.rollback_port,
                bk_cloud_id=cluster_class.bk_cloud_id,
                domain=master_domain,
                bk_biz_id=self.rollback_to_bk_biz_id,
                skip_clean_surrounding_config=True,
                skip_send_db_actuator_package=True,
            )
        )
        # clean db exporter
        sub_pipeline.add_act(
            act_name=_("清理 db exporter"),
            act_component_code=CleanDbExporterComponent.code,
            kwargs={
                "bk_biz_id": get_resource_biz(),
                "bk_cloud_id": self.rollback_host["bk_cloud_id"],
                "exec_ip": self.rollback_host["ip"],
            },
        )
        # 延迟100秒/等待节点管理异步任务执行完成
        sub_pipeline.add_act(
            act_name=_("延迟100秒/等待节点管理异步任务执行完成"),
            act_component_code=DelayComponent.code,
            kwargs={
                "delay_seconds": 100,
            },
        )

        # 清理备份目录前先通过标准运维确认临时主机已空闲
        if env.SA_CHECK_TEMPLATE_ID:
            sub_pipeline.add_act(
                act_name=_("sa空闲检查[{}]").format(self.rollback_host["ip"]),
                act_component_code=CheckMachineIdleComponent.code,
                kwargs={
                    "ips": [self.rollback_host["ip"]],
                    "bk_cloud_id": self.rollback_host["bk_cloud_id"],
                    "bk_biz_id": get_resource_biz(),
                },
            )

        # 清理数据备份目录
        sub_pipeline.add_act(
            act_name=_("清理数据备份目录"),
            act_component_code=CleanDataBakDirComponent.code,
            kwargs={
                "bk_biz_id": get_resource_biz(),
                "bk_cloud_id": self.rollback_host["bk_cloud_id"],
                "exec_ip": self.rollback_host["ip"],
            },
        )
        # 转移模块到对应业务的资源池
        sub_pipeline.add_act(
            act_name=_("主机转移至资源池空闲模块"),
            act_component_code=TransferHostServiceComponent.code,
            kwargs={
                "bk_biz_id": get_resource_biz(),
                "bk_module_ids": [get_or_create_resource_module()],
                "bk_host_ids": [self.rollback_host["bk_host_id"]],
                "update_host_properties": {"dbm_meta": [], "need_monitor": False, "update_operator": False},
            },
        )
        # 机器归还到资源池
        import_data = {
            "resource_type": "mysql",
            "for_biz": self.rollback_to_bk_biz_id,
            "bk_biz_id": get_resource_biz(),
            "hosts": [
                {
                    "ip": self.rollback_host["ip"],
                    "host_id": self.rollback_host["bk_host_id"],
                    "bk_cloud_id": self.rollback_host["bk_cloud_id"],
                }
            ],
            "labels": self.labels,
            "operator": "system",
            "event": MachineEventType.ReturnTerminate,
        }
        sub_pipeline.add_act(
            act_name=_("机器归还到资源池"),
            act_component_code=ExternalServiceComponent.code,
            kwargs={
                "params": import_data,
                "api_import_path": DBResourceApi.__module__,
                "api_import_module": "DBResourceApi",
                "api_call_func": "resource_import",
                "success_callback_path": f"{insert_host_event.__module__}.{insert_host_event.__name__}",
            },
        )
        # # 解除告警屏蔽
        # pipeline.add_act(
        #     act_name=_("解除告警屏蔽"),
        #     act_component_code=DisableAlarmShieldComponent.code,
        #     kwargs={},
        # )
        self._save_exercise_timing_nodes(backup_download_node_ids, source_act.id)
        return sub_pipeline.build_sub_process(sub_name=_("{}回档演练".format(cluster_class.immute_domain)))

    def _add_task_status_act(self, pipeline, act_name, task_status, extend=False, update_recover_time=True):
        kwargs = {
            "task_id": self.root_id,
            "task_status": task_status,
            "root_id": self.root_id,
        }
        if not update_recover_time:
            kwargs["update_recover_time"] = False
        return pipeline.add_act(
            act_name=act_name,
            act_component_code=MySQLBackupRecoverTaskMetaComponent.code,
            kwargs=kwargs,
            extend=extend,
        )

    def _save_exercise_timing_nodes(self, backup_download_node_ids, recover_node_id):
        if not backup_download_node_ids:
            logger.warning(_("演练未收集到全备下载步骤，不记录下载耗时，root_id={}").format(self.root_id))
        MySQLBackupRecoverTask.objects.filter(task_id=self.root_id).update(
            exercise_timing_nodes={
                "backup_download_node_ids": backup_download_node_ids,
                "recover_node_id": recover_node_id or "",
            }
        )

    def _build_binlog_apply_subflow(self, cluster_class: Cluster, my_cluster: dict):
        apply_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.ticket_data))
        exec_act_kwargs = ExecActuatorKwargs(
            bk_cloud_id=cluster_class.bk_cloud_id,
            cluster_type=cluster_class.cluster_type,
            cluster=copy.deepcopy(my_cluster),
            job_timeout=MYSQL_DATA_RESTORE_TIME,
            exec_ip=my_cluster["rollback_ip"],
            get_mysql_payload_func=MysqlActPayload.tendb_recover_binlog_payload.__name__,
        )
        apply_act = apply_pipeline.add_act(
            act_name=_("前滚binlog {}").format(my_cluster["rollback_ip"]),
            act_component_code=ExecRollbackActForSourceComponent.code,
            kwargs=asdict(exec_act_kwargs),
            error_ignorable=True,
            extend=False,
        )
        apply_ok = self._add_task_status_act(
            apply_pipeline, _("更新演练任务状态为成功"), TaskStatus.RECOVER_SUCCESS, update_recover_time=False
        )
        apply_fail = self._add_task_status_act(
            apply_pipeline, _("更新演练任务状态为binlog apply失败"), TaskStatus.BINLOG_APPLY_FAILED
        )
        apply_pipeline.add_conditional_subs(
            source_act=apply_act,
            conditions=[
                Conditions(act_object=apply_ok, express="==0"),
                Conditions(act_object=apply_fail, express="==1"),
            ],
            conditions_param="rollback_code",
            name=_("判断binlog apply状态"),
        )
        return apply_pipeline.build_sub_process(sub_name=_("binlog apply"))

    def _build_binlog_download_subflow(self, cluster_class: Cluster, my_cluster: dict):
        download_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.ticket_data))
        download_act = download_pipeline.add_act(
            act_name=_("下载演练binlog {}").format(my_cluster["rollback_ip"]),
            act_component_code=MysqlExerciseBinlogDownloadComponent.code,
            kwargs=asdict(
                DownloadBackupFileKwargs(
                    bk_cloud_id=cluster_class.bk_cloud_id,
                    task_ids=[],
                    dest_ip=my_cluster["rollback_ip"],
                    dest_dir=my_cluster["file_target_path"],
                    reason="download binlog for mysql rollback exercise",
                )
            ),
            error_ignorable=True,
            extend=False,
        )
        download_fail = self._add_task_status_act(
            download_pipeline, _("更新演练任务状态为binlog准备失败"), TaskStatus.BINLOG_PREPARE_FAILED
        )
        apply_sub = self._build_binlog_apply_subflow(cluster_class, my_cluster)
        download_pipeline.add_conditional_subs(
            source_act=download_act,
            conditions=[
                Conditions(act_object=apply_sub, express="==0"),
                Conditions(act_object=download_fail, express="==1"),
            ],
            conditions_param="binlog_download_code",
            name=_("判断binlog下载状态"),
        )
        return download_pipeline.build_sub_process(sub_name=_("下载并前滚binlog"))

    def _build_binlog_forward_subflow(self, cluster_class: Cluster, my_cluster: dict, backup_info: dict):
        success_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.ticket_data))
        query_act = success_pipeline.add_act(
            act_name=_("查询演练窗口binlog"),
            act_component_code=MysqlExerciseBinlogQueryComponent.code,
            kwargs={
                "cluster_id": cluster_class.id,
                "backup_info": backup_info,
                "backup_time": my_cluster.get("backup_time"),
                "rollback_time": my_cluster.get("rollback_time"),
            },
            write_payload_var="rollback_error_info",
            error_ignorable=True,
            extend=False,
        )
        query_fail = self._add_task_status_act(
            success_pipeline, _("更新演练任务状态为binlog准备失败"), TaskStatus.BINLOG_PREPARE_FAILED
        )
        download_sub = self._build_binlog_download_subflow(cluster_class, my_cluster)
        success_pipeline.add_conditional_subs(
            source_act=query_act,
            conditions=[
                Conditions(act_object=download_sub, express="==0"),
                Conditions(act_object=query_fail, express="==1"),
            ],
            conditions_param="binlog_query_code",
            name=_("判断binlog查询状态"),
        )
        return success_pipeline.build_sub_process(sub_name=_("全备恢复成功后前滚binlog"))

    def _build_reinstall_v2_dbbackup_subflow(self, cluster_class: Cluster):
        backup_pkg_type = MysqlVersionToDBBackupForMap[self.data["db_version"]]
        backup_pkg = _resolve_v2_backup_package(DBType.MySQL.value, backup_pkg_type)
        rollback_ip = self.rollback_host["ip"]

        sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
        sub_pipeline.add_act(
            act_name=_("下发V2备份介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster_class.bk_cloud_id,
                    exec_ip=rollback_ip,
                    file_list=[f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{backup_pkg.path}"],
                )
            ),
        )
        sub_pipeline.add_act(
            act_name=_("重装备份程序 {}").format(rollback_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    exec_ip=[rollback_ip],
                    run_as_system_user=DBA_ROOT_USER,
                    payload_class=PeripheralToolsPayload.payload_class_path(),
                    get_mysql_payload_func=PeripheralToolsPayload.deploy_binary.__name__,
                    bk_cloud_id=cluster_class.bk_cloud_id,
                    cluster={
                        "departs": [DeployPeripheralToolsDepart.MySQLDBBackup],
                        "dbbackup_pkg_override": {
                            "pkg": pathlib.Path(backup_pkg.path).name,
                            "pkg_md5": backup_pkg.md5,
                        },
                    },
                )
            ),
        )
        return sub_pipeline.build_sub_process(sub_name=_("重装 V2 备份程序"))
