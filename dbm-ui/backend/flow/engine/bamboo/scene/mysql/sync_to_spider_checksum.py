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
from collections import defaultdict
from dataclasses import asdict
from typing import Dict

from django.utils.translation import gettext as _

from backend.db_meta.enums import InstanceInnerRole, InstancePhase
from backend.db_meta.models import Cluster
from backend.flow.consts import DBA_ROOT_USER, MAX_LONG_JOB_TIMEOUT, CHECKSUM_TABlE_PREFIX, InstanceStatus
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import DeployPeripheralToolsDepart
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.subflow import (
    standardize_mysql_cluster_by_cluster_subflow,
)
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.utils.mysql.mysql_act_dataclass import ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import SyncToSpiderChecksumContext

logger = logging.getLogger("root")


class SyncToSpiderChecksumFlow(object):
    """
    数据校验pt-table-checksum单据的流程引擎

    {
    "uid": "2022111212001000",
    "root_id": 123,
    "created_by": "admin",
    "bk_biz_id": 9991001,
    "ticket_type": "SYNC_TO_SPIDER_CHECKSUM",
    "timing": "2022-11-21 12:04:10",
    "runtime_hour": 48,
    "infos": [
        {
            "source_cluster_id": 2,
            "target_address": 1.1.1.1:25000,
            "db_patterns": ["db%"],
            "ignore_dbs": ["db1"],
            "table_patterns": ["t%"],
            "ignore_tables": ["tb2"]
        }
    ]
    }
    """

    def __init__(self, root_id: str, data: Dict):
        self.root_id = root_id
        self.data = data

    def checksum_flow(self):
        cluster_ids = list(set(i["source_cluster_id"] for i in self.data["infos"]))
        checksum_pipeline = Builder(root_id=self.root_id, data=self.data)

        cloud_cluster_map = defaultdict(set)
        for cluster_obj in Cluster.objects.filter(pk__in=cluster_ids):
            cloud_cluster_map[cluster_obj.bk_cloud_id].add(cluster_obj.pk)

        standardize_sub_flows = []
        for bk_cloud_id, cluster_ids_set in cloud_cluster_map.items():
            standardize_sub_flows.append(
                standardize_mysql_cluster_by_cluster_subflow(
                    root_id=self.root_id,
                    data=copy.deepcopy(self.data),
                    bk_cloud_id=bk_cloud_id,
                    bk_biz_id=self.data["bk_biz_id"],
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

        checksum_pipeline.add_parallel_sub_pipeline(sub_flow_list=standardize_sub_flows)

        common_sub_data = copy.deepcopy(self.data)
        common_sub_data.pop("infos")

        sub_pipelines = []
        for info in self.data["infos"]:
            info["repl_table"] = "{}{}".format(CHECKSUM_TABlE_PREFIX, self.data["uid"])
            cluster_obj = Cluster.objects.get(pk=info["source_cluster_id"])
            bk_cloud_id = cluster_obj.bk_cloud_id

            sub_pipeline = SubBuilder(
                root_id=self.root_id,
                data={
                    **copy.deepcopy(common_sub_data),
                    **info,
                    "immute_domain": cluster_obj.immute_domain,
                    "time_zone": cluster_obj.time_zone,
                },
            )

            acts = []
            for ins in cluster_obj.storageinstance_set.filter(
                instance_inner_role=InstanceInnerRole.MASTER, status=InstanceStatus.RUNNING, phase=InstancePhase.ONLINE
            ):
                acts.append(
                    {
                        "act_name": _("校验 {}".format(ins.ip_port)),
                        "act_component_code": ExecuteDBActuatorScriptComponent.code,
                        "kwargs": asdict(
                            ExecActuatorKwargs(
                                job_timeout=MAX_LONG_JOB_TIMEOUT,
                                bk_cloud_id=bk_cloud_id,
                                run_as_system_user=DBA_ROOT_USER,
                                get_mysql_payload_func=MysqlActPayload.sync_to_spider_checksum_payload.__name__,
                                exec_ip=ins.machine.ip,
                                cluster={
                                    "source_ip": ins.machine.ip,
                                    "source_port": ins.port,
                                    "source_inner_role": ins.instance_inner_role,
                                },
                            )
                        ),
                    }
                )

            sub_pipeline.add_parallel_acts(acts_list=acts)
            sub_pipelines.append(sub_pipeline.build_sub_process(sub_name=_("校验 {}".format(cluster_obj.immute_domain))))

        checksum_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        logger.info(_("构建checksum流程成功"))
        checksum_pipeline.run_pipeline_with_sidecar(
            init_trans_data_class=SyncToSpiderChecksumContext(),
            is_drop_random_user=False,
            check_ai_monitor_cluster_list=cluster_ids,
        )
