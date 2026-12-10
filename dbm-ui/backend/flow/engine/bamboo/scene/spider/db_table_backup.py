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
import uuid
from collections import defaultdict
from dataclasses import asdict
from itertools import islice
from typing import Dict, List, Optional

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import InstanceInnerRole, TenDBClusterSpiderRole
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Cluster, StorageInstanceTuple
from backend.flow.consts import DBA_SYSTEM_USER, LONG_JOB_TIMEOUT, InstanceStatus
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder, SubProcess
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.mysql.build_database_table_filter_regex import (
    DatabaseTableFilterRegexBuilderComponent,
)
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.filter_database_table_from_regex import (
    FilterDatabaseTableFromRegexComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_link_backup_id_bill_id import (
    MySQLLinkBackupIdBillIdComponent,
)
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.mysql_act_dataclass import BKCloudIdKwargs, DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import MySQLBackupDemandContext

logger = logging.getLogger("flow")


def chunked(seq, n):
    it = iter(seq)
    while batch := list(islice(it, n)):
        yield batch


class TenDBClusterDBTableBackupFlow(object):
    def __init__(self, root_id: str, data: Optional[Dict]):
        if data is None:
            raise DBMetaException(message=_("构造 {} 流程缺少单据数据".format(self.__class__.__name__)))
        self.root_id = root_id
        self.data = data

    def backup_flow(self):
        """
        self.data =
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "TENDBCLUSTER_DB_TABLE_BACKUP",
        "infos": [
            {
                "cluster_id": int,
                "backup_local": enum TenDBBackupLocation::[REMOTE, SPIDER_MNT]
                "spider_mnt_address": "x.x.x.x:y" # 如果 backup_local 是 spider_mnt
                "db_patterns": ["db1%", "db2%"],
                "ignore_dbs": ["db11", "db12", "db23"],
                "table_patterns": ["tb_role%", "tb_mail%", "*"],
                "ignore_tables": ["tb_role1", "tb_mail10"],
            },
            ]
        }
        增加单据临时ADMIN账号的添加和删除逻辑
        """
        # 合并重复集群
        merged_jobs = defaultdict(list)
        for job in self.data["infos"]:
            cluster_id = job["cluster_id"]
            merged_jobs[cluster_id].append(job)

        backup_pipeline = Builder(root_id=self.root_id, data=self.data)

        cluster_flow = []
        for cluster_id, jobs in merged_jobs.items():
            # 同一集群只查一次, 后续子流程构造复用该对象
            cluster_obj = Cluster.objects.get(pk=cluster_id, bk_biz_id=self.data["bk_biz_id"])
            cluster_flow.append(
                self._build_cluster_sub_flow(cluster_obj=cluster_obj, jobs=jobs).build_sub_process(
                    sub_name=_("{} 库表备份".format(cluster_obj.immute_domain))
                )
            )

        backup_pipeline.add_parallel_sub_pipeline(sub_flow_list=cluster_flow)
        logger.info(_("构造库表备份流程成功"))
        # 启动接入单据值守监听
        backup_pipeline.run_pipeline_with_sidecar(
            init_trans_data_class=MySQLBackupDemandContext(),
            is_drop_random_user=True,
            check_ai_monitor_cluster_list=[i["cluster_id"] for i in self.data["infos"]],
        )

    def backup_on_spider_ctl(self, backup_id: uuid.UUID, job: dict, cluster_obj: Cluster, ctx: dict) -> SubProcess:
        # 在 ctl_primary 上备份中控表结构，同时在另一台 spider-master 上并行备份 spider 表结构
        # ctl_primary / spider 实例信息与 job 无关，由调用方按集群维度查一次后传入
        ctl_primary_address = ctx["ctl_primary_address"]
        ctl_primary_ip = ctx["ctl_primary_ip"]
        spider_ip = ctx["spider_ip"]
        spider_port = ctx["spider_port"]
        spider_ip_port = "{}{}{}".format(spider_ip, IP_PORT_DIVIDER, spider_port)

        backup_pipe = SubBuilder(
            root_id=self.root_id,
            data={
                **job,
                "uid": self.data["uid"],
                "created_by": self.data["created_by"],
                "bk_biz_id": self.data["bk_biz_id"],
                "ticket_type": self.data["ticket_type"],
                "ip": ctl_primary_ip,
                "port": spider_port,
                "backup_id": backup_id,
                "backup_type": "logical",
                "backup_gsd": ["schema"],
                "custom_backup_dir": "backupDatabaseTable",
                "role": TenDBClusterSpiderRole.SPIDER_MASTER,
            },
        )

        backup_pipe.add_act(
            act_name=_("构造 spider/ctl mydumper正则"),
            act_component_code=DatabaseTableFilterRegexBuilderComponent.code,
            kwargs={},
        )

        backup_pipe.add_act(
            act_name=_("检查正则匹配"),
            act_component_code=FilterDatabaseTableFromRegexComponent.code,
            kwargs=asdict(BKCloudIdKwargs(bk_cloud_id=cluster_obj.bk_cloud_id)),
        )

        backup_pipe.add_act(
            act_name=_("下发actuator介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster_obj.bk_cloud_id,
                    exec_ip=[ctl_primary_ip, spider_ip],
                    file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                )
            ),
        )

        backup_pipe.add_parallel_acts(
            [
                {
                    "act_name": _("spider {} 执行库表备份".format(spider_ip_port)),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(
                        ExecActuatorKwargs(
                            job_timeout=LONG_JOB_TIMEOUT,
                            bk_cloud_id=cluster_obj.bk_cloud_id,
                            run_as_system_user=DBA_SYSTEM_USER,
                            exec_ip=spider_ip,
                            get_mysql_payload_func=MysqlActPayload.mysql_backup_demand_payload.__name__,
                            cluster={"ip": spider_ip, "port": spider_port},
                        )
                    ),
                },
                {
                    "act_name": _("中控 {} 执行库表备份".format(ctl_primary_address)),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(
                        ExecActuatorKwargs(
                            job_timeout=LONG_JOB_TIMEOUT,
                            bk_cloud_id=cluster_obj.bk_cloud_id,
                            run_as_system_user=DBA_SYSTEM_USER,
                            exec_ip=ctl_primary_ip,
                            get_mysql_payload_func=MysqlActPayload.mysql_backup_demand_payload.__name__,
                            cluster={"is_ctl": True, "ip": ctl_primary_ip, "port": spider_port},
                        )
                    ),
                },
            ]
        )

        return backup_pipe.build_sub_process(sub_name=_("{} spider/ctl备份库表结构".format(ctl_primary_ip)))

    def backup_on_remote(
        self, backup_id: uuid.UUID, job: dict, cluster_obj: Cluster, slaves_by_ip: dict
    ) -> List[SubProcess]:
        # 在所有 is_stand_by slave 上备份数据：不同机器之间并行，同一台机器上分批并行
        # slaves_by_ip 已按机器 ip 聚合该机器上需要备份的 slave 实例，由调用方按集群维度查一次后传入
        machine_pipes = []
        for machine_ip, slave_instances in slaves_by_ip.items():
            machine_pipe = SubBuilder(
                root_id=self.root_id,
                data={
                    **job,
                    "uid": self.data["uid"],
                    "created_by": self.data["created_by"],
                    "bk_biz_id": self.data["bk_biz_id"],
                    "ticket_type": self.data["ticket_type"],
                    "backup_id": backup_id,
                },
            )

            machine_pipe.add_act(
                act_name=_("下发actuator介质"),
                act_component_code=TransFileComponent.code,
                kwargs=asdict(
                    DownloadMediaKwargs(
                        bk_cloud_id=cluster_obj.bk_cloud_id,
                        exec_ip=machine_ip,
                        file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                    )
                ),
            )

            # 同一台机器上每批并发 4 个实例，批次之间串行
            for instance_chunk in chunked(slave_instances, 4):
                instance_pipes = []
                for slave_instance in instance_chunk:
                    # 每个分片的库名带 shard_id 后缀，按分片裁剪需要备份的库
                    shard_job = copy.deepcopy(job)
                    shard_job["db_patterns"] = [
                        ele if ele.endswith("%") or ele == "*" else "{}_{}".format(ele, slave_instance["shard_id"])
                        for ele in shard_job["db_patterns"]
                    ]
                    shard_job["ignore_dbs"] = [
                        ele if ele.endswith("%") or ele == "*" else "{}_{}".format(ele, slave_instance["shard_id"])
                        for ele in shard_job["ignore_dbs"]
                    ]

                    instance_pipe = SubBuilder(
                        root_id=self.root_id,
                        data={
                            **shard_job,
                            "uid": self.data["uid"],
                            "created_by": self.data["created_by"],
                            "bk_biz_id": self.data["bk_biz_id"],
                            "ticket_type": self.data["ticket_type"],
                            "ip": machine_ip,
                            "port": slave_instance["port"],
                            "backup_id": backup_id,
                            "backup_type": "logical",
                            "backup_gsd": ["schema", "data"],
                            "custom_backup_dir": "backupDatabaseTable",
                            "role": slave_instance["role"],
                            "shard_id": slave_instance["shard_id"],
                        },
                    )

                    instance_pipe.add_act(
                        act_name=_("构造remote mydumper正则"),
                        act_component_code=DatabaseTableFilterRegexBuilderComponent.code,
                        kwargs={},
                    )

                    instance_pipe.add_act(
                        act_name=_("remote 执行库表备份"),
                        act_component_code=ExecuteDBActuatorScriptComponent.code,
                        kwargs=asdict(
                            ExecActuatorKwargs(
                                job_timeout=LONG_JOB_TIMEOUT,
                                bk_cloud_id=cluster_obj.bk_cloud_id,
                                run_as_system_user=DBA_SYSTEM_USER,
                                exec_ip=machine_ip,
                                get_mysql_payload_func=MysqlActPayload.mysql_backup_demand_payload.__name__,
                            )
                        ),
                    )

                    instance_pipes.append(
                        instance_pipe.build_sub_process(
                            sub_name=_("{}:{} remote 备份库表".format(machine_ip, slave_instance["port"]))
                        )
                    )

                machine_pipe.add_parallel_sub_pipeline(instance_pipes)

            machine_pipes.append(machine_pipe.build_sub_process(sub_name=_("{} remote 备份库表".format(machine_ip))))
        return machine_pipes

    def backup_on_spider_mnt(self, backup_id: uuid.UUID, job: dict, cluster_obj: Cluster) -> SubProcess:
        spider_mnt_ip, spider_mnt_port = job["spider_mnt_address"].split(IP_PORT_DIVIDER)
        spider_mnt_port = int(spider_mnt_port)

        on_spider_mnt_pipe = SubBuilder(
            root_id=self.root_id,
            data={
                **job,
                "uid": self.data["uid"],
                "created_by": self.data["created_by"],
                "bk_biz_id": self.data["bk_biz_id"],
                "ticket_type": self.data["ticket_type"],
                "ip": spider_mnt_ip,
                "port": spider_mnt_port,
                "backup_id": backup_id,
                "backup_type": "logical",
                "backup_gsd": ["schema", "data"],
                "custom_backup_dir": "backupDatabaseTable",
                "role": TenDBClusterSpiderRole.SPIDER_MNT,
            },
        )

        on_spider_mnt_pipe.add_act(
            act_name=_("构造运维节点正则"),
            act_component_code=DatabaseTableFilterRegexBuilderComponent.code,
            kwargs={},
        )

        on_spider_mnt_pipe.add_act(
            act_name=_("下发actuator介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster_obj.bk_cloud_id,
                    exec_ip=spider_mnt_ip,
                    file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                )
            ),
        )

        on_spider_mnt_pipe.add_act(
            act_name=_("运维节点执行库表备份"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    job_timeout=LONG_JOB_TIMEOUT,
                    bk_cloud_id=cluster_obj.bk_cloud_id,
                    run_as_system_user=DBA_SYSTEM_USER,
                    exec_ip=spider_mnt_ip,
                    get_mysql_payload_func=MysqlActPayload.mysql_backup_demand_payload.__name__,
                )
            ),
        )
        return on_spider_mnt_pipe.build_sub_process(sub_name=_("spider_mnt库表备份"))

    @staticmethod
    def _collect_stand_by_slaves(cluster_obj: Cluster) -> Dict[str, List[dict]]:
        # 按机器 ip 聚合该机器上需要备份的 stand_by slave 实例, 集群维度只查一次
        slaves_by_ip = defaultdict(list)
        for instance_tuple in StorageInstanceTuple.objects.select_related(
            "receiver__machine", "tendbclusterstorageset"
        ).filter(
            ejector__cluster=cluster_obj,
            receiver__cluster=cluster_obj,
            ejector__instance_inner_role=InstanceInnerRole.MASTER.value,
            receiver__instance_inner_role=InstanceInnerRole.SLAVE.value,
            receiver__is_stand_by=True,
        ):
            receiver = instance_tuple.receiver
            slaves_by_ip[receiver.machine.ip].append(
                {
                    "port": receiver.port,
                    "shard_id": instance_tuple.tendbclusterstorageset.shard_id,
                    "role": receiver.instance_role,
                }
            )
        return slaves_by_ip

    def _load_remote_ctx(self, cluster_obj: Cluster) -> Dict:
        # 收集 remote 备份所需的集群级信息, 与 job 无关, 集群维度只算一次
        ctl_primary_address = cluster_obj.tendbcluster_ctl_primary_address()
        ctl_primary_ip = ctl_primary_address.split(IP_PORT_DIVIDER)[0]

        # 与 ctl_primary 不同机器的一台 spider-master，用来并行承载 spider 侧备份
        spider_instance = (
            cluster_obj.proxyinstance_set.filter(
                status=InstanceStatus.RUNNING, tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER
            )
            .exclude(machine__ip=ctl_primary_ip)
            .first()
        )
        if spider_instance is None:
            raise DBMetaException(message=_("{} 所在集群没有其他可用的 spider-master 实例").format(ctl_primary_ip))

        return {
            "ctl_primary_address": ctl_primary_address,
            "ctl_primary_ip": ctl_primary_ip,
            "spider_ip": spider_instance.machine.ip,
            "spider_port": spider_instance.port,
            "slaves_by_ip": self._collect_stand_by_slaves(cluster_obj),
        }

    def _build_cluster_sub_flow(self, cluster_obj: Cluster, jobs: List):
        cluster_flow = SubBuilder(root_id=self.root_id, data=self.data)

        # remote 备份所需的集群级信息与 job 无关，整个集群只算一次
        # 声明为 Dict 而非 Optional, 避免 remote_ctx["slaves_by_ip"] 触发 Optional 下标告警
        remote_ctx: Dict = {}
        if any(job["backup_local"] == "remote" for job in jobs):
            remote_ctx = self._load_remote_ctx(cluster_obj)

        for job in jobs:
            backup_id = uuid.uuid1()
            job_flow = SubBuilder(
                root_id=self.root_id,
                data={
                    **job,
                    "uid": self.data["uid"],
                    "created_by": self.data["created_by"],
                    "bk_biz_id": self.data["bk_biz_id"],
                    "ticket_type": self.data["ticket_type"],
                    "backup_id": backup_id,
                },
            )
            if job["backup_local"] == "remote":
                flist = [self.backup_on_spider_ctl(backup_id, job, cluster_obj, remote_ctx)]
                flist.extend(
                    self.backup_on_remote(
                        backup_id=backup_id,
                        job=job,
                        cluster_obj=cluster_obj,
                        slaves_by_ip=remote_ctx["slaves_by_ip"],
                    )
                )
                job_flow.add_parallel_sub_pipeline(
                    sub_flow_list=flist,
                )
            elif job["backup_local"] == "spider_mnt":
                job_flow.add_sub_pipeline(
                    sub_flow=self.backup_on_spider_mnt(
                        backup_id=backup_id,
                        job=job,
                        cluster_obj=cluster_obj,
                    )
                )
            job_flow.add_act(
                act_name=_("关联备份id: {}".format(backup_id)),
                act_component_code=MySQLLinkBackupIdBillIdComponent.code,
                kwargs={},
            )
            subflow_name = "include db: {}, exclude db: {}, include table: {}, exclude table: {}".format(
                job["db_patterns"], job["ignore_dbs"], job["table_patterns"], job["ignore_tables"]
            )
            cluster_flow.add_sub_pipeline(sub_flow=job_flow.build_sub_process(sub_name=_(subflow_name)))
        return cluster_flow
