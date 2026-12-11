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
import logging.config
from dataclasses import asdict
from datetime import datetime
from typing import Dict, Optional

from django.db.models import Q
from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceInnerRole, InstancePhase, InstanceRole, InstanceStatus
from backend.db_meta.models import Cluster, StorageInstanceTuple
from backend.db_package.models import Package
from backend.flow.consts import MediumEnum, MySQLBackupTypeEnum
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mysql.common.get_master_config import get_cluster_config
from backend.flow.engine.bamboo.scene.mysql.common.mysql_resotre_data_sub_flow import (
    change_master_by_master_status,
    tendbha_rollback_data_sub_flow,
)
from backend.flow.engine.bamboo.scene.mysql.mysql_single_apply_flow import MySQLSingleApplyFlow
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.disable_alarm_shield import DisableAlarmShieldComponent
from backend.flow.plugins.components.collections.mysql.mysql_check_processlist import MySQLCheckProcesslistComponent
from backend.flow.plugins.components.collections.mysql.mysql_check_slave_delay import MySQLCheckSlaveDelayComponent
from backend.flow.plugins.components.collections.mysql.mysql_db_meta import MySQLDBMetaComponent
from backend.flow.plugins.components.collections.mysql.mysql_rds_execute import MySQLExecuteRdsComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.common.mysql_cluster_info import get_version_and_charset
from backend.flow.utils.mysql.mysql_act_dataclass import (
    CheckSlaveStatusKwargs,
    DBMetaOPKwargs,
    DownloadMediaKwargs,
    ExecActuatorKwargs,
    ExecuteRdsKwargs,
)
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import ClusterInfoContext
from backend.flow.utils.mysql.mysql_db_meta import MySQLDBMeta

logger = logging.getLogger("flow")


class MySQLRollbackDataFlow(object):
    """
    mysql 定点回档
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表，是dict格式
        """
        self.root_id = root_id
        self.ticket_data = data
        self.data = {}

    def rollback_data_flow(self):
        """
        tendbHa tendbCluster 回档数据,回档到的目标集群没安装周边
        增加单据临时ADMIN账号的添加和删除逻辑
        """
        cluster_ids = [i["cluster_id"] for i in self.ticket_data["infos"]]
        mysql_restore_slave_pipeline = Builder(
            root_id=self.root_id,
            data=copy.deepcopy(self.ticket_data),
            need_random_pass_cluster_ids=list(set(cluster_ids)),
        )
        sub_pipeline_list = []
        for info in self.ticket_data["infos"]:
            self.data = copy.deepcopy(info)
            cluster_class = Cluster.objects.get(id=self.data["cluster_id"])
            filters = Q(
                cluster__cluster_type=ClusterType.TenDBSingle.value, instance_inner_role=InstanceInnerRole.ORPHAN.value
            )
            filters = filters | Q(
                cluster__cluster_type=ClusterType.TenDBHA.value, instance_inner_role=InstanceInnerRole.MASTER.value
            )
            master = cluster_class.storageinstance_set.get(filters)
            self.data["bk_biz_id"] = cluster_class.bk_biz_id
            self.data["bk_cloud_id"] = cluster_class.bk_cloud_id
            self.data["db_module_id"] = cluster_class.db_module_id
            self.data["time_zone"] = cluster_class.time_zone
            self.data["created_by"] = self.ticket_data["created_by"]
            self.data["module"] = cluster_class.db_module_id
            self.data["ticket_type"] = self.ticket_data["ticket_type"]
            self.data["cluster_type"] = cluster_class.cluster_type
            self.data["uid"] = self.ticket_data["uid"]
            self.data["city"] = cluster_class.region
            self.data["package"] = Package.get_latest_package(
                version=cluster_class.major_version, pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
            ).name
            self.data["db_version"] = cluster_class.major_version
            self.data["force"] = info.get("force", False)
            self.data["charset"], self.data["db_version"] = get_version_and_charset(
                self.data["bk_biz_id"],
                db_module_id=self.data["db_module_id"],
                cluster_type=self.data["cluster_type"],
            )
            sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
            install_ticket = copy.deepcopy(self.data)
            datetime_str = datetime.strftime(datetime.now(), "%Y%m%d%H%M%S%f")
            cluster_name = "{}-{}".format(cluster_class.name.replace("_", "-"), datetime_str)
            if len(cluster_name) > 48:
                cluster_name = get_random_string(24)
            master_domain = "tmpdb.{}.dba.db".format(cluster_name)
            install_ticket["start_mysql_port"] = master.port
            install_ticket["inst_num"] = 1
            install_ticket["ticket_type"] = self.ticket_data["ticket_type"]
            sql = """show global variables where Variable_name in ('sql_mode','max_allowed_packet','lower_case_table_names',
            'innodb_strict_mode','max_heap_table_size','tmp_table_size','character_set_server','collation_server',
            'default_storage_engine','default-storage-engine')"""
            old_instance_configs = get_cluster_config(cluster_class, query_cmds=sql)
            install_ticket["apply_infos"] = [
                {
                    "new_ip": self.data["bk_rollback"],
                    "old_instance_configs": {str(master.port): old_instance_configs},
                    "clusters": [{"name": cluster_name, "master": master_domain}],
                }
            ]
            # 增加可用区改造需要的元数据字段
            # 临时集群的机器是手动在资源池选择的，理论上没有地域和可用区的约束可言，回填默认值
            install_ticket["bk_cloud_region"] = "default"
            install_ticket["bk_cloud_zone_list"] = []

            sub_pipeline.add_sub_pipeline(
                MySQLSingleApplyFlow(root_id=self.root_id, data=install_ticket).deploy_mysql_single_flow()
            )
            #  todo 后续改版这里页面只需要指定backup_id,不需要传整个备份信息。这里兼容原本的。
            backup_id = self.data.get("backup_id", None)
            if backup_id is None or backup_id == "":
                backup_id = self.data.get("backupinfo", {}).get("backup_id", None)
            cluster_info = {
                "name": cluster_class.name,
                "cluster_id": cluster_class.id,
                "cluster_type": cluster_class.cluster_type,
                "bk_biz_id": cluster_class.bk_biz_id,
                "bk_cloud_id": cluster_class.bk_cloud_id,
                "db_module_id": cluster_class.db_module_id,
                "databases": self.data["databases"],
                "tables": self.data["tables"],
                "databases_ignore": self.data["databases_ignore"],
                "tables_ignore": self.data["tables_ignore"],
                "charset": self.data["charset"],
                "change_master": False,
                "file_target_path": "/data/dbbak/{}/{}".format(self.root_id, master.port),
                "skip_local_exists": True,
                "name_regex": "^.+{}\\.\\d+(\\..*)*$".format(master.port),
                "rollback_time": self.data["rollback_time"],
                "backup_id": backup_id,
                "rollback_type": self.data["rollback_type"],
                "rollback_ip": self.data["rollback_ip"],
                "rollback_port": master.port,
                "backend_port": master.port,
                "master_port": master.port,
                "master_ip": master.machine.ip,
            }
            sub_pipeline.add_act(
                act_name=_("屏蔽告警24小时"),
                act_component_code=AddAlarmShieldComponent.code,
                kwargs={
                    "duration_seconds": 24 * 3600,
                    "description": cluster_class.immute_domain,
                    "dimensions": [
                        {
                            "name": "instance_host",
                            "values": [self.data["rollback_ip"]],
                        },
                        # {
                        #     "name": "instance_port",
                        #     "values": [master.port],
                        # },
                    ],
                },
            )
            backup_info, rollback_sub_flow = tendbha_rollback_data_sub_flow(
                root_id=self.root_id,
                uid=self.ticket_data["uid"],
                cluster_model=cluster_class,
                cluster_info=copy.deepcopy(cluster_info),
            )
            cluster_info["backupinfo"] = copy.deepcopy(backup_info)
            sub_pipeline.add_sub_pipeline(sub_flow=rollback_sub_flow)
            sub_pipeline.add_act(
                act_name=DisableAlarmShieldComponent.node_name,
                act_component_code=DisableAlarmShieldComponent.code,
                kwargs={},
            )
            sub_pipeline_list.append(sub_pipeline.build_sub_process(sub_name=_("定点恢复")))

        mysql_restore_slave_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipeline_list)
        mysql_restore_slave_pipeline.run_pipeline(init_trans_data_class=ClusterInfoContext(), is_drop_random_user=True)

    def rollback_to_cluster_flow(self):
        """
        定义重建slave节点的流程
        增加单据临时ADMIN账号的添加和删除逻辑
        """
        # cluster_ids = [i["cluster_id"] for i in self.ticket_data["infos"]]
        # cluster_ids.extend(cluster_ids_desc)
        # 只有回档的集群需要创建随机密码
        cluster_ids = [i["rollback_cluster_id"] for i in self.ticket_data["infos"]]
        mysql_restore_slave_pipeline = Builder(
            root_id=self.root_id,
            data=copy.deepcopy(self.ticket_data),
            need_random_pass_cluster_ids=list(set(cluster_ids)),
        )
        #  下发actor
        sub_pipeline_list = []
        for info in self.ticket_data["infos"]:
            self.data = copy.deepcopy(info)
            # 全库回档或者物理备份回档要求stop slave
            all_db_rollback = False
            if (
                self.data["databases"][0] == "*"
                and self.data["tables"][0] == "*"
                and len(self.data["databases_ignore"]) == 0
            ):
                all_db_rollback = True

            cluster_class = Cluster.objects.get(id=self.data["cluster_id"])
            filters = Q(
                cluster__cluster_type=ClusterType.TenDBSingle.value, instance_inner_role=InstanceInnerRole.ORPHAN.value
            )
            filters = filters | Q(
                cluster__cluster_type=ClusterType.TenDBHA.value, instance_inner_role=InstanceInnerRole.MASTER.value
            )
            master = cluster_class.storageinstance_set.get(filters)

            self.data["bk_biz_id"] = cluster_class.bk_biz_id
            self.data["bk_cloud_id"] = cluster_class.bk_cloud_id
            self.data["db_module_id"] = cluster_class.db_module_id
            self.data["module"] = cluster_class.db_module_id
            self.data["time_zone"] = cluster_class.time_zone
            self.data["created_by"] = self.ticket_data["created_by"]
            self.data["ticket_type"] = self.ticket_data["ticket_type"]
            self.data["cluster_type"] = cluster_class.cluster_type
            self.data["uid"] = self.ticket_data["uid"]
            self.data["city"] = cluster_class.region
            self.data["force"] = info.get("force", False)
            self.data["charset"], self.data["db_version"] = get_version_and_charset(
                self.data["bk_biz_id"],
                db_module_id=self.data["db_module_id"],
                cluster_type=self.data["cluster_type"],
            )

            sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
            rollback_class = Cluster.objects.get(id=self.data["rollback_cluster_id"])
            storages = rollback_class.storageinstance_set.all()
            check_connect_list = []
            rollback_pipeline_list = []
            change_master_pipeline_list = []

            for rollback_storage in storages:
                backup_id = self.data.get("backup_id", None)
                if backup_id is None or backup_id == "":
                    backup_id = self.data.get("backupinfo", {}).get("backup_id", None)
                cluster_info = {
                    "name": cluster_class.name,
                    "cluster_id": cluster_class.id,
                    "cluster_type": cluster_class.cluster_type,
                    "bk_biz_id": cluster_class.bk_biz_id,
                    "bk_cloud_id": cluster_class.bk_cloud_id,
                    "db_module_id": cluster_class.db_module_id,
                    "databases": self.data["databases"],
                    "tables": self.data["tables"],
                    "databases_ignore": self.data["databases_ignore"],
                    "tables_ignore": self.data["tables_ignore"],
                    "charset": self.data["charset"],
                    "change_master": False,
                    "file_target_path": "/data/dbbak/{}/{}".format(self.root_id, rollback_storage.port),
                    "skip_local_exists": True,
                    "name_regex": "^.+{}\\.\\d+(\\..*)*$".format(master.port),
                    "rollback_time": self.data["rollback_time"],
                    "backup_id": backup_id,
                    "rollback_type": self.data["rollback_type"],
                    "rollback_ip": rollback_storage.machine.ip,
                    "rollback_port": rollback_storage.port,
                    "backend_port": rollback_storage.port,
                    "master_port": master.port,
                    "master_ip": master.machine.ip,
                }

                check_connect_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
                check_connect_pipeline.add_act(
                    act_name=_("检查链接 {}").format(rollback_storage.ip_port),
                    act_component_code=MySQLCheckProcesslistComponent.code,
                    kwargs=asdict(
                        ExecuteRdsKwargs(
                            bk_cloud_id=cluster_class.bk_cloud_id,
                            instance_ip=rollback_storage.machine.ip,
                            instance_port=rollback_storage.port,
                        )
                    ),
                )
                check_connect_list.append(
                    check_connect_pipeline.build_sub_process(sub_name=_("检查链接 {}".format(rollback_storage.ip_port)))
                )

                exec_act_kwargs = ExecActuatorKwargs(
                    bk_cloud_id=cluster_class.bk_cloud_id,
                    cluster_type=ClusterType.TenDBHA,
                    cluster=copy.deepcopy(cluster_info),
                )

                exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.mysql_mkdir_dir.__name__
                exec_act_kwargs.exec_ip = rollback_storage.machine.ip
                rollback_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
                rollback_pipeline.add_act(
                    act_name=_("下发db-actor到节点"),
                    act_component_code=TransFileComponent.code,
                    kwargs=asdict(
                        DownloadMediaKwargs(
                            bk_cloud_id=rollback_storage.machine.bk_cloud_id,
                            exec_ip=[rollback_storage.machine.ip],
                            file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                        )
                    ),
                )

                if rollback_storage.instance_role in (
                    InstanceRole.BACKEND_REPEATER.value,
                    InstanceRole.BACKEND_SLAVE.value,
                ):
                    rollback_pipeline.add_act(
                        act_name=_("检查主从延迟 {}").format(rollback_storage.ip_port),
                        act_component_code=MySQLCheckSlaveDelayComponent.code,
                        kwargs=asdict(
                            CheckSlaveStatusKwargs(
                                bk_cloud_id=cluster_class.bk_cloud_id,
                                instance_ip=rollback_storage.machine.ip,
                                instance_port=rollback_storage.port,
                            )
                        ),
                    )

                cluster_status = {
                    "phase": InstancePhase.TRANS_STAGE.value,
                    "storage_status": InstanceStatus.RESTORING.value,
                    "storage_id": rollback_storage.id,
                }
                rollback_pipeline.add_act(
                    act_name=_("修改{}状态为:{}".format(rollback_storage.ip_port, InstanceStatus.RESTORING.value)),
                    act_component_code=MySQLDBMetaComponent.code,
                    kwargs=asdict(
                        DBMetaOPKwargs(
                            db_meta_class_func=MySQLDBMeta.tendb_modify_storage_status.__name__,
                            cluster=cluster_status,
                            is_update_trans_data=False,
                        )
                    ),
                )

                #  全库表会回档这里设置停止从库
                if all_db_rollback and rollback_storage.instance_role in (
                    InstanceRole.BACKEND_SLAVE,
                    InstanceRole.BACKEND_REPEATER,
                ):
                    rollback_pipeline.add_act(
                        act_name=_("从库stop slave {}").format(rollback_storage.ip_port),
                        act_component_code=MySQLExecuteRdsComponent.code,
                        kwargs=asdict(
                            ExecuteRdsKwargs(
                                bk_cloud_id=cluster_class.bk_cloud_id,
                                instance_ip=rollback_storage.machine.ip,
                                instance_port=rollback_storage.port,
                                sqls=["stop slave"],
                            )
                        ),
                    )

                backup_info, rollback_sub_flow = tendbha_rollback_data_sub_flow(
                    root_id=self.root_id,
                    uid=self.ticket_data["uid"],
                    cluster_model=cluster_class,
                    cluster_info=copy.deepcopy(cluster_info),
                    all_db_rollback=all_db_rollback,
                )
                cluster_info["backupinfo"] = copy.deepcopy(backup_info)
                rollback_pipeline.add_sub_pipeline(sub_flow=rollback_sub_flow)

                cluster_status = {
                    "phase": InstancePhase.ONLINE.value,
                    "storage_status": InstanceStatus.RUNNING.value,
                    "storage_id": rollback_storage.id,
                }
                rollback_pipeline.add_act(
                    act_name=_("修改{}状态为:{}".format(rollback_storage.ip_port, InstanceStatus.RUNNING.value)),
                    act_component_code=MySQLDBMetaComponent.code,
                    kwargs=asdict(
                        DBMetaOPKwargs(
                            db_meta_class_func=MySQLDBMeta.tendb_modify_storage_status.__name__,
                            cluster=cluster_status,
                            is_update_trans_data=False,
                        )
                    ),
                )
                rollback_pipeline_list.append(
                    rollback_pipeline.build_sub_process(
                        sub_name=_("定点回档到{}:{}".format(rollback_storage.machine.ip, rollback_storage.port))
                    )
                )
                # 针对slave repeater角色的从库。建立复制链路。重置slave>添加复制账号和获取位点>建立主从关系
                backup_type = backup_info.get("backup_type", "")
                change_master_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(self.data))
                change_master_pipeline_mark = False
                if rollback_storage.instance_role in (InstanceRole.BACKEND_SLAVE, InstanceRole.BACKEND_REPEATER):
                    repl_master = StorageInstanceTuple.objects.get(receiver=rollback_storage)
                    if backup_type == MySQLBackupTypeEnum.PHYSICAL.value:
                        repl_cluster = {
                            "target_ip": repl_master.ejector.machine.ip,
                            "target_port": repl_master.ejector.port,
                            "repl_ip": rollback_storage.machine.ip,
                            "repl_port": rollback_storage.port,
                            "change_master_force": True,
                            "bk_cloud_id": cluster_class.bk_cloud_id,
                            "cluster_type": cluster_class.cluster_type,
                        }
                        change_master_pipeline.add_sub_pipeline(
                            sub_flow=change_master_by_master_status(
                                root_id=self.root_id,
                                uid=self.ticket_data["uid"],
                                cluster_info=copy.deepcopy(repl_cluster),
                            )
                        )
                        change_master_pipeline_mark = True
                    elif backup_type == MySQLBackupTypeEnum.LOGICAL.value and all_db_rollback:
                        change_master_pipeline.add_act(
                            act_name=_("从库start slave {}").format(rollback_storage.ip_port),
                            act_component_code=MySQLExecuteRdsComponent.code,
                            kwargs=asdict(
                                ExecuteRdsKwargs(
                                    bk_cloud_id=cluster_class.bk_cloud_id,
                                    instance_ip=rollback_storage.machine.ip,
                                    instance_port=rollback_storage.port,
                                    sqls=["start slave"],
                                )
                            ),
                        )
                        change_master_pipeline_mark = True
                    if change_master_pipeline_mark:
                        change_master_pipeline_list.append(
                            change_master_pipeline.build_sub_process(
                                sub_name=_("恢复复制链 {}:{}".format(rollback_storage.machine.ip, rollback_storage.port))
                            )
                        )
            sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=check_connect_list)
            sub_pipeline.add_act(
                act_name=_("屏蔽告警24小时"),
                act_component_code=AddAlarmShieldComponent.code,
                kwargs={
                    "duration_seconds": 24 * 3600,
                    "description": cluster_class.immute_domain,
                    "dimensions": [
                        {
                            "name": "instance_host",
                            "values": [s.machine.ip for s in storages],
                        },
                        {
                            "name": "instance_port",
                            "values": [master.port],
                        },
                    ],
                },
            )
            sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=rollback_pipeline_list)
            if len(change_master_pipeline_list) > 0:
                sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=change_master_pipeline_list)
            sub_pipeline.add_act(
                act_name=DisableAlarmShieldComponent.node_name,
                act_component_code=DisableAlarmShieldComponent.code,
                kwargs={},
            )
            sub_pipeline_list.append(
                sub_pipeline.build_sub_process(sub_name=_("定点回档到{}".format(rollback_class.immute_domain)))
            )
        mysql_restore_slave_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipeline_list)
        mysql_restore_slave_pipeline.run_pipeline(init_trans_data_class=ClusterInfoContext(), is_drop_random_user=True)
