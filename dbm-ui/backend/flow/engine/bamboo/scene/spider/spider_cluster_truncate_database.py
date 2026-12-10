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
import collections
import logging
from dataclasses import asdict
from datetime import datetime
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import InstanceInnerRole, InstanceStatus, MachineType, TenDBClusterSpiderRole
from backend.db_meta.exceptions import ClusterNotExistException, DBMetaException
from backend.db_meta.models import Cluster, Machine
from backend.flow.consts import DBA_SYSTEM_USER
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.generate_drop_stage_db_sql import (
    GenerateDropStageDBSqlComponent,
    GenerateDropStageDBSqlService,
)
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.mysql_act_dataclass import DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import MySQLTruncateDataContext

logger = logging.getLogger("flow")


class SpiderTruncateDatabaseFlow(object):
    """
    tendbcluster 清档
    1. 用中控建立备份库表
    2. 在 remote 上把备份库的所有表 drop 掉
    3. 在 remote 上做常规清档
    """

    def __init__(self, root_id: str, cluster_type: str, data: Optional[Dict]):
        if data is None:
            raise DBMetaException(message=_("构造 {} 流程缺少单据数据".format(self.__class__.__name__)))
        self.root_id = root_id
        self.data = data
        self.cluster_type = cluster_type

    def truncate_database(self):
        """
        self.data =
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "TENDBCLUSTER_TRUNCATE_DATABASE",
        "infos": [
            {
                "cluster_id": int,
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
        增加单据临时ADMIN账号的添加和删除逻辑
        """
        cluster_ids = [job["cluster_id"] for job in self.data["infos"]]
        dup_cluster_ids = [item for item, count in collections.Counter(cluster_ids).items() if count > 1]
        if dup_cluster_ids:
            raise DBMetaException(message="duplicate clusters found: {}".format(dup_cluster_ids))

        flow_timestr = datetime.now().strftime("%Y%m%d%H%M%S")

        # 集群一次性查出后复用: 下面的机器聚合和每个 job 的子流程构造都直接用这份数据
        cluster_objs = list(
            Cluster.objects.filter(
                id__in=cluster_ids,
                cluster_type=self.cluster_type,
            )
        )
        fetched_cluster_ids = [cluster_obj.pk for cluster_obj in cluster_objs]
        # 业务校验口径与原来的 per-job Cluster.objects.get 保持一致
        cluster_obj_map: Dict[int, Cluster] = {
            cluster_obj.pk: cluster_obj
            for cluster_obj in cluster_objs
            if int(cluster_obj.bk_biz_id) == int(self.data["bk_biz_id"])
        }

        machine_group_by_bk_cloud_id = collections.defaultdict(list)
        [
            machine_group_by_bk_cloud_id[ele.bk_cloud_id].append(ele.ip)
            for ele in Machine.objects.filter(
                storageinstance__cluster__in=fetched_cluster_ids,
                cluster_type=self.cluster_type,
                storageinstance__instance_inner_role=InstanceInnerRole.MASTER.value,
                machine_type=MachineType.REMOTE.value,
            )
        ]
        [
            machine_group_by_bk_cloud_id[ele.bk_cloud_id].append(ele.ip)
            for ele in Machine.objects.filter(
                cluster_type=self.cluster_type,
                machine_type=MachineType.SPIDER.value,
                proxyinstance__cluster__in=fetched_cluster_ids,
                proxyinstance__tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER.value,
            )
        ]

        trans_actuator_acts = []
        for k, v in machine_group_by_bk_cloud_id.items():
            trans_actuator_acts.append(
                {
                    "act_name": _("下发actuator介质[云区域ID: {}".format(k)),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(
                        DownloadMediaKwargs(
                            bk_cloud_id=k,
                            exec_ip=list(set(v)),
                            file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                        )
                    ),
                }
            )

        pipeline = Builder(root_id=self.root_id, data=self.data, need_random_pass_cluster_ids=list(set(cluster_ids)))
        truncate_pipeline = SubBuilder(root_id=self.root_id, data=self.data)

        truncate_pipeline.add_parallel_acts(acts_list=trans_actuator_acts)

        cluster_pipes = []

        for job in self.data["infos"]:
            # 复用批量查出来的集群对象, 不再按 job 重复查询
            if job["cluster_id"] not in cluster_obj_map:
                raise ClusterNotExistException(cluster_type=self.cluster_type, cluster_id=job["cluster_id"])

            cluster_obj = cluster_obj_map[job["cluster_id"]]

            # ctl_primary 内部带 tdbctl get primary 的 RPC, 集群维度只取一次
            ctl_primary = cluster_obj.tendbcluster_ctl_primary_address()
            ctl_primary_ip = ctl_primary.split(IP_PORT_DIVIDER)[0]

            # proxy 只取一次(原实现 .first() 写了两次)
            proxy_instance = cluster_obj.proxyinstance_set.select_related("machine").first()
            if proxy_instance is None:
                raise DBMetaException(message=_("集群 {} 没有可用的 proxy 实例").format(cluster_obj.immute_domain))

            cluster_pipe = SubBuilder(
                root_id=self.root_id,
                data={
                    **job,
                    "uid": self.data["uid"],
                    "created_by": self.data["created_by"],
                    "bk_biz_id": self.data["bk_biz_id"],
                    "ticket_type": self.data["ticket_type"],
                    "ctl_primary": ctl_primary,
                    "flow_timestr": flow_timestr,
                    # 这里的 ip port 只用来需要检查库表使用情况时获取库表列表
                    "ip": proxy_instance.machine.ip,
                    "port": proxy_instance.port,
                },
            )

            if not job["force"]:
                check_dbs_using_acts = []
                for spider_ins in cluster_obj.proxyinstance_set.filter(
                    tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER.value,
                    status=InstanceStatus.RUNNING.value,
                ).select_related("machine"):
                    check_dbs_using_acts.append(
                        {
                            "act_name": _("{} 检查库表是否在用".format(spider_ins.ip_port)),
                            "act_component_code": ExecuteDBActuatorScriptComponent.code,
                            "kwargs": asdict(
                                ExecActuatorKwargs(
                                    exec_ip=spider_ins.machine.ip,
                                    bk_cloud_id=cluster_obj.bk_cloud_id,
                                    run_as_system_user=DBA_SYSTEM_USER,
                                    cluster={
                                        "port": spider_ins.port,
                                        "ip": spider_ins.machine.ip,
                                    },
                                    get_mysql_payload_func=MysqlActPayload.truncate_check_dbs_in_using.__name__,
                                )
                            ),
                        }
                    )
                # 没有可用的 spider-master 说明库表占用检查无法执行, 直接失败而不是跳过检查继续清档
                if not check_dbs_using_acts:
                    raise DBMetaException(
                        message=_("集群 {} 没有可用的 spider-master, 无法检查库表是否在用").format(cluster_obj.immute_domain)
                    )
                cluster_pipe.add_parallel_acts(acts_list=check_dbs_using_acts)

            cluster_pipe.add_act(
                act_name=_("在中控建立备份库表"),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(
                    ExecActuatorKwargs(
                        bk_cloud_id=cluster_obj.bk_cloud_id,
                        run_as_system_user=DBA_SYSTEM_USER,
                        exec_ip=ctl_primary_ip,
                        get_mysql_payload_func=MysqlActPayload.truncate_create_stage_via_ctl.__name__,
                    )
                ),
            )

            # 前面在中控上建立了集群级别的备份库表
            # 所以在 remote 上也有了对应的库表
            # 为了能正常的做 rename table, 需要先 drop stage db
            # 集群的 remote master 按机器聚合
            # {
            #    "1.1.1.1": [{"port": 20000, "shard_id": 0}, {}]
            # }
            # 从分片侧一次查全, 避免按 remote master 逐条反查 tuple 和 storageset
            remote_master_machine_port_shard_id = collections.defaultdict(dict)
            for shard in cluster_obj.tendbclusterstorageset_set.select_related(
                "storage_instance_tuple__ejector__machine"
            ).filter(
                storage_instance_tuple__ejector__instance_inner_role=InstanceInnerRole.MASTER.value,
                storage_instance_tuple__receiver__is_stand_by=True,
            ):
                ejector = shard.storage_instance_tuple.ejector
                # 同一台 remote master 关联多个分片属于元数据异常: 原实现用 .get() 会抛
                # MultipleObjectsReturned, 这里保持同样的「直接失败」语义, 不允许覆盖后静默漏清
                if ejector.port in remote_master_machine_port_shard_id[ejector.machine.ip]:
                    raise DBMetaException(
                        message=_("集群 {} 的 remote master {}:{} 关联了多个分片").format(
                            cluster_obj.immute_domain, ejector.machine.ip, ejector.port
                        )
                    )
                remote_master_machine_port_shard_id[ejector.machine.ip][ejector.port] = shard.shard_id

            # 没有 stand_by 同步关系的 remote master 不会出现在上面的结果里, 会导致该分片被静默漏清
            remote_master_cnt = cluster_obj.storageinstance_set.filter(
                instance_inner_role=InstanceInnerRole.MASTER.value
            ).count()
            if sum(len(ports) for ports in remote_master_machine_port_shard_id.values()) != remote_master_cnt:
                raise DBMetaException(
                    message=_("集群 {} 部分 remote master 缺少 stand_by 同步关系, 请先修复元数据").format(cluster_obj.immute_domain)
                )

            # 在 remote 上删除备份库
            # 作为独立的流程节点保证幂等
            pre_drop_stage_on_remote_acts = []
            for remote_master_ip in remote_master_machine_port_shard_id:
                pre_drop_stage_on_remote_acts.append(
                    {
                        "act_name": _("{} 预清理备份库".format(remote_master_ip)),
                        "act_component_code": ExecuteDBActuatorScriptComponent.code,
                        "kwargs": asdict(
                            ExecActuatorKwargs(
                                bk_cloud_id=cluster_obj.bk_cloud_id,
                                run_as_system_user=DBA_SYSTEM_USER,
                                exec_ip=remote_master_ip,
                                cluster={
                                    "port_shard_id_map": remote_master_machine_port_shard_id[remote_master_ip],
                                    "ip": remote_master_ip,
                                },
                                get_mysql_payload_func=MysqlActPayload.truncate_pre_drop_stage_on_remote.__name__,
                            )
                        ),
                    }
                )

            cluster_pipe.add_parallel_acts(acts_list=pre_drop_stage_on_remote_acts)

            # remote 上做常规清档
            # 这个时候 remote 上的备份库是空库
            # 需要做的是
            # 1. rename table to stage
            # 2. 备份触发器, 存储过程, view 到 stage
            truncate_on_remote_acts = []
            for remote_master_ip in remote_master_machine_port_shard_id:
                truncate_on_remote_acts.append(
                    {
                        "act_name": _("{} 执行清档".format(remote_master_ip)),
                        "act_component_code": ExecuteDBActuatorScriptComponent.code,
                        "kwargs": asdict(
                            ExecActuatorKwargs(
                                bk_cloud_id=cluster_obj.bk_cloud_id,
                                run_as_system_user=DBA_SYSTEM_USER,
                                exec_ip=remote_master_ip,
                                cluster={
                                    "port_shard_id_map": remote_master_machine_port_shard_id[remote_master_ip],
                                    "ip": remote_master_ip,
                                },
                                get_mysql_payload_func=MysqlActPayload.truncate_on_remote.__name__,
                            )
                        ),
                    }
                )

            cluster_pipe.add_parallel_acts(acts_list=truncate_on_remote_acts)

            # 到这里, remote 上
            # 1. 源库中的所有东西都已经备份到 stage 库了
            # 2. 源库中没有表
            # 通过中控以集群基本处理源库, 对清档库根据清档类型处理
            cluster_pipe.add_act(
                act_name=_("在中控执行清档"),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(
                    ExecActuatorKwargs(
                        bk_cloud_id=cluster_obj.bk_cloud_id,
                        run_as_system_user=DBA_SYSTEM_USER,
                        exec_ip=ctl_primary_ip,
                        get_mysql_payload_func=MysqlActPayload.truncate_on_ctl.__name__,
                    )
                ),
                write_payload_var="drop_sqls",
            )

            cluster_pipe.add_act(
                act_name=_("生成删除备份库sql"),
                act_component_code=GenerateDropStageDBSqlComponent.code,
                kwargs={
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                    "cluster_type": cluster_obj.cluster_type,
                    "cluster": cluster_obj.simple_desc,
                    "trans_func": GenerateDropStageDBSqlService.write_drop_sql.__name__,
                },
            )

            cluster_pipes.append(cluster_pipe.build_sub_process(sub_name=_("{} 清档".format(cluster_obj.immute_domain))))

        truncate_pipeline.add_parallel_sub_pipeline(sub_flow_list=cluster_pipes)

        truncate_pipeline.add_act(
            act_name=_("生成删除备份库变更SQL单据"),
            act_component_code=GenerateDropStageDBSqlComponent.code,
            kwargs={"trans_func": GenerateDropStageDBSqlService.generate_dropsql_ticket.__name__},
        )

        pipeline.add_sub_pipeline(sub_flow=truncate_pipeline.build_sub_process(sub_name=_("集群清档")))
        logger.info(_("构造清档流程成功"))
        # 启动接入单据值守监听
        pipeline.run_pipeline_with_sidecar(
            init_trans_data_class=MySQLTruncateDataContext(),
            is_drop_random_user=True,
            check_ai_monitor_cluster_list=list(set(cluster_ids)),
        )
