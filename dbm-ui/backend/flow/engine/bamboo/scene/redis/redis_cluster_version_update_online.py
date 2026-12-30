# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Backward-compatible facade re-exporting RedisClusterVersionUpdateOnline and shared helpers from
`backend.flow.engine.bamboo.scene.redis.redis_version_update`.
"""
from backend.flow.engine.bamboo.scene.redis.redis_version_update import (
    _FLUSH_AFTER_UPGRADE_SUPPORTED_CLUSTER_TYPES,
    _SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES,
    _SYNC_WAIT_TIMEOUT_SECONDS,
    _VERSION_UPDATE_ALARM_SHIELD_SECONDS,
    ClusterMeta,
    MetaUpdateOption,
    PackageFileCache,
    PairPlan,
    PrecheckSpec,
    PrecheckTargetSpec,
    RedisClusterVersionUpdateOnline,
    RedisVersionUpdatePlanner,
    UpgradePlan,
    _apply_empty_start_params,
    _apply_upgrade_pkg_params,
    _build_conf_redispatch_infos,
    _build_sync_masters,
    _parse_positive_int,
    _upgrade_owns_replication,
    build_upgrade_plan,
    get_cluster_ids_from_info_item,
    get_newest_version,
    is_major_version_ge,
    major_version_rank,
    make_act_kwargs,
)
from backend.flow.plugins.components.collections.common.empty_node import EmptyNodeComponent
from backend.flow.utils.redis.redis_context_dataclass import CommonContext

__all__ = [
    "ClusterMeta",
    "CommonContext",
    "EmptyNodeComponent",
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
    "build_upgrade_plan",
    "get_cluster_ids_from_info_item",
    "get_newest_version",
    "is_major_version_ge",
    "major_version_rank",
    "make_act_kwargs",
]
