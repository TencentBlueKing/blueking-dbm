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
import copy
import logging
from dataclasses import asdict
from typing import Dict

from django.utils.translation import gettext as _

from backend.configuration.helpers import mysql_checksum_serial
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.models import Cluster
from backend.flow.consts import DBA_ROOT_USER, MAX_LONG_JOB_TIMEOUT
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import DeployPeripheralToolsDepart
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.subflow import (
    standardize_mysql_cluster_by_cluster_subflow,
)
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_wait_catchup_subflow import mysql_dts_wait_catchup_subflow
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.mysql_check_slave_delay_probe import (
    MySQLCheckSlaveDelayProbeComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_checksum_report import MysqlChecksumReportComponent
from backend.flow.plugins.components.collections.mysql.mysql_master_slave_relationship_check import (
    MysqlMasterSlaveRelationshipCheckServiceComponent,
)
from backend.flow.utils.mysql.dts.context import MysqlDtsWaitCatchupSubflowInput
from backend.flow.utils.mysql.mysql_act_dataclass import CheckSlaveStatusKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import MysqlChecksumContext

logger = logging.getLogger("flow")


class MysqlChecksumFlow(object):
    """
    数据校验pt-table-checksum单据的流程引擎

    {
    "uid": "2022111212001000",
    "root_id": 123,
    "created_by": "admin",
    "bk_biz_id": 9991001,
    "ticket_type": "MYSQL_CHECKSUM",
    "timing": "2022-11-21 12:04:10",
    "is_sync_non_innodb": true,
    "runtime_hour": 48,
    "dts_mode": false,
    "dts_master_addr": "ip:port"
    "dts_task_name": "",
    "dts_source_name_list": []
    "infos": [
        {
            "cluster_id": 2,
            "master":{"id":9,"ip":"1.1.1.1","port":20000},
            "slaves":[
            {"id":10,"ip":"2.2.2.2","port":20000}
            ],
            "db_patterns": ["db%"],
            "ignore_dbs": ["db1"],
            "table_patterns": ["t%"],
            "ignore_tables": ["tb2"]
        } ]
    }
    """

    def __init__(self, root_id: str, data: Dict):
        self.root_id = root_id
        self.data = data

    def mysql_checksum_flow(self):
        """
        通过pt-table-checksum工具执行主从mysql实例之间的数据校验
        支持跨云管理
        增加单据临时ADMIN账号的添加和删除逻辑
        每个主库一个子流程：
        （1）检查主从关系
        （2）定时（以主库所在的集群的时区为准）
        （3）创建临时账号
        （4）dbactor执行checksum指令
        （5）删除临时账号
        （6）每个从库生成一份校验报告（如果数据不一致，生成修复单据）
        """
        dts_mode = self.data.get("dts_mode", False)
        dts_master_addr = self.data.get("dts_master_addr", None)
        if dts_mode and not dts_master_addr:
            raise Exception("need dts_master_addr in dts_mode checksum")

        cluster_ids = [i["cluster_id"] for i in self.data["infos"]]
        checksum_pipeline = Builder(
            root_id=self.root_id,
            data=self.data,
        )

        bk_biz_id = 0
        cloud_cluster_map = {}
        cluster_checksum_serial_map = {}
        for cluster_obj in Cluster.objects.filter(pk__in=cluster_ids):
            bk_biz_id = cluster_obj.bk_biz_id
            if cluster_obj.bk_cloud_id not in cloud_cluster_map:
                cloud_cluster_map[cluster_obj.bk_cloud_id] = set()

            cloud_cluster_map[cluster_obj.bk_cloud_id].add(cluster_obj.pk)
            cluster_checksum_serial_map[cluster_obj.pk] = mysql_checksum_serial(
                bk_biz_id=bk_biz_id, cluster_id=cluster_obj.pk, immute_domain=cluster_obj.immute_domain
            )

        standardize_subs = []
        for bk_cloud_id, cluster_ids_set in cloud_cluster_map.items():
            standardize_subs.append(
                standardize_mysql_cluster_by_cluster_subflow(
                    root_id=self.root_id,
                    data=copy.deepcopy(self.data),
                    bk_cloud_id=bk_cloud_id,
                    bk_biz_id=bk_biz_id,
                    cluster_ids=list(cluster_ids_set),
                    departs=[DeployPeripheralToolsDepart.MySQLTableChecksum],
                    with_deploy_binary=True,
                    with_push_config=False,
                    with_collect_sysinfo=False,
                    with_actuator=False,
                    with_bk_plugin=False,
                    with_cc_standardize=False,
                    with_instance_standardize=False,
                    with_backup_client=False,
                    with_exporter_config=False,
                    with_probe=False,
                )
            )

        checksum_pipeline.add_parallel_sub_pipeline(sub_flow_list=standardize_subs)

        sub_pipelines = []

        # 一个单据里多行任务的cluster不能重复
        masters = [
            "{}{}{}".format(job["master"]["ip"], IP_PORT_DIVIDER, job["master"]["port"]) for job in self.data["infos"]
        ]
        dup_masters = [item for item, count in collections.Counter(masters).items() if count > 1]

        if len(dup_masters) > 0:
            raise Exception("duplicate master found: {}".format(dup_masters))

        for info in self.data["infos"]:
            info["checksum_serial"] = cluster_checksum_serial_map[info["cluster_id"]]

            cluster = Cluster.objects.get(id=info["cluster_id"])
            bk_cloud_id = cluster.bk_cloud_id
            immute_domain_obj = {"immute_domain": cluster.immute_domain}
            time_zone_obj = {"time_zone": cluster.time_zone}

            sub_data = copy.deepcopy(self.data)
            sub_data.pop("infos")

            sub_pipeline = SubBuilder(
                root_id=self.root_id, data={**info, **sub_data, **immute_domain_obj, **time_zone_obj}
            )

            if not dts_mode:
                sub_pipeline.add_act(
                    act_name=_("检查元数据信息是否存在主备关系"),
                    act_component_code=MysqlMasterSlaveRelationshipCheckServiceComponent.code,
                    kwargs={},
                )

            if info["checksum_serial"] == "checksum-rs":
                if dts_mode:
                    sub_pipeline.add_sub_pipeline(
                        sub_flow=mysql_dts_wait_catchup_subflow(
                            MysqlDtsWaitCatchupSubflowInput(
                                root_id=self.root_id,
                                bk_biz_id=bk_biz_id,
                                master_addr=self.data["dts_master_addr"],
                                task_name=self.data["dts_task_name"],
                                bk_cloud_id=int(bk_cloud_id),
                                source_name_list=self.data["dts_source_name_list"],
                                creator=self.data["created_by"],
                            )
                        ).build_sub_process(sub_name=_("等待 dts 同步跟进: {}".format(self.data["dts_master_addr"])))
                    )
                else:
                    wait_for_slaves_acts = []
                    for slave in info["slaves"]:
                        wait_for_slaves_acts.append(
                            {
                                "act_name": _("等待同步跟进: {}:{}".format(slave["ip"], slave["port"])),
                                "act_component_code": MySQLCheckSlaveDelayProbeComponent.code,
                                "kwargs": asdict(
                                    CheckSlaveStatusKwargs(
                                        bk_cloud_id=bk_cloud_id,
                                        instance_ip=slave["ip"],
                                        instance_port=slave["port"],
                                        slave_delay_threshold=1000000,
                                        check_file_delay=1,
                                    )
                                ),
                            }
                        )
                    sub_pipeline.add_parallel_acts(acts_list=wait_for_slaves_acts)

            sub_pipeline.add_act(
                act_name=_("actuator执行checksum"),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(
                    ExecActuatorKwargs(
                        job_timeout=MAX_LONG_JOB_TIMEOUT,
                        exec_ip=info["master"]["ip"],
                        bk_cloud_id=bk_cloud_id,
                        run_as_system_user=DBA_ROOT_USER,
                        get_mysql_payload_func=MysqlActPayload.get_checksum_payload.__name__,
                    )
                ),
                write_payload_var="checksum_report",
            )

            if not dts_mode:
                # 每个slave生成一个校验报告
                inner_pipelines = []
                for slave in info["slaves"]:
                    inner_data = {
                        "slave_ip": slave["ip"],
                        "slave_port": slave["port"],
                        "master_ip": info["master"]["ip"],
                        "master_port": info["master"]["port"],
                    }
                    inner_pipeline = SubBuilder(root_id=self.root_id, data={**inner_data, **info, **sub_data})
                    inner_pipeline.add_act(
                        act_name=_("生成校验报告"),
                        act_component_code=MysqlChecksumReportComponent.code,
                        kwargs={"bk_cloud_id": bk_cloud_id},
                    )
                    inner_pipelines.append(
                        inner_pipeline.build_sub_process(
                            sub_name=_("master[{}{}{}],slave[{}{}{}]的校验结果").format(
                                inner_data["master_ip"],
                                IP_PORT_DIVIDER,
                                inner_data["master_port"],
                                inner_data["slave_ip"],
                                IP_PORT_DIVIDER,
                                inner_data["slave_port"],
                            )
                        )
                    )
                sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=inner_pipelines)

            sub_pipelines.append(
                sub_pipeline.build_sub_process(
                    sub_name=_("master[{}{}{}]的校验任务").format(
                        info["master"]["ip"], IP_PORT_DIVIDER, info["master"]["port"]
                    )
                )
            )

        checksum_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        logger.info(_("构建checksum流程成功"))
        # 启动接入单据值守监听
        checksum_pipeline.run_pipeline_with_sidecar(
            init_trans_data_class=MysqlChecksumContext(),
            check_ai_monitor_cluster_list=list(set(cluster_ids)),
        )
