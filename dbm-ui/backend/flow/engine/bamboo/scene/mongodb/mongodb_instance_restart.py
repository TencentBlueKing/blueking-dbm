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

import logging
import math
from datetime import datetime, timezone
from typing import Dict, List, Optional

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.flow.consts import MongoDBClusterRole
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mongodb.sub_task.rolling_restart import (
    add_mongos_restart_subflows,
    build_mongos_restart_subflow,
    build_rs_restart_subflow,
)
from backend.flow.engine.bamboo.scene.mongodb.sub_task.send_media import SendMedia
from backend.flow.utils.mongodb.mongodb_conf_file import (
    query_cluster_mongos_executor_pool,
    query_cluster_slow_op_thresholds,
    slow_op_conf_file_for_restart,
)
from backend.flow.utils.mongodb.mongodb_util import MongoUtil
from backend.flow.utils.mongodb.restart_target_resolver import (
    ClusterRestartPlan,
    InstanceRestartPayloadSerializer,
    batch_get_restart_node_credentials,
    collect_hosts,
    group_restart_targets_by_cluster,
    order_rs_members,
    resolve_restart_targets_from_infos,
)

logger = logging.getLogger("flow")


def resolve_mongos_restart_concurrency(
    mongos_count: int,
    concurrency: Optional[int] = None,
    serial_restart_mongos: Optional[bool] = None,
) -> int:
    """Decide how many mongos of one cluster restart at the same time."""
    if mongos_count <= 0:
        return 1
    if concurrency is not None:
        return min(max(1, concurrency), mongos_count)
    if serial_restart_mongos is True:
        return 1
    if serial_restart_mongos is False:
        return mongos_count
    return max(1, math.ceil(mongos_count / 3))


class MongoRestartInstanceFlow:
    """MongoDB instance restart: serial within RS; sharded cluster shards -> config -> mongos."""

    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.payload = data or {}
        self._validate_payload()

    def _validate_payload(self):
        uid = self.payload.get("uid")
        if uid is None or (isinstance(uid, str) and not uid.strip()):
            self.payload["uid"] = (
                f"mongo-instance-restart-{self.payload.get('bk_biz_id', 0)}-"
                f"{datetime.now(timezone.utc).strftime('%Y%m%d')}-"
                f"{self.root_id[:8]}"
            )
        serializer = InstanceRestartPayloadSerializer(data=self.payload)
        serializer.is_valid(raise_exception=True)
        self.payload = dict(serializer.validated_data)

    @staticmethod
    def _slow_op_threshold_ms(slow_by_conf_file: Optional[dict], node) -> Optional[int]:
        if not slow_by_conf_file:
            return None
        conf_file = slow_op_conf_file_for_restart(
            cluster_type=node.cluster_type,
            rs_type=node.rs_type,
            is_mongos=node.is_mongos or node.role == MongoDBClusterRole.Mongos.value,
        )
        return slow_by_conf_file.get(conf_file)

    @staticmethod
    def _build_rs_parallel_pipes(
        root_id: str,
        ticket_data: dict,
        file_path: str,
        rs_map: Dict[str, List],
        force: bool,
        credentials_map: dict,
        slow_by_conf_file: Optional[dict] = None,
    ) -> List:
        pipes = []
        for rs_key, members in rs_map.items():
            ordered_members = order_rs_members(members, force=force)
            rs_name = ordered_members[0].set_name if ordered_members else rs_key
            slow_ms = None
            if ordered_members:
                slow_ms = MongoRestartInstanceFlow._slow_op_threshold_ms(slow_by_conf_file, ordered_members[0])
            pipes.append(
                build_rs_restart_subflow(
                    root_id=root_id,
                    ticket_data=ticket_data,
                    file_path=file_path,
                    rs_name=rs_name,
                    members=ordered_members,
                    force=force,
                    credentials_map=credentials_map,
                    slow_op_threshold_ms=slow_ms,
                )
            )
        return pipes

    def _build_sharded_cluster_subflow(
        self,
        plan: ClusterRestartPlan,
        actuator_workdir: str,
        force: bool,
        credentials_map: dict,
        mongos_restart_concurrency: Optional[int],
        serial_restart_mongos: Optional[bool],
        mongos_executor_pool: Optional[dict],
        slow_by_conf_file: Optional[dict],
    ):
        cluster_sb = SubBuilder(root_id=self.root_id, data=self.payload)

        shard_pipes = self._build_rs_parallel_pipes(
            self.root_id,
            self.payload,
            actuator_workdir,
            plan.shard_rs,
            force,
            credentials_map,
            slow_by_conf_file,
        )
        if shard_pipes:
            cluster_sb.add_parallel_sub_pipeline(sub_flow_list=shard_pipes)

        for rs_key, members in plan.config_rs.items():
            ordered_members = order_rs_members(members, force=force)
            rs_name = ordered_members[0].set_name if ordered_members else rs_key
            slow_ms = None
            if ordered_members:
                slow_ms = self._slow_op_threshold_ms(slow_by_conf_file, ordered_members[0])
            cluster_sb.add_sub_pipeline(
                sub_flow=build_rs_restart_subflow(
                    root_id=self.root_id,
                    ticket_data=self.payload,
                    file_path=actuator_workdir,
                    rs_name=rs_name,
                    members=ordered_members,
                    force=force,
                    credentials_map=credentials_map,
                    slow_op_threshold_ms=slow_ms,
                )
            )

        mongos_pipes = []
        for mongos in sorted(plan.mongos, key=lambda n: (n.ip, n.port)):
            mongos_pipes.append(
                build_mongos_restart_subflow(
                    root_id=self.root_id,
                    ticket_data=self.payload,
                    file_path=actuator_workdir,
                    target=mongos,
                    force=force,
                    credentials_map=credentials_map,
                    mongos_executor_pool=mongos_executor_pool,
                    slow_op_threshold_ms=self._slow_op_threshold_ms(slow_by_conf_file, mongos),
                )
            )
        concurrency = resolve_mongos_restart_concurrency(
            len(mongos_pipes), mongos_restart_concurrency, serial_restart_mongos
        )
        add_mongos_restart_subflows(cluster_sb, mongos_pipes, concurrency)

        return cluster_sb.build_sub_process(sub_name=_("MongoDB-分片集群重启-cluster_id:{}").format(plan.cluster_id))

    def start(self):
        force = bool(self.payload.get("force", False))
        mongos_restart_concurrency = self.payload.get("mongos_restart_concurrency")
        serial_restart_mongos = self.payload.get("serial_restart_mongos")
        update_mongos_conf = bool(self.payload.get("update_mongos_conf", True))
        targets = resolve_restart_targets_from_infos(
            self.payload["infos"],
            bk_biz_id=self.payload["bk_biz_id"],
            bk_cloud_id=self.payload["bk_cloud_id"],
        )
        credentials_map = batch_get_restart_node_credentials(targets)
        cluster_plans = group_restart_targets_by_cluster(targets)

        pipeline = Builder(root_id=self.root_id, data=self.payload)
        actuator_workdir = MongoUtil().get_mongodb_os_conf()["file_path"]
        file_list = GetFileList(db_type=DBType.MongoDB).mongodb_actuator_pkg()
        bk_host_list = collect_hosts(targets)
        if file_list and bk_host_list:
            pipeline.add_act(
                **SendMedia.act(
                    act_name=_("MongoDB-重启介质下发"),
                    file_list=file_list,
                    bk_host_list=bk_host_list,
                    file_target_path=actuator_workdir,
                )
            )

        mongos_pool_by_cluster = {}
        slow_by_cluster = {}
        for plan in cluster_plans.values():
            cluster = Cluster.objects.get(id=plan.cluster_id)
            slow_by_cluster[plan.cluster_id] = query_cluster_slow_op_thresholds(cluster)
            if update_mongos_conf and plan.mongos:
                mongos_pool_by_cluster[plan.cluster_id] = query_cluster_mongos_executor_pool(cluster)

        top_parallel_pipes: List = []
        for plan in cluster_plans.values():
            if plan.cluster_type == ClusterType.MongoShardedCluster.value:
                top_parallel_pipes.append(
                    self._build_sharded_cluster_subflow(
                        plan,
                        actuator_workdir,
                        force,
                        credentials_map,
                        mongos_restart_concurrency,
                        serial_restart_mongos,
                        mongos_pool_by_cluster.get(plan.cluster_id),
                        slow_by_cluster.get(plan.cluster_id),
                    )
                )
            else:
                top_parallel_pipes.extend(
                    self._build_rs_parallel_pipes(
                        self.root_id,
                        self.payload,
                        actuator_workdir,
                        plan.shard_rs,
                        force,
                        credentials_map,
                        slow_by_cluster.get(plan.cluster_id),
                    )
                )

        if not top_parallel_pipes:
            raise ValueError(_("no MongoDB instances to restart"))

        pipeline.add_parallel_sub_pipeline(sub_flow_list=top_parallel_pipes)
        pipeline.run_pipeline()

    def multi_instance_restart_flow(self):
        """multi instance restart流程（兼容旧 controller 调用）"""
        self.start()
