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
from typing import Dict, List

from django.utils.translation import gettext as _

from backend.db_meta.enums import InstanceRole
from backend.flow.consts import DEFAULT_LAST_IO_SECOND_AGO, DEFAULT_MASTER_DIFF_TIME, SwitchType, SyncType
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    MetaUpdateOption,
    PackageFileCache,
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
    build_redis_instance_role_meta_act,
    build_refresh_version_act,
    build_storage_upgrade_act,
    get_newest_version,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import ClusterMeta, PairPlan
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradePackageResolver

_INSTANCE_SWITCH_CONDITION = {
    "switch_option": SwitchType.SWITCH_WITH_CONFIRM.value,
    "is_check_sync": True,
    "sync_type": SyncType.SYNC_MS.value,
    "slave_master_diff_time": DEFAULT_MASTER_DIFF_TIME,
    "last_io_second_ago": DEFAULT_LAST_IO_SECOND_AGO,
    "can_write_before_switch": True,
}


def build_instance_pair_upgrade_sub_flow(
    root_id: str, data: Dict, pair_plan: PairPlan, clusters: Dict[int, ClusterMeta], file_cache: PackageFileCache
):
    """Build TendisRedisInstance physical (master_ip, slave_ip) pair sub-pipeline."""
    sub_pipeline = SubBuilder(root_id=root_id, data=data)
    master_ip, slave_ip = pair_plan.master_ip, pair_plan.slave_ip
    cluster_ids = list(pair_plan.cluster_ids)
    target_major_version = RedisUpgradePackageResolver.series_name(pair_plan.upgrade_target)

    cluster_metas: List[ClusterMeta] = []
    master_ports_union = list(pair_plan.master_ports_union)
    slave_ports_union = list(pair_plan.slave_ports_union)
    compute_ports = not master_ports_union or not slave_ports_union
    if compute_ports:
        master_ports_union, slave_ports_union = [], []

    for cid in cluster_ids:
        cm = clusters[cid]
        if master_ip not in cm.master_ports or slave_ip not in cm.slave_ports:
            raise Exception(
                _("集群 {} 的主从拓扑 {} 与 pair ({}/{}) 不一致").format(
                    cm.immute_domain, cm.master_ip_to_slave_ip, master_ip, slave_ip
                )
            )
        cluster_metas.append(cm)
        if compute_ports:
            master_ports_union.extend(cm.master_ports[master_ip])
            slave_ports_union.extend(cm.slave_ports[slave_ip])

    anchor_meta = cluster_metas[0]
    bk_cloud_id = anchor_meta.bk_cloud_id
    all_ips = [master_ip, slave_ip] if pair_plan.upgrade_master else [slave_ip]

    # 1) 初始化配置 + 屏蔽告警 + 下发介质包
    add_built_act(sub_pipeline, build_payload_init_act(anchor_meta))
    add_built_act(
        sub_pipeline,
        build_alarm_shield_act(
            bk_cloud_id, all_ips, anchor_meta, fallback_bk_biz_id=data.get("bk_biz_id"), cluster_ids=cluster_ids
        ),
    )
    add_act(
        sub_pipeline,
        _("主从IP 下发介质包"),
        TransFileComponent.code,
        bk_cloud_id=bk_cloud_id,
        exec_ip=all_ips,
        file_list=file_cache.backend_files(target_major_version, upgrade_target=pair_plan.upgrade_target),
    )

    # 2) 升级 slave (host 级别一次完成所有端口)
    add_built_act(
        sub_pipeline,
        build_storage_upgrade_act(
            act_name=_("old_slave:{} 版本升级至 {}").format(slave_ip, target_major_version),
            cluster_metas=cluster_metas,
            ip=slave_ip,
            ports=slave_ports_union,
            role=InstanceRole.REDIS_SLAVE.value,
            port_field="slave_ports",
            target_major_version=target_major_version,
            upgrade_target=pair_plan.upgrade_target,
        ),
    )

    # 3) 仅升级 slave vs 主从切换并升级 master
    if pair_plan.upgrade_master:
        _add_instance_switch_and_master_upgrade(
            root_id, data, sub_pipeline, pair_plan, cluster_metas, master_ports_union, slave_ports_union
        )
    else:
        add_tail_sub_pipeline(
            root_id,
            data,
            sub_pipeline,
            stages=[(True, [build_refresh_version_act(cluster_metas, MetaUpdateOption.UPDATE_STORAGE)])],
            sub_name=_("数据更新收尾"),
        )

    # 4) 重装 dbmon + 解除告警屏蔽
    add_host_dbmon_acts(sub_pipeline, bk_cloud_id, all_ips)
    add_built_act(sub_pipeline, build_disable_alarm_shield_act(bk_cloud_id, anchor_meta))

    return sub_pipeline.build_sub_process(
        sub_name=_("主从pair {}/{} 目标版本-{}").format(master_ip, slave_ip, target_major_version)
    )


def _add_instance_switch_and_master_upgrade(
    root_id: str,
    data: Dict,
    sub_pipeline: SubBuilder,
    pair_plan: PairPlan,
    cluster_metas: List[ClusterMeta],
    master_ports_union: List[int],
    slave_ports_union: List[int],
):
    anchor_meta = cluster_metas[0]
    bk_cloud_id = anchor_meta.bk_cloud_id
    cluster_ids = list(pair_plan.cluster_ids)
    master_ip, slave_ip = pair_plan.master_ip, pair_plan.slave_ip
    target_major_version = RedisUpgradePackageResolver.series_name(pair_plan.upgrade_target)

    # 7.1) slave 上执行 config set, 准备承担写角色
    add_act(
        sub_pipeline,
        _("old_slave:{} slave-read-only设置为no").format(slave_ip),
        ExecuteDBActuatorScriptComponent.code,
        bk_cloud_id=bk_cloud_id,
        exec_ip=slave_ip,
        cluster={
            "ip": slave_ip,
            "ports": slave_ports_union,
            "role": InstanceRole.REDIS_SLAVE.value,
            "sync_to_config_file": True,
            "config_set_map": {"slave-read-only": "no", "appendonly": "no"},
        },
        payload_func=RedisActPayload.redis_config_set.__name__,
    )

    # 7.2) 人工确认 (切换前) + 7.3) 域名切换
    sub_pipeline.add_act(act_name=_("人工确认(切换前)"), act_component_code=PauseComponent.code, kwargs={})
    add_act(
        sub_pipeline,
        _("cluster:{} 域名指向修改").format(cluster_ids),
        RedisDBMetaComponent.code,
        bk_cloud_id=bk_cloud_id,
        cluster={
            "cluster_ids": cluster_ids,
            "meta_func_name": RedisDBMeta.switch_dns_for_redis_instance_version_upgrade.__name__,
        },
    )

    # 7.4 & 7.5) 切换前 precheck + 执行切换: 保留 per-cluster 并发粒度
    for act_name, payload_func in (
        (_("Slave-{}-提升前的切换检查").format(slave_ip), RedisActPayload.redis__switch_precheck_4_scene.__name__),
        (_("Slave({})-提升为master").format(slave_ip), RedisActPayload.redis__switch_4_scene.__name__),
    ):
        sub_pipeline.add_parallel_acts(
            acts_list=[
                build_act(
                    act_name=act_name,
                    act_component_code=ExecuteDBActuatorScriptComponent.code,
                    bk_cloud_id=bk_cloud_id,
                    exec_ip=slave_ip,
                    cluster={
                        "cluster_id": cm.cluster_id,
                        "db_version": cm.major_version,
                        "immute_domain": cm.immute_domain,
                        "cluster_type": cm.cluster_type,
                        "switch_condition": dict(_INSTANCE_SWITCH_CONDITION),
                        "switch_info": list(cm.master_slave_ins_pairs),
                    },
                    payload_func=payload_func,
                )
                for cm in cluster_metas
            ]
        )

    # 7.6) 切换后人工确认 + 7.7) 升级 old master (作为 new_slave 起来并建同步)
    sub_pipeline.add_act(act_name=_("人工确认(请验证流量已切到新master)"), act_component_code=PauseComponent.code, kwargs={})
    add_built_act(
        sub_pipeline,
        build_storage_upgrade_act(
            act_name=_("new_slave({})-版本升级至 {}").format(master_ip, target_major_version),
            cluster_metas=cluster_metas,
            ip=master_ip,
            ports=master_ports_union,
            role=InstanceRole.REDIS_MASTER.value,
            port_field="master_ports",
            target_major_version=target_major_version,
            upgrade_target=pair_plan.upgrade_target,
            include_sync_masters=True,
            include_flush_after_upgrade=True,
        ),
    )

    # 7.8) 数据更新收尾: 1x role_meta -> 并行 [1x major_version, <=1x batch_dbconfig, 1x batch_version_refresh]
    newest_version = get_newest_version(anchor_meta.major_version, [target_major_version])
    add_tail_sub_pipeline(
        root_id,
        data,
        sub_pipeline,
        stages=[
            (False, [build_redis_instance_role_meta_act(cluster_ids)]),
            (
                True,
                [
                    build_cluster_major_version_act(anchor_meta, cluster_ids, newest_version),
                    build_dbconfig_version_act(cluster_metas, newest_version),
                    build_refresh_version_act(cluster_metas, MetaUpdateOption.UPDATE_STORAGE),
                ],
            ),
        ],
        sub_name=_("数据更新收尾"),
    )
