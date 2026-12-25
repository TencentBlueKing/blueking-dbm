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
import logging.config
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from typing import List

from django.utils.translation import gettext as _

from backend.db_meta.enums.cluster_type import ClusterType
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs
from backend.flow.utils.redis.redis_util import version_ge

logger = logging.getLogger("flow")


def need_local_redo_slave(cluster_type: str, db_version: str) -> bool:
    """是否需要在迁移/扩缩容完成后重做 slave

    仅 RedisCache 主从版、TendisCache 集群，且版本 >= 4 时需要，否则可能会丢数据。
    actuator 侧 LocalReDoDR 也只接受这两种集群类型。
    """
    return cluster_type in [
        ClusterType.TendisRedisInstance.value,
        ClusterType.TendisTwemproxyRedisInstance.value,
    ] and version_ge(db_version, "4")


def RedisLocalRedoSlaveAtomJob(root_id, ticket_data, act_kwargs: ActKwargs, sync_relations: list) -> List:
    """### SubBuilder: 重做slave
    每个新 slave 机器生成一个子流程：停dbmon -> 本地重建slave -> 启dbmon
    @param sync_relations: 同步关系列表，使用其中的 sync_dst1(新master ip)、sync_dst2(新slave ip)、
        ins_link[].sync_dst1/sync_dst2(新master/slave 端口)，结构同 RedisMakeSyncAtomJob 的 params
    @return: 子流程列表，由调用方通过 add_parallel_sub_pipeline 加入流程
    """
    redis_redo_dr_sub_pipelines, resync_args, install_args = [], deepcopy(act_kwargs), deepcopy(act_kwargs)
    slave_instances_params = defaultdict(list)
    slave_master_pair = defaultdict()
    resync_args.cluster = {
        "bk_biz_id": int(act_kwargs.cluster["bk_biz_id"]),
        "cluster_id": int(act_kwargs.cluster["cluster_id"]),
        "cluster_type": act_kwargs.cluster["cluster_type"],
        "immute_domain": act_kwargs.cluster["immute_domain"],
        "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
        "instances": [],
    }

    for sync_link in sync_relations:
        new_master_ip, new_slave_ip = sync_link["sync_dst1"], sync_link["sync_dst2"]
        slave_master_pair[new_slave_ip] = new_master_ip
        for instances in sync_link["ins_link"]:
            master_port, slave_port = instances["sync_dst1"], instances["sync_dst2"]
            slave_instances_params[new_slave_ip].append(
                {
                    "master_ip": new_master_ip,
                    "master_port": int(master_port),
                    "slave_ip": new_slave_ip,
                    "slave_port": int(slave_port),
                }
            )

    for new_slave_ip, instances in slave_instances_params.items():
        sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)

        # 停dbmon
        install_args.cluster["servers"] = [
            {
                "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
                "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
                "server_ports": [],
                "server_shards": {},
                "cluster_domain": act_kwargs.cluster["immute_domain"],
            }
        ]
        install_args.exec_ip = new_slave_ip
        install_args.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
        sub_pipeline.add_act(
            act_name=_("卸载 slave dbmon-{}").format(new_slave_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(install_args),
        )
        install_args.exec_ip = slave_master_pair[new_slave_ip]
        install_args.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
        sub_pipeline.add_act(
            act_name=_("卸载 master dbmon-{}").format(slave_master_pair[new_slave_ip]),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(install_args),
        )

        # 重做slave
        one_resync_args = deepcopy(resync_args)
        one_resync_args.cluster["instances"] = instances
        one_resync_args.exec_ip = new_slave_ip
        one_resync_args.get_redis_payload_func = RedisActPayload.redis_local_redo_dr.__name__
        sub_pipeline.add_act(
            act_name=_("{}-本地重建Slave").format(new_slave_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(one_resync_args),
        )

        # 启动dbmon
        del install_args.cluster["servers"]
        install_args.exec_ip = slave_master_pair[new_slave_ip]
        install_args.cluster["ip"] = slave_master_pair[new_slave_ip]
        install_args.get_redis_payload_func = RedisActPayload.bkdbmon_install_list_new.__name__
        sub_pipeline.add_act(
            act_name=_("部署 master dbmon-{}").format(slave_master_pair[new_slave_ip]),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(install_args),
        )

        install_args.exec_ip = new_slave_ip
        install_args.cluster["ip"] = new_slave_ip
        install_args.get_redis_payload_func = RedisActPayload.bkdbmon_install_list_new.__name__
        sub_pipeline.add_act(
            act_name=_("部署 slave dbmon-{}").format(new_slave_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(install_args),
        )

        redis_redo_dr_sub_pipelines.append(
            sub_pipeline.build_sub_process(sub_name=_("Redis-{}-重做slave原子任务").format(new_slave_ip))
        )

    return redis_redo_dr_sub_pipelines
