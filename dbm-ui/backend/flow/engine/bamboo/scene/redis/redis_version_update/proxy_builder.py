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
from typing import Dict, Tuple

from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.redis.atom_jobs import ClusterProxysUpgradeAtomJob
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    MetaUpdateOption,
    PackageFileCache,
    add_tail_sub_pipeline,
    build_alarm_shield_act,
    build_disable_alarm_shield_act,
    build_refresh_version_act,
    make_act_kwargs,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import ClusterMeta
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget


def build_proxy_upgrade_sub_flow(
    root_id: str,
    data: Dict,
    cluster_meta: ClusterMeta,
    version_pairs: Dict[int, Tuple[str, ...]],
    upgrade_targets: Dict[int, RedisUpgradeTarget],
    file_cache: PackageFileCache,
):
    """Build proxy upgrade sub-pipeline for a single cluster without build-time RPCs or plaintext passwords."""
    cluster_info = cluster_meta.to_proxy_atom_cluster_info()
    version_pipelines = [
        ClusterProxysUpgradeAtomJob(
            root_id,
            data,
            make_act_kwargs(bk_cloud_id=cluster_meta.bk_cloud_id),
            {
                "cluster_domain": cluster_meta.immute_domain,
                "cluster_info": cluster_info,
                "file_list": file_cache.proxy_files(cluster_meta.cluster_type, upgrade_target=upgrade_targets[vid]),
                "target_ips": list(ips),
                "upgrade_target": upgrade_targets[vid].to_dict(),
                "alarm_shield": build_alarm_shield_act(
                    cluster_meta.bk_cloud_id, ips, cluster_meta, fallback_bk_biz_id=data.get("bk_biz_id")
                ),
                "disable_alarm_shield": (
                    build_disable_alarm_shield_act(cluster_meta.bk_cloud_id, cluster_meta) if ips else None
                ),
            },
        )
        for vid, ips in version_pairs.items()
    ]

    cluster_process_builder = SubBuilder(root_id=root_id, data=data)
    if version_pipelines:
        cluster_process_builder.add_parallel_sub_pipeline(sub_flow_list=version_pipelines)
        add_tail_sub_pipeline(
            root_id,
            data,
            cluster_process_builder,
            stages=[(True, [build_refresh_version_act(cluster_meta, MetaUpdateOption.UPDATE_PROXY)])],
            sub_name=_("Proxy数据更新收尾"),
        )
    return cluster_process_builder.build_sub_process(_("集群{}-Proxy升级").format(cluster_meta.cluster_name))
