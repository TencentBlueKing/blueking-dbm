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
from copy import deepcopy
from dataclasses import asdict
from typing import Dict

from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.flow.consts import DEFAULT_MONITOR_TIME, DEFAULT_REDIS_SYSTEM_CMDS
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import (
    probe_start_with_metadata_sub_flow,
    probe_stop_sub_flow,
)
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_probe_metadata import collect_ip_metadata_map
from backend.ticket.constants import TicketType

logger = logging.getLogger("flow")


def RedisBatchShutdownAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, shutdown_param: Dict) -> SubBuilder:
    """
    SubBuilder: Redis卸载原籽任务 「暂时是整机卸载」800
    TODO 需要支持部分实例下架（扩缩容场景）

    Args:
        shutdown_param (Dict): {
            "ignore_ips":["xxx.1.2.3"],
            "ip":"1.1.1.x",
            "ports":[],
            "force_shutdown":False,
            "skip_connections_check":False,
            "skip_dbmon_uninstall":False,  # 演练场景：dbmon从未安装，跳过重装/卸载监控步骤
        }
    """
    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    exec_ip = shutdown_param["ip"]
    act_kwargs = deepcopy(sub_kwargs)

    # 重置下 cluster 参数
    act_kwargs.cluster = {
        "bk_biz_id": sub_kwargs.cluster["bk_biz_id"],
        "bk_cloud_id": sub_kwargs.cluster["bk_cloud_id"],
        "cluster_id": sub_kwargs.cluster.get("cluster_id", "-886"),
        "immute_domain": sub_kwargs.cluster.get("immute_domain", "x.no.imput.none"),
        "cluster_type": sub_kwargs.cluster.get("cluster_type", "x.no.cluster.type"),
        "operate": sub_kwargs.cluster.get("operate", ""),
    }

    trans_files = GetFileList(db_type=DBType.Redis)
    act_kwargs.file_list = trans_files.redis_dbmon()
    act_kwargs.exec_ip = exec_ip
    sub_pipeline.add_act(
        act_name=_("{}-下发介质包").format(exec_ip),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(act_kwargs),
    )

    #  监听请求。集群是先关闭再下架，所以理论上这里是没请求才对
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["ip"] = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["ports"] = shutdown_param["ports"]
    act_kwargs.cluster["monitor_time_ms"] = DEFAULT_MONITOR_TIME
    act_kwargs.cluster["ignore_req"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.cluster["ignore_keys"] = DEFAULT_REDIS_SYSTEM_CMDS
    if "ignore_ips" in shutdown_param:
        act_kwargs.cluster["ignore_keys"].extend(shutdown_param["ignore_ips"])
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_capturer_4_scene.__name__

    # 演练场景，跳过请求检查
    if not shutdown_param.get("skip_connections_check", False):
        sub_pipeline.add_act(
            act_name=_("请求检查-{}-{}").format(exec_ip, shutdown_param["ports"]),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    # 清理元数据 @这里如果是master, 需要等slave 清理后才能执行
    act_kwargs.cluster["meta_func_name"] = RedisDBMeta.instances_uninstall.__name__
    act_kwargs.cluster["ports"] = shutdown_param["ports"]
    act_kwargs.cluster["ip"] = exec_ip
    act_kwargs.cluster["bk_cloud_id"] = act_kwargs.bk_cloud_id
    act_kwargs.cluster["created_by"] = ticket_data["created_by"]
    cluster_bk_biz_id = act_kwargs.cluster["bk_biz_id"]
    act_kwargs.cluster["bk_biz_id"] = ticket_data["bk_biz_id"]  # 机器所属业务以单据为准，避免回档演练场景找不到机器
    sub_pipeline.add_act(
        act_name=_("清理元数据-{}-{}").format(exec_ip, shutdown_param["ports"]),
        act_component_code=RedisDBMetaComponent.code,
        kwargs=asdict(act_kwargs),
    )
    act_kwargs.cluster["bk_biz_id"] = cluster_bk_biz_id  # 仅针对机器元数据操作修改 bk_biz_id

    # 停监控
    # 演练场景下 dbmon 从未安装，无需重装/卸载监控
    if not shutdown_param.get("skip_dbmon_uninstall", False):
        act_kwargs.cluster["ip"] = exec_ip
        act_kwargs.cluster["bk_biz_id"] = str(act_kwargs.cluster["bk_biz_id"])
        act_kwargs.cluster["bk_cloud_id"] = act_kwargs.bk_cloud_id
        act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install_list_new.__name__
        sub_pipeline.add_act(
            act_name=_("重装监控-{}").format(exec_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    # 从集群踢掉
    if act_kwargs.cluster["cluster_type"] == ClusterType.TendisPredixyTendisplusCluster:
        # 定点构造的节点没有加入集群，所以这里不能执行这个逻辑 ,slots 迁移缩容已经在actuator逻辑中forget了
        if (
            act_kwargs.cluster.get("operate", "") != TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value
            and act_kwargs.cluster.get("operate", "") != TicketType.REDIS_SLOTS_MIGRATE.value
        ):
            act_kwargs.cluster["forget_instances"] = [
                {"ip": exec_ip, "port": port} for port in shutdown_param["ports"]
            ]
            act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_forget_4_scene.__name__
            sub_pipeline.add_act(
                act_name=_("踢掉旧节点-{}-{}").format(exec_ip, shutdown_param["ports"]),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(act_kwargs),
            )

    # 干掉非活跃链接
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["instances"] = [{"ip": exec_ip, "port": p} for p in shutdown_param["ports"]]
    act_kwargs.cluster["idle_time"] = 600
    act_kwargs.cluster["ignore_kill"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_killconn_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("干掉非活跃链接-{}-{}").format(exec_ip, shutdown_param["ports"]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 下架实例
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["force_shutdown"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.cluster["shutdown_ports"] = shutdown_param["ports"]
    act_kwargs.cluster["is_cluster_shutdown"] = shutdown_param.get("is_cluster_shutdown", False)
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_shutdown_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("下架实例-{}-{}").format(exec_ip, shutdown_param["ports"]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 探针处理：
    # 1. 整机下架（替换/迁移后的旧机）：停止探针进程，探针目录由机器回收流程（probe_clean_sub_flow）清理
    # 2. 部分实例下架（缩容/slots 迁移/数据构造删除）：以「本机剩余实例」刷新探针配置，
    #    否则直接停探针会让同机其它仍然存活的实例掉出监控
    # 当 env.ENABLE_DBHA_V2 = False 或处于回档演练场景时跳过
    if env.ENABLE_DBHA_V2 and not ticket_data.get("is_rollback_drill", False):
        # 编排期元数据尚未删除，需显式排除本次下架的端口
        remaining_metadata = collect_ip_metadata_map([exec_ip], exclude={exec_ip: shutdown_param["ports"]})
        if remaining_metadata:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_start_with_metadata_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    ip_metadata_map=remaining_metadata,
                    # 探针可能未接入，刷新失败不阻断下架单据
                    error_ignorable=True,
                )
            )
        else:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_stop_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    ips=[exec_ip],
                )
            )

    sub_name = _("Redis-{}-下架").format(exec_ip)
    if act_kwargs.cluster["cluster_type"] == ClusterType.TendisRedisInstance.value:
        sub_name = _("Redis-{}-{}-下架").format(exec_ip, shutdown_param["ports"])
    return sub_pipeline.build_sub_process(sub_name=sub_name)


def RedisFaultShutdownAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, shutdown_param: Dict) -> SubBuilder:
    """
    SubBuilder: Redis卸载原籽任务 - 故障自愈场景专用
    Args:
        shutdown_param (Dict): {
            "ignore_ips":["xxx.1.2.3"],
            "ip":"1.1.1.x",
            "ports":[],
            "force_shutdown":False,
            "need_manual_confirm":True,
        }
    """
    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    exec_ip = shutdown_param["ip"]
    act_kwargs = deepcopy(sub_kwargs)

    # 重置下 cluster 参数
    act_kwargs.cluster = {
        "bk_biz_id": sub_kwargs.cluster["bk_biz_id"],
        "bk_cloud_id": sub_kwargs.cluster["bk_cloud_id"],
        "cluster_id": sub_kwargs.cluster.get("cluster_id", "-886"),
        "immute_domain": sub_kwargs.cluster.get("immute_domain", "x.no.imput.none"),
        "cluster_type": sub_kwargs.cluster.get("cluster_type", "x.no.cluster.type"),
        "operate": sub_kwargs.cluster.get("operate", ""),
    }

    # 清理元数据 , 先清理元数据，避免又有机器故障影响自愈任务
    act_kwargs.cluster["meta_func_name"] = RedisDBMeta.instances_uninstall.__name__
    act_kwargs.cluster["ports"] = shutdown_param["ports"]
    act_kwargs.cluster["ip"] = exec_ip
    act_kwargs.cluster["bk_cloud_id"] = act_kwargs.bk_cloud_id
    act_kwargs.cluster["created_by"] = ticket_data["created_by"]
    sub_pipeline.add_act(
        act_name=_("清理元数据-{}").format(exec_ip),
        act_component_code=RedisDBMetaComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 在这里等着
    if shutdown_param.get("need_manual_confirm"):
        sub_pipeline.add_act(act_name=_("Redis-人工确认"), act_component_code=PauseComponent.code, kwargs={})

    trans_files = GetFileList(db_type=DBType.Redis)
    act_kwargs.file_list = trans_files.redis_dbmon()
    act_kwargs.exec_ip = exec_ip
    sub_pipeline.add_act(
        act_name=_("{}-下发介质包").format(exec_ip),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(act_kwargs),
    )

    #  监听请求。集群是先关闭再下架，所以理论上这里是没请求才对
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["ip"] = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["ports"] = shutdown_param["ports"]
    act_kwargs.cluster["monitor_time_ms"] = DEFAULT_MONITOR_TIME
    act_kwargs.cluster["ignore_req"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.cluster["ignore_keys"] = DEFAULT_REDIS_SYSTEM_CMDS
    if "ignore_ips" in shutdown_param:
        act_kwargs.cluster["ignore_keys"].extend(shutdown_param["ignore_ips"])
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_capturer_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("请求检查-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 停监控
    act_kwargs.cluster["servers"] = [
        {
            "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
            "bk_cloud_id": act_kwargs.bk_cloud_id,
            # "domain": act_kwargs.cluster["immute_domain"],
        }
    ]
    act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
    sub_pipeline.add_act(
        act_name=_("卸载监控-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 从集群踢掉
    if act_kwargs.cluster["cluster_type"] == ClusterType.TendisPredixyTendisplusCluster:
        # 定点构造的节点没有加入集群，所以这里不能执行这个逻辑 ,slots 迁移缩容已经在actuator逻辑中forget了
        if (
            act_kwargs.cluster.get("operate", "") != TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value
            and act_kwargs.cluster.get("operate", "") != TicketType.REDIS_SLOTS_MIGRATE.value
        ):
            act_kwargs.cluster["forget_instances"] = [
                {"ip": exec_ip, "port": port} for port in shutdown_param["ports"]
            ]
            act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_forget_4_scene.__name__
            sub_pipeline.add_act(
                act_name=_("踢掉旧节点-{}").format(exec_ip),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(act_kwargs),
            )

    # 干掉非活跃链接
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["instances"] = [{"ip": exec_ip, "port": p} for p in shutdown_param["ports"]]
    act_kwargs.cluster["idle_time"] = 600
    act_kwargs.cluster["ignore_kill"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_killconn_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("干掉非活跃链接-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 下架实例
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["exec_ip"] = exec_ip
    act_kwargs.cluster["force_shutdown"] = shutdown_param.get("force_shutdown", False)
    act_kwargs.cluster["shutdown_ports"] = shutdown_param["ports"]
    act_kwargs.cluster["is_cluster_shutdown"] = shutdown_param.get("is_cluster_shutdown", False)
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_shutdown_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("下架实例-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 探针处理：
    # 1. 整机下架（故障机替换、自愈替换）：停止探针进程，目录由机器回收流程（probe_clean_sub_flow）清理
    # 2. 部分实例下架（REDIS_CLUSTER_INSTANCE_SHUTDOWN 下掉某个 slave 等）：本机还有其它实例存活，
    #    直接停探针会误伤，改为按剩余实例刷新探针配置
    # 当 env.ENABLE_DBHA_V2 = False 时禁用
    if env.ENABLE_DBHA_V2:
        remaining_metadata = collect_ip_metadata_map([exec_ip], exclude={exec_ip: shutdown_param["ports"]})
        if remaining_metadata:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_start_with_metadata_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    ip_metadata_map=remaining_metadata,
                    # 探针可能未接入，刷新失败不阻断下架单据
                    error_ignorable=True,
                )
            )
        else:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_stop_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    ips=[exec_ip],
                )
            )

    sub_name = _("Redis-{}-下架").format(exec_ip)
    if act_kwargs.cluster["cluster_type"] == ClusterType.TendisRedisInstance.value:
        sub_name = _("Redis-{}-{}-下架").format(exec_ip, shutdown_param["ports"])
    return sub_pipeline.build_sub_process(sub_name=sub_name)
