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
from typing import Dict, List, Set, Tuple

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_services.redis.util import (
    is_predixy_standalone_type,
    is_redis_cluster_protocal,
    is_twemproxy_proxy_type,
)
from backend.flow.consts import DEFAULT_LAST_IO_SECOND_AGO, DEFAULT_MASTER_DIFF_TIME, SyncType
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.redis.atom_jobs.redis_makesync import RedisMakeSyncAtomJob
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    MetaUpdateOption,
    PackageFileCache,
    _upgrade_owns_replication,
    add_act,
    add_built_act,
    add_host_dbmon_acts,
    add_tail_sub_pipeline,
    build_act,
    build_alarm_shield_act,
    build_cluster_major_version_act,
    build_dbconfig_version_act,
    build_disable_alarm_shield_act,
    build_payload_init_act,
    build_refresh_version_act,
    build_storage_upgrade_act,
    get_newest_version,
    make_act_kwargs,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import ClusterMeta
from backend.flow.plugins.components.collections.common.empty_node import EmptyNodeComponent
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradePackageResolver, RedisUpgradeTarget

_DEFAULT_SWITCH_CONDITION = {
    "is_check_sync": True,
    "slave_master_diff_time": DEFAULT_MASTER_DIFF_TIME,
    "last_io_second_ago": DEFAULT_LAST_IO_SECOND_AGO,
    "can_write_before_switch": True,
    "sync_type": SyncType.SYNC_MS.value,
}


def build_cluster_backend_upgrade_sub_flow(
    root_id: str,
    data: Dict,
    cluster_meta: ClusterMeta,
    version_pairs: Dict[int, Tuple[str, ...]],
    upgrade_targets: Dict[int, RedisUpgradeTarget],
    file_cache: PackageFileCache,
):
    """Build backend upgrade sub-pipeline for non-TendisRedisInstance cluster types."""
    if cluster_meta.cluster_type == ClusterType.TendisRedisInstance:
        raise Exception(_("TendisRedisInstance 集群 {} 应通过 instance_pair_buckets 派发").format(cluster_meta.immute_domain))

    version_pipelines, target_major_versions, cc_update_acts, role_meta_acts = [], [], [], []
    dbmon_reinstall_ips: Set[str] = set()

    for db_version_id, ips in version_pairs.items():
        upgrade_target = upgrade_targets[db_version_id]
        target_major_version = RedisUpgradePackageResolver.series_name(upgrade_target)
        target_major_versions.append(target_major_version)
        ips_set = set(ips)
        target_process, target_cc_acts, target_role_acts = _build_version_upgrade_sub_flow(
            root_id, data, cluster_meta, target_major_version, upgrade_target, ips_set, file_cache
        )
        version_pipelines.append(target_process)
        cc_update_acts.extend(target_cc_acts)
        role_meta_acts.extend(target_role_acts)
        dbmon_reinstall_ips.update(ips_set)

    sub_builder = SubBuilder(root_id=root_id, data=data)
    add_built_act(sub_builder, build_payload_init_act(cluster_meta))
    add_built_act(
        sub_builder,
        build_alarm_shield_act(
            cluster_meta.bk_cloud_id, dbmon_reinstall_ips, cluster_meta, fallback_bk_biz_id=data.get("bk_biz_id")
        ),
    )
    sub_builder.add_parallel_sub_pipeline(sub_flow_list=version_pipelines)

    newest_version = get_newest_version(cluster_meta.major_version, target_major_versions)
    add_tail_sub_pipeline(
        root_id,
        data,
        sub_builder,
        stages=[
            (False, cc_update_acts),
            (True, role_meta_acts),
            (
                True,
                [
                    build_cluster_major_version_act(cluster_meta, [cluster_meta.cluster_id], newest_version),
                    build_refresh_version_act(cluster_meta, MetaUpdateOption.UPDATE_STORAGE),
                    build_dbconfig_version_act(cluster_meta, newest_version),
                ],
            ),
        ],
        sub_name=_("Backend数据更新收尾"),
    )
    add_host_dbmon_acts(sub_builder, cluster_meta.bk_cloud_id, dbmon_reinstall_ips)
    add_built_act(sub_builder, build_disable_alarm_shield_act(cluster_meta.bk_cloud_id, cluster_meta))
    return sub_builder.build_sub_process(sub_name=_("集群{}-Backend升级").format(cluster_meta.cluster_name))


def _build_version_upgrade_sub_flow(
    root_id: str,
    data: Dict,
    cluster_meta: ClusterMeta,
    target_major_version: str,
    upgrade_target: RedisUpgradeTarget,
    ips: Set[str],
    file_cache: PackageFileCache,
) -> Tuple[object, List[Dict], List[Dict]]:
    pipeline = SubBuilder(root_id=root_id, data=data)

    # 1. 下发介质包
    add_act(
        pipeline,
        _("目标IP 下发介质包"),
        TransFileComponent.code,
        bk_cloud_id=cluster_meta.bk_cloud_id,
        exec_ip=sorted(ips),
        file_list=file_cache.backend_files(target_major_version, upgrade_target=upgrade_target),
    )

    # 2. 升级 Slave 节点
    slave_acts = [
        build_storage_upgrade_act(
            act_name=_("old_slave:{} 版本升级").format(ip),
            cluster_metas=[cluster_meta],
            ip=ip,
            ports=ports,
            role=InstanceRole.REDIS_SLAVE.value,
            port_field="slave_ports",
            target_major_version=target_major_version,
            upgrade_target=upgrade_target,
        )
        for ip, ports in cluster_meta.slave_ports.items()
        if ip in ips
    ]
    if slave_acts:
        pipeline.add_parallel_acts(acts_list=slave_acts)
    else:
        pipeline.add_act(act_name=_("无Slave需随Master升级"), act_component_code=EmptyNodeComponent.code, kwargs={})

    # 3. 如包含 Master, 执行切换及旧 Master 升级
    pairs_to_switch = [pair for pair in cluster_meta.master_slave_ins_pairs if pair["master"]["ip"] in ips]
    cluster_type = cluster_meta.cluster_type
    if pairs_to_switch:
        if is_redis_cluster_protocal(cluster_type):
            _add_redis_cluster_switch_and_master_upgrade(
                pipeline, cluster_meta, target_major_version, upgrade_target, ips, pairs_to_switch
            )
        elif is_twemproxy_proxy_type(cluster_type) or is_predixy_standalone_type(cluster_type):
            _add_twemproxy_switch_and_master_upgrade(
                root_id, data, pipeline, cluster_meta, target_major_version, upgrade_target, ips, pairs_to_switch
            )
        else:
            raise NotImplementedError("cluster_type:{} is not supported to switch".format(cluster_type))

    cc_update_acts, role_meta_acts = _build_metadata_update_acts(cluster_meta, ips) if pairs_to_switch else ([], [])
    return (
        pipeline.build_sub_process(sub_name=_("目标版本-{}").format(target_major_version)),
        cc_update_acts,
        role_meta_acts,
    )


def _add_redis_cluster_switch_and_master_upgrade(
    pipeline: SubBuilder,
    cluster_meta: ClusterMeta,
    target_major_version: str,
    upgrade_target: RedisUpgradeTarget,
    ips: Set[str],
    pairs_to_switch: List[Dict],
):
    add_act(
        pipeline,
        _("{} 集群:{}执行 cluster failover").format(cluster_meta.first_master_ip, cluster_meta.cluster_name),
        ExecuteDBActuatorScriptComponent.code,
        bk_cloud_id=cluster_meta.bk_cloud_id,
        exec_ip=cluster_meta.first_master_ip,
        cluster={
            "cluster_id": cluster_meta.cluster_id,
            "bk_biz_id": cluster_meta.bk_biz_id,
            "redis_master_slave_pairs": pairs_to_switch,
            "cluster_type": cluster_meta.cluster_type,
            "force": False,
        },
        payload_func=RedisActPayload.redis_cluster_failover.__name__,
    )
    pipeline.add_parallel_acts(
        acts_list=[
            build_storage_upgrade_act(
                act_name=_("new slave:{} 版本升级").format(ip),
                cluster_metas=[cluster_meta],
                ip=ip,
                ports=ports,
                role=InstanceRole.REDIS_SLAVE.value,
                port_field="master_ports",
                target_major_version=target_major_version,
                upgrade_target=upgrade_target,
                include_sync_masters=True,
            )
            for ip, ports in cluster_meta.master_ports.items()
            if ip in ips
        ]
    )


def _add_twemproxy_switch_and_master_upgrade(
    root_id: str,
    data: Dict,
    pipeline: SubBuilder,
    cluster_meta: ClusterMeta,
    target_major_version: str,
    upgrade_target: RedisUpgradeTarget,
    ips: Set[str],
    pairs_to_switch: List[Dict],
):
    first_master_ip = cluster_meta.first_master_ip
    switch_cluster = {
        "cluster_id": cluster_meta.cluster_id,
        "immute_domain": cluster_meta.immute_domain,
        "cluster_type": cluster_meta.cluster_type,
        "switch_condition": dict(_DEFAULT_SWITCH_CONDITION),
        "switch_info": pairs_to_switch,
    }
    for act_name, payload_func in (
        (
            _("切换检查-{}-{}").format(cluster_meta.immute_domain, first_master_ip),
            RedisActPayload.redis__switch_precheck_4_scene.__name__,
        ),
        (_("集群:{} 主从切换").format(cluster_meta.cluster_name), RedisActPayload.redis__switch_4_scene.__name__),
    ):
        add_act(
            pipeline,
            act_name,
            ExecuteDBActuatorScriptComponent.code,
            bk_cloud_id=cluster_meta.bk_cloud_id,
            exec_ip=first_master_ip,
            cluster=dict(switch_cluster),
            payload_func=payload_func,
        )

    if is_twemproxy_proxy_type(cluster_meta.cluster_type):
        add_act(
            pipeline,
            _("{}-检查切换状态").format(first_master_ip),
            ExecuteDBActuatorScriptComponent.code,
            bk_cloud_id=cluster_meta.bk_cloud_id,
            exec_ip=first_master_ip,
            cluster={
                "cluster_id": cluster_meta.cluster_id,
                "immute_domain": cluster_meta.immute_domain,
                "cluster_type": cluster_meta.cluster_type,
            },
            payload_func=RedisActPayload.redis_twemproxy_backends_4_scene.__name__,
        )

    cluster_type = cluster_meta.cluster_type
    pipeline.add_parallel_acts(
        acts_list=[
            build_storage_upgrade_act(
                act_name=_("new slave:{} 版本升级").format(ip),
                cluster_metas=[cluster_meta],
                ip=ip,
                ports=ports,
                role=InstanceRole.REDIS_MASTER.value,
                port_field="master_ports",
                target_major_version=target_major_version,
                upgrade_target=upgrade_target,
                include_sync_masters=_upgrade_owns_replication(cluster_type),
                include_flush_after_upgrade=True,
                force_sync_wait_timeout=is_predixy_standalone_type(cluster_type),
            )
            for ip, ports in cluster_meta.master_ports.items()
            if ip in ips
        ]
    )

    if not _upgrade_owns_replication(cluster_type):
        _add_master_to_slave_sync_acts(root_id, data, pipeline, cluster_meta, ips)


def _add_master_to_slave_sync_acts(
    root_id: str, data: Dict, pipeline: SubBuilder, cluster_meta: ClusterMeta, ips: Set[str]
):
    """TendisSSD old_master -> new_slave 建同步 (无 DBConfig RPC, 复用预加载的 server_shards)."""
    child_pipelines = []
    for master_ip, master_ports in cluster_meta.master_ports.items():
        if master_ip not in ips:
            continue
        slave_ip = cluster_meta.master_ip_to_slave_ip[master_ip]
        slave_ports = cluster_meta.slave_ports[slave_ip]
        sync_kwargs = make_act_kwargs(bk_cloud_id=cluster_meta.bk_cloud_id)
        sync_kwargs.cluster = {
            "bk_biz_id": cluster_meta.bk_biz_id,
            "bk_cloud_id": cluster_meta.bk_cloud_id,
            "immute_domain": cluster_meta.immute_domain,
            "cluster_type": cluster_meta.cluster_type,
            "cluster_name": cluster_meta.cluster_name,
        }
        sync_param = {
            "sync_type": SyncType.SYNC_MS,
            "origin_1": slave_ip,
            "sync_dst1": master_ip,
            "ins_link": [{"origin_1": str(slave_ports[i]), "sync_dst1": str(p)} for i, p in enumerate(master_ports)],
            "server_shards": cluster_meta.server_shards.get(slave_ip, {}),
            "cache_backup_mode": "",
        }
        child_pipelines.append(
            RedisMakeSyncAtomJob(root_id=root_id, ticket_data=data, sub_kwargs=sync_kwargs, params=sync_param)
        )
    pipeline.add_parallel_sub_pipeline(child_pipelines)


def _build_metadata_update_acts(cluster_meta: ClusterMeta, ips: Set[str]) -> Tuple[List[Dict], List[Dict]]:
    """构造切换后、dbmon 重装前必须完成的 CC 和主从元数据更新动作."""
    sync_relation, role_meta_acts = [], []
    for master_ip, master_ports in cluster_meta.master_ports.items():
        if master_ip not in ips:
            continue
        slave_ip = cluster_meta.master_ip_to_slave_ip[master_ip]
        slave_ports = cluster_meta.slave_ports[slave_ip]
        sync_relation.extend(
            {"ejector": {"ip": master_ip, "port": int(p)}, "receiver": {"ip": slave_ip, "port": int(slave_ports[i])}}
            for i, p in enumerate(master_ports)
        )
        role_meta_acts.append(
            build_act(
                act_name=_("old_master({})-old_slave({})-刷新集群元数据的主从信息").format(master_ip, slave_ip),
                act_component_code=RedisDBMetaComponent.code,
                bk_cloud_id=cluster_meta.bk_cloud_id,
                cluster={
                    "bk_biz_id": cluster_meta.bk_biz_id,
                    "bk_cloud_id": cluster_meta.bk_cloud_id,
                    "cluster_id": cluster_meta.cluster_id,
                    "meta_update_ip": master_ip,
                    "meta_update_ports": list(master_ports),
                    "meta_update_status": InstanceStatus.RUNNING.value,
                    "meta_func_name": RedisDBMeta.instances_failover_4_scene.__name__,
                },
            )
        )

    cc_update_act = build_act(
        act_name=_("CC信息更新"),
        act_component_code=RedisDBMetaComponent.code,
        bk_cloud_id=cluster_meta.bk_cloud_id,
        cluster={
            "bk_biz_id": cluster_meta.bk_biz_id,
            "bk_cloud_id": cluster_meta.bk_cloud_id,
            "immute_domain": cluster_meta.immute_domain,
            "cluster_type": cluster_meta.cluster_type,
            "cluster_name": cluster_meta.cluster_name,
            "cluster_id": cluster_meta.cluster_id,
            "switch_condition": dict(_DEFAULT_SWITCH_CONDITION),
            "sync_relation": sync_relation,
            "meta_func_name": RedisDBMeta.tendis_switch_4_scene.__name__,
        },
    )
    return [cc_update_act], role_meta_acts
