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
from typing import Dict, List, Optional

from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.redis.redis_version_update.cluster_builder import (
    build_cluster_backend_upgrade_sub_flow,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    MetaUpdateOption,
    PackageFileCache,
    get_cluster_ids_from_info_item,
    get_newest_version,
    is_major_version_ge,
    major_version_rank,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.instance_builder import (
    build_instance_pair_upgrade_sub_flow,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import UpgradePlan
from backend.flow.engine.bamboo.scene.redis.redis_version_update.planner import build_upgrade_plan
from backend.flow.engine.bamboo.scene.redis.redis_version_update.proxy_builder import build_proxy_upgrade_sub_flow
from backend.flow.plugins.components.collections.redis.redis_submit_backup_ticket import (
    DEFAULT_AUTO_TERMINATE_SECONDS,
    RedisSubmitBackupTicketComponent,
)
from backend.flow.plugins.components.collections.redis.redis_version_update_precheck import (
    RedisVersionUpdatePrecheckComponent,
)
from backend.flow.utils.redis.redis_context_dataclass import CommonContext

logger = logging.getLogger("flow")


class RedisClusterVersionUpdateOnline(object):
    """Redis 集群在线版本升级流程编排器.

    两阶段设计:
    - 构建期 (`precheck()`): 纯 DB 批量预加载 + 静态拓扑/版本/模块/配对校验 (零外部 RPC).
    - 运行期 DAG: 单一汇总预检节点 (`RedisVersionUpdatePrecheckComponent`) ->
      并行 Proxy 升级子流程 -> 并行 Backend 升级子流程 -> 自动提交备份单据 (仅 Backend 升级).
    """

    MetaUpdateOption = MetaUpdateOption

    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.data = data
        self.plan: Optional[UpgradePlan] = None
        self.precheck()

    def precheck(self):
        """构建期纯 DB 静态预检与计划生成."""
        self.plan = build_upgrade_plan(self.data)

    @property
    def target_db_versions(self):
        return self.plan.target_db_versions if self.plan else {}

    @property
    def upgrade_targets(self):
        return self.plan.upgrade_targets if self.plan else {}

    @staticmethod
    def get_cluster_ids_from_info_item(info_item: Dict) -> List[int]:
        return get_cluster_ids_from_info_item(info_item)

    @staticmethod
    def _major_version_rank(version: str):
        return major_version_rank(version)

    @classmethod
    def _is_major_version_ge(cls, candidate: str, current: str) -> bool:
        return is_major_version_ge(candidate, current)

    @classmethod
    def _get_newest_version(cls, current_version: str, target_versions: List[str]) -> str:
        return get_newest_version(current_version, target_versions)

    def version_update_flow(self):
        """构建并提交 Redis 在线版本升级 Bamboo 流水线."""
        redis_pipeline = Builder(root_id=self.root_id, data=self.data)
        plan = self.plan
        if plan is None:
            plan = build_upgrade_plan(self.data)
            self.plan = plan

        file_cache = PackageFileCache()

        # 1. 单一汇总运行态预检节点 (位于所有并行升级分支之前, 控制全局下游并发上限)
        if plan.precheck_spec.cluster_ids:
            redis_pipeline.add_act(
                act_name=_("版本升级汇总预检"),
                act_component_code=RedisVersionUpdatePrecheckComponent.code,
                kwargs=plan.precheck_spec.to_kwargs(),
            )

        # 2. 先并行升级 Proxy
        if plan.proxy_targets:
            proxy_pipelines = [
                build_proxy_upgrade_sub_flow(
                    root_id=self.root_id,
                    data=self.data,
                    cluster_meta=plan.clusters[cid],
                    version_pairs=target_pairs,
                    upgrade_targets=plan.upgrade_targets,
                    file_cache=file_cache,
                )
                for cid, target_pairs in plan.proxy_targets.items()
            ]
            if proxy_pipelines:
                redis_pipeline.add_parallel_sub_pipeline(proxy_pipelines)

        # 3. 再并行升级 Backend (非主从集群 + TendisRedisInstance 物理 pair)
        storage_pipelines = []
        for cid, target_pairs in plan.backend_cluster_targets.items():
            storage_pipelines.append(
                build_cluster_backend_upgrade_sub_flow(
                    root_id=self.root_id,
                    data=self.data,
                    cluster_meta=plan.clusters[cid],
                    version_pairs=target_pairs,
                    upgrade_targets=plan.upgrade_targets,
                    file_cache=file_cache,
                )
            )
        for pair_plan in plan.instance_pairs.values():
            storage_pipelines.append(
                build_instance_pair_upgrade_sub_flow(
                    root_id=self.root_id,
                    data=self.data,
                    pair_plan=pair_plan,
                    clusters=plan.clusters,
                    file_cache=file_cache,
                )
            )
        if storage_pipelines:
            redis_pipeline.add_parallel_sub_pipeline(storage_pipelines)

        # 4. 存储层升级完成后自动提交 Redis 备份单据 (仅升级 Proxy 时不触发)
        upgraded_cluster_ids = plan.backend_cluster_ids()
        if upgraded_cluster_ids:
            redis_pipeline.add_act(
                act_name=_("自动提交Redis备份单据"),
                act_component_code=RedisSubmitBackupTicketComponent.code,
                kwargs={
                    "cluster_ids": upgraded_cluster_ids,
                    "bk_biz_id": self.data["bk_biz_id"],
                    "created_by": self.data.get("created_by"),
                    "backup_target": "slave",
                    "backup_type": "normal_backup",
                    "auto_terminate_seconds": DEFAULT_AUTO_TERMINATE_SECONDS,
                    "parent_ticket_id": self.data.get("uid"),
                    "remark": _("Redis集群版本升级完成后自动提交备份单据"),
                },
            )

        redis_pipeline.run_pipeline(init_trans_data_class=CommonContext())
