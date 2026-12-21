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

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceInnerRole, InstancePhase
from backend.db_meta.models import Cluster
from backend.flow.consts import DBA_ROOT_USER, MAX_LONG_JOB_TIMEOUT, CHECKSUM_TABlE_PREFIX, InstanceStatus
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import DeployPeripheralToolsDepart
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.subflow import (
    standardize_mysql_cluster_by_cluster_subflow,
)
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.mysql_act_dataclass import DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload

logger = logging.getLogger("root")


def _resolve_checksum_source_targets(cluster_obj: Cluster) -> list[tuple[int | None, object]]:
    """解析源集群待校验主库列表，返回 [(shard_id | None, StorageInstance), ...]。

    TenDBCluster 按分片升序取 ejector，任一分片缺失或非 RUNNING/ONLINE 直接抛错避免漏校；
    非分片集群（如 TenDBHA）取在线 MASTER 且 shard_id=None。
    """
    if cluster_obj.cluster_type == ClusterType.TenDBCluster.value:
        shards = list(
            cluster_obj.tendbclusterstorageset_set.select_related("storage_instance_tuple__ejector__machine").order_by(
                "shard_id"
            )
        )
        if not shards:
            raise ValueError(_("TenDBCluster {} 无分片元数据，无法构建校验任务").format(cluster_obj.id))
        targets = []
        for shard in shards:
            ejector = shard.storage_instance_tuple.ejector
            if ejector is None:
                raise ValueError(_("集群 {} 分片 {} 未找到 Remote Master").format(cluster_obj.id, shard.shard_id))
            if ejector.status != InstanceStatus.RUNNING or ejector.phase != InstancePhase.ONLINE:
                raise ValueError(
                    _("集群 {} 分片 {} Remote Master {} 状态异常（status={}, phase={}）").format(
                        cluster_obj.id, shard.shard_id, ejector.ip_port, ejector.status, ejector.phase
                    )
                )
            targets.append((shard.shard_id, ejector))
        return targets

    masters = list(
        cluster_obj.storageinstance_set.select_related("machine").filter(
            instance_inner_role=InstanceInnerRole.MASTER, status=InstanceStatus.RUNNING, phase=InstancePhase.ONLINE
        )
    )
    if not masters:
        raise ValueError(_("集群 {} 未找到可用的在线 MASTER 实例").format(cluster_obj.id))
    return [(None, ins) for ins in masters]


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
                    "cluster_id": cluster_obj.id,
                    "immute_domain": cluster_obj.immute_domain,
                    "time_zone": cluster_obj.time_zone,
                },
            )

            targets = _resolve_checksum_source_targets(cluster_obj)
            master_ips = list({ins.machine.ip for _shard_id, ins in targets})
            # 精准向执行校验的 master 机器下发最新 db-actuator，确保包含 DtsMode 跳过 DROP TABLE 逻辑
            sub_pipeline.add_act(
                act_name=_("下发 db-actuator 介质"),
                act_component_code=TransFileComponent.code,
                kwargs=asdict(
                    DownloadMediaKwargs(
                        bk_cloud_id=bk_cloud_id,
                        exec_ip=master_ips,
                        file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                    )
                ),
            )

            acts = []
            for shard_id, ins in targets:
                cluster_ctx = {
                    "source_ip": ins.machine.ip,
                    "source_port": ins.port,
                    "source_inner_role": ins.instance_inner_role,
                    # shard_id 按 act 隔离，禁止写入并发共享的 sub_pipeline.data
                    "shard_id": shard_id,
                }
                act_label = (
                    _("校验 {}").format(ins.ip_port)
                    if shard_id is None
                    else _("分片 {} 校验 {}").format(shard_id, ins.ip_port)
                )
                acts.append(
                    {
                        "act_name": act_label,
                        "act_component_code": ExecuteDBActuatorScriptComponent.code,
                        "kwargs": asdict(
                            ExecActuatorKwargs(
                                job_timeout=MAX_LONG_JOB_TIMEOUT,
                                bk_cloud_id=bk_cloud_id,
                                run_as_system_user=DBA_ROOT_USER,
                                get_mysql_payload_func=MysqlActPayload.sync_to_spider_checksum_payload.__name__,
                                exec_ip=ins.machine.ip,
                                cluster=cluster_ctx,
                            )
                        ),
                    }
                )

            sub_pipeline.add_parallel_acts(acts_list=acts)
            sub_pipelines.append(sub_pipeline.build_sub_process(sub_name=_("校验 {}".format(cluster_obj.immute_domain))))

        checksum_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        logger.info(_("构建checksum流程成功"))
        checksum_pipeline.run_pipeline_with_sidecar(
            is_drop_random_user=False,
            check_ai_monitor_cluster_list=cluster_ids,
        )
