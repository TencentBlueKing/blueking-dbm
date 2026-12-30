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
from backend.flow.engine.bamboo.scene.redis.redis_version_update.cluster_builder import (
    build_cluster_backend_upgrade_sub_flow,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    _FLUSH_AFTER_UPGRADE_SUPPORTED_CLUSTER_TYPES,
    _SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES,
    _SYNC_WAIT_TIMEOUT_SECONDS,
    _VERSION_UPDATE_ALARM_SHIELD_SECONDS,
    MetaUpdateOption,
    PackageFileCache,
    _apply_empty_start_params,
    _apply_upgrade_pkg_params,
    _build_conf_redispatch_infos,
    _build_sync_masters,
    _parse_positive_int,
    _upgrade_owns_replication,
    get_cluster_ids_from_info_item,
    get_newest_version,
    is_major_version_ge,
    major_version_rank,
    make_act_kwargs,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.flow import RedisClusterVersionUpdateOnline
from backend.flow.engine.bamboo.scene.redis.redis_version_update.instance_builder import (
    build_instance_pair_upgrade_sub_flow,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import (
    ClusterMeta,
    PairPlan,
    PrecheckSpec,
    PrecheckTargetSpec,
    UpgradePlan,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.planner import (
    RedisVersionUpdatePlanner,
    build_upgrade_plan,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.proxy_builder import build_proxy_upgrade_sub_flow

__all__ = [
    "ClusterMeta",
    "MetaUpdateOption",
    "PackageFileCache",
    "PairPlan",
    "PrecheckSpec",
    "PrecheckTargetSpec",
    "RedisClusterVersionUpdateOnline",
    "RedisVersionUpdatePlanner",
    "UpgradePlan",
    "_FLUSH_AFTER_UPGRADE_SUPPORTED_CLUSTER_TYPES",
    "_SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES",
    "_SYNC_WAIT_TIMEOUT_SECONDS",
    "_VERSION_UPDATE_ALARM_SHIELD_SECONDS",
    "_apply_empty_start_params",
    "_apply_upgrade_pkg_params",
    "_build_conf_redispatch_infos",
    "_build_sync_masters",
    "_parse_positive_int",
    "_upgrade_owns_replication",
    "build_cluster_backend_upgrade_sub_flow",
    "build_instance_pair_upgrade_sub_flow",
    "build_proxy_upgrade_sub_flow",
    "build_upgrade_plan",
    "get_cluster_ids_from_info_item",
    "get_newest_version",
    "is_major_version_ge",
    "major_version_rank",
    "make_act_kwargs",
]
