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
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.enums.machine_type import MachineType
from backend.db_meta.models import AppCache
from backend.flow.consts import DBActuatorTypeEnum, RedisActuatorActionEnum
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

cluster_apply_ticket = [TicketType.REDIS_SINGLE_APPLY.value, TicketType.REDIS_CLUSTER_APPLY.value]

logger = logging.getLogger("flow")


# Proxy卸载原子任务
def ProxyUnInstallAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, param: Dict) -> SubBuilder:
    """
    ### SubBuilder: Proxy卸载原子任务
    act_kwargs.cluster = {
        "bk_biz_id": "",
        "immute_domain":"",
        "cluster_name":"",
        "bk_cloud_id":"",
        "cluster_type":"",
    }

    Args:
        param (Dict): {
            "ip":"1.1.1.x",
            "proxy_port": 30000,
    }
    """
    app = AppCache.get_app_attr(sub_kwargs.cluster["bk_biz_id"], "db_app_abbr")
    app_name = AppCache.get_app_attr(sub_kwargs.cluster["bk_biz_id"], "bk_biz_name")
    immute_domain = sub_kwargs.cluster["immute_domain"]

    # 重置下 cluster 参数
    act_kwargs = deepcopy(sub_kwargs)
    act_kwargs.cluster = {
        "bk_biz_id": sub_kwargs.cluster["bk_biz_id"],
        "bk_cloud_id": sub_kwargs.cluster["bk_cloud_id"],
        "cluster_id": sub_kwargs.cluster.get("cluster_id", "0000000000"),
        "immute_domain": sub_kwargs.cluster["immute_domain"],
        "cluster_type": sub_kwargs.cluster["cluster_type"],
        "cluster_name": sub_kwargs.cluster["cluster_name"],
        "operate": sub_kwargs.cluster.get("operate", ""),
    }

    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    exec_ip = param["ip"]
    if act_kwargs.cluster["cluster_type"] in [
        ClusterType.TendisPredixyTendisplusCluster.value,
        ClusterType.TendisPredixyRedisCluster.value,
    ]:
        act_kwargs.cluster["machine_type"] = MachineType.PREDIXY.value
    else:
        act_kwargs.cluster["machine_type"] = MachineType.TWEMPROXY.value

    # 下发介质包
    trans_files = GetFileList(db_type=DBType.Redis)
    act_kwargs.file_list = trans_files.redis_cluster_apply_proxy(act_kwargs.cluster["cluster_type"])
    act_kwargs.exec_ip = exec_ip
    sub_pipeline.add_act(
        act_name=_("Proxy-001-{}-下发介质包").format(exec_ip),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 部署bkdbmon
    act_kwargs.cluster["servers"] = [
        {
            "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
            "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
            "server_ip": exec_ip,
            "server_ports": [],
            "meta_role": act_kwargs.cluster["machine_type"],
            "cluster_domain": act_kwargs.cluster["immute_domain"],
            "app": app,
            "app_name": app_name,
            "cluster_name": act_kwargs.cluster["cluster_name"],
            "cluster_type": act_kwargs.cluster["cluster_type"],
        }
    ]
    act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
    sub_pipeline.add_act(
        act_name=_("Proxy-002-{}-卸载监控").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster = {
        "operate": DBActuatorTypeEnum.Proxy.value + "_" + RedisActuatorActionEnum.Shutdown.value,
        "port": param["proxy_port"],
        "ip": exec_ip,
    }
    act_kwargs.get_redis_payload_func = RedisActPayload.proxy_operate_payload.__name__
    sub_pipeline.add_act(
        act_name=_("Proxy-003-{}-卸载实例").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 删除元数据
    act_kwargs.cluster = {
        "proxy_ips": [exec_ip],
        "proxy_port": param["proxy_port"],
        "meta_func_name": RedisDBMeta.proxy_uninstall.__name__,
        "domain_name": immute_domain,
    }
    sub_pipeline.add_act(
        act_name=_("Proxy-004-{}-删除元数据").format(exec_ip),
        act_component_code=RedisDBMetaComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 探针处理：
    # 1. 整机下架（替换/迁移后的旧机）：停止探针进程，探针目录由机器回收流程清理
    # 2. 机器上还有其它实例（proxy 缩容等场景）：以「本机剩余实例」刷新探针配置
    # 当 env.ENABLE_DBHA_V2 = False 或处于回档演练场景时跳过
    # 注意：此时 act_kwargs.cluster 已被"删除元数据"步骤重置，不含 bk_cloud_id，从 sub_kwargs 取
    if env.ENABLE_DBHA_V2 and not ticket_data.get("is_rollback_drill", False):
        remaining_metadata = collect_ip_metadata_map([exec_ip], exclude={exec_ip: [param["proxy_port"]]})
        if remaining_metadata:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_start_with_metadata_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=sub_kwargs.cluster["bk_cloud_id"],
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
                    bk_cloud_id=sub_kwargs.cluster["bk_cloud_id"],
                    ips=[exec_ip],
                )
            )

    return sub_pipeline.build_sub_process(sub_name=_("Proxy-{}-卸载原子任务").format(exec_ip))


def ProxyFaultShutdownAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, param: Dict) -> SubBuilder:
    """
    ### SubBuilder: Proxy卸载原子任务 - 故障自愈专用
    act_kwargs.cluster = {
        "bk_biz_id": "",
        "immute_domain":"",
        "cluster_name":"",
        "bk_cloud_id":"",
        "cluster_type":"",
    }

    Args:
        param (Dict): {
            "ip":"1.1.1.x",
            "proxy_port": 30000,
            "need_manual_confirm": True,
    }
    """
    immute_domain = sub_kwargs.cluster["immute_domain"]

    # 重置下 cluster 参数
    act_kwargs = deepcopy(sub_kwargs)
    act_kwargs.cluster = {
        "bk_biz_id": sub_kwargs.cluster["bk_biz_id"],
        "bk_cloud_id": sub_kwargs.cluster["bk_cloud_id"],
        "cluster_id": sub_kwargs.cluster.get("cluster_id", "0000000000"),
        "immute_domain": sub_kwargs.cluster["immute_domain"],
        "cluster_type": sub_kwargs.cluster["cluster_type"],
        "cluster_name": sub_kwargs.cluster["cluster_name"],
        "operate": sub_kwargs.cluster.get("operate", ""),
    }

    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    exec_ip = param["ip"]
    act_kwargs.exec_ip = exec_ip
    if act_kwargs.cluster["cluster_type"] in [
        ClusterType.TendisPredixyTendisplusCluster.value,
        ClusterType.TendisPredixyRedisCluster.value,
    ]:
        act_kwargs.cluster["machine_type"] = MachineType.PREDIXY.value
    else:
        act_kwargs.cluster["machine_type"] = MachineType.TWEMPROXY.value

    # 在这里等着
    if param.get("need_manual_confirm"):
        sub_pipeline.add_act(act_name=_("Redis-人工确认"), act_component_code=PauseComponent.code, kwargs={})

    # 先删除元数据
    act_kwargs.cluster["proxy_ips"] = [exec_ip]
    act_kwargs.cluster["proxy_port"] = param["proxy_port"]
    act_kwargs.cluster["meta_func_name"] = RedisDBMeta.proxy_uninstall.__name__
    act_kwargs.cluster["domain_name"] = immute_domain
    sub_pipeline.add_act(
        act_name=_("Proxy-{}-删除元数据").format(exec_ip),
        act_component_code=RedisDBMetaComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 下发介质包
    trans_files = GetFileList(db_type=DBType.Redis)
    act_kwargs.file_list = trans_files.redis_cluster_apply_proxy(act_kwargs.cluster["cluster_type"])
    sub_pipeline.add_act(
        act_name=_("Proxy-{}-下发介质包").format(exec_ip),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 卸载bkdbmon
    act_kwargs.cluster["servers"] = [
        {
            "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
            "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
            "cluster_domain": act_kwargs.cluster["immute_domain"],
            "cluster_name": act_kwargs.cluster["cluster_name"],
            "cluster_type": act_kwargs.cluster["cluster_type"],
        }
    ]
    act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
    sub_pipeline.add_act(
        act_name=_("Proxy-{}-卸载监控").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    act_kwargs.cluster = {
        "operate": DBActuatorTypeEnum.Proxy.value + "_" + RedisActuatorActionEnum.Shutdown.value,
        "port": param["proxy_port"],
        "ip": exec_ip,
    }
    act_kwargs.get_redis_payload_func = RedisActPayload.proxy_operate_payload.__name__
    sub_pipeline.add_act(
        act_name=_("Proxy-{}-卸载实例").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 探针处理：
    # 1. 整机下架（故障机替换、自愈替换）：停止探针进程，目录由机器回收流程（probe_clean_sub_flow）清理
    # 2. 部分 proxy 下架（REDIS_CLUSTER_INSTANCE_SHUTDOWN 下掉某个 proxy）：本机还有其它实例存活，
    #    直接停探针会误伤，改为按剩余实例刷新探针配置
    # 当 env.ENABLE_DBHA_V2 = False 时禁用
    # 注意：此时 act_kwargs.cluster 已被"卸载实例"步骤重置，不含 bk_cloud_id，从 sub_kwargs 取
    if env.ENABLE_DBHA_V2:
        remaining_metadata = collect_ip_metadata_map([exec_ip], exclude={exec_ip: [param["proxy_port"]]})
        if remaining_metadata:
            sub_pipeline.add_sub_pipeline(
                sub_flow=probe_start_with_metadata_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=sub_kwargs.cluster["bk_cloud_id"],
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
                    bk_cloud_id=sub_kwargs.cluster["bk_cloud_id"],
                    ips=[exec_ip],
                )
            )

    return sub_pipeline.build_sub_process(sub_name=_("Proxy-{}-下架").format(exec_ip))
