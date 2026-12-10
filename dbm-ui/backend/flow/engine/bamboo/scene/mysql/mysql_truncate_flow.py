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

from django.db.models import Prefetch
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceInnerRole
from backend.db_meta.exceptions import ClusterNotExistException, DBMetaException
from backend.db_meta.models import Cluster, StorageInstance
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


class MySQLTruncateFlow(object):
    """
    支持跨云操作
    增加单据临时ADMIN账号的添加和删除逻辑
    """

    def __init__(self, root_id: str, cluster_type: str, data: Optional[Dict]):
        if data is None:
            raise DBMetaException(message=_("构造 {} 流程缺少单据数据".format(self.__class__.__name__)))
        self.root_id = root_id
        self.data = data
        self.cluster_type = cluster_type

    def _main_instance_role(self) -> str:
        # 与 Cluster.main_storage_instances() 的口径保持一致
        if self.cluster_type == ClusterType.TenDBSingle.value:
            return InstanceInnerRole.ORPHAN.value
        if self.cluster_type in (ClusterType.TenDBHA.value, ClusterType.TenDBCluster.value):
            return InstanceInnerRole.MASTER.value
        raise DBMetaException(message=_("{} 未实现 main_storage_instance".format(self.cluster_type)))

    def truncate_flow(self):
        """
        self.data =
        {
        "uid": "2022051612120001",
        "created_by": "xxx",
        "bk_biz_id": "152",
        "ticket_type": "[MYSQL_HA_TRUNCATE_DATA, MYSQL_SINGLE_TRUNCATE_DATA]",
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
        """
        cluster_ids = [job["cluster_id"] for job in self.data["infos"]]

        flow_timestr = datetime.now().strftime("%Y%m%d%H%M%S")

        # 集群 1 条 SQL + 主存储实例(JOIN machine) 1 条 SQL, 全流程只查这一次, 后续全部复用
        cluster_objs = list(
            Cluster.objects.filter(
                id__in=cluster_ids,
                bk_biz_id=self.data["bk_biz_id"],
                cluster_type=self.cluster_type,
            ).prefetch_related(
                Prefetch(
                    "storageinstance_set",
                    queryset=StorageInstance.objects.select_related("machine").filter(
                        instance_inner_role=self._main_instance_role()
                    ),
                )
            )
        )

        # 显式标注元素类型, 这样下标取值不会被推断成 Optional
        cluster_obj_map: Dict[int, Cluster] = {}
        main_instance_map: Dict[int, StorageInstance] = {}
        for cluster_obj in cluster_objs:
            # 命中 prefetch 缓存, 不会再查库
            main_instance = next(iter(cluster_obj.storageinstance_set.all()), None)
            if main_instance is None:
                raise DBMetaException(message=_("集群 {} 没有主存储实例").format(cluster_obj.immute_domain))
            cluster_obj_map[cluster_obj.pk] = cluster_obj
            main_instance_map[cluster_obj.pk] = main_instance

        machine_group_by_bk_cloud_id = collections.defaultdict(list)
        for cluster_obj in cluster_obj_map.values():
            machine_group_by_bk_cloud_id[cluster_obj.bk_cloud_id].append(main_instance_map[cluster_obj.pk].machine.ip)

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
            # 复用上面批量查出来的对象, 不再按 job 重复查询
            # 先判成员再下标取值, 避免 dict.get() 带来的 Optional 类型
            if job["cluster_id"] not in cluster_obj_map:
                raise ClusterNotExistException(cluster_type=self.cluster_type, cluster_id=job["cluster_id"])

            cluster_obj = cluster_obj_map[job["cluster_id"]]
            instance = main_instance_map[job["cluster_id"]]

            cluster_pipe = SubBuilder(
                root_id=self.root_id,
                data={
                    **job,
                    "uid": self.data["uid"],
                    "created_by": self.data["created_by"],
                    "bk_biz_id": self.data["bk_biz_id"],
                    "ticket_type": self.data["ticket_type"],
                    "flow_timestr": flow_timestr,
                },
            )

            if not job["force"]:
                cluster_pipe.add_act(
                    act_name=_("{} 检查库表是否在用".format(instance.ip_port)),
                    act_component_code=ExecuteDBActuatorScriptComponent.code,
                    kwargs=asdict(
                        ExecActuatorKwargs(
                            bk_cloud_id=cluster_obj.bk_cloud_id,
                            run_as_system_user=DBA_SYSTEM_USER,
                            exec_ip=instance.machine.ip,
                            cluster={
                                "ip": instance.machine.ip,
                                "port": instance.port,
                            },
                            get_mysql_payload_func=MysqlActPayload.truncate_check_dbs_in_using.__name__,
                        )
                    ),
                )

            cluster_pipe.add_act(
                act_name=_("{} 执行清档".format(instance.ip_port)),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(
                    ExecActuatorKwargs(
                        bk_cloud_id=cluster_obj.bk_cloud_id,
                        run_as_system_user=DBA_SYSTEM_USER,
                        exec_ip=instance.machine.ip,
                        cluster={
                            "ip": instance.machine.ip,
                            "port_shard_id_map": {instance.port: 0},
                        },
                        get_mysql_payload_func=MysqlActPayload.truncate_on_mysql.__name__,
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
        logger.info(_("构建清档流程成功"))
        # 启动接入单据值守监听
        pipeline.run_pipeline_with_sidecar(
            init_trans_data_class=MySQLTruncateDataContext(),
            is_drop_random_user=True,
            check_ai_monitor_cluster_list=list(set(cluster_ids)),
        )
