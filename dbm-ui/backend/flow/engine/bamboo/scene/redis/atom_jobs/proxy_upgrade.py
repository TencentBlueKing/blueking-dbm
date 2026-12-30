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
from dataclasses import asdict, replace
from typing import Dict

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import InstanceStatus
from backend.db_meta.models import Cluster
from backend.db_package.models import Package
from backend.db_services.redis.redis_dts.util import get_cluster_info_by_id
from backend.db_services.redis.util import is_predixy_proxy_type
from backend.db_services.version.constants import PredixyVersion, TwemproxyVersion
from backend.flow.consts import MediumEnum
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.disable_alarm_shield import DisableAlarmShieldComponent
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.get_redis_payload import GetRedisActPayloadComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget
from backend.flow.utils.redis.redis_util import get_redis_package_v2_release

logger = logging.getLogger("flow")


def ClusterProxysUpgradeAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, param: Dict) -> SubBuilder:
    """
    ### SubBuilder: 升级所有Proxy或部分指定IP到目标版本
    Args:
        param (Dict): {
            "cluster_domain": "cache.test.testapp.db",
            "target_ips" (optional): {"1.1.1.1", "2.2.2.2"}
            "upgrade_target" (optional): {"db_version_id": 12, "version_name": "twemproxy-0.4.1-v37"}
            "alarm_shield" (optional): {"act_name": str, "kwargs": dict}
            "disable_alarm_shield" (optional): {"act_name": str, "kwargs": dict}
            "cluster_info" (optional): {
                "cluster_id": int,
                "bk_biz_id": int,
                "bk_cloud_id": int,
                "cluster_type": str,
                "cluster_port": int,
                "proxy_ips" (optional): List[str],
            }
            "file_list" (optional): List[str]
        }
    """
    preloaded_info = param.get("cluster_info")
    cluster_ips_set = set()
    if preloaded_info is not None:
        cluster_id = preloaded_info.get("cluster_id")
        cluster_type = preloaded_info["cluster_type"]
        cluster_port = preloaded_info["cluster_port"]
        bk_cloud_id = preloaded_info.get("bk_cloud_id", sub_kwargs.bk_cloud_id)
        cluster_password = preloaded_info.get("cluster_password")
        if param.get("target_ips"):
            cluster_ips_set = set(param["target_ips"])
        else:
            cluster_ips_set = set(preloaded_info.get("proxy_ips") or [])
    else:
        cluster = Cluster.objects.get(immute_domain=param["cluster_domain"])
        cluster_info = get_cluster_info_by_id(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id)
        cluster_id = None
        cluster_type = cluster.cluster_type
        cluster_port = cluster_info["cluster_port"]
        bk_cloud_id = cluster.bk_cloud_id
        cluster_password = cluster_info["cluster_password"]

        if param.get("target_ips"):
            cluster_ips_set = set(param["target_ips"])
        else:
            # If `target_ips` are not specified, we upgrade all IPs under the domain.
            for proxy in cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING):
                cluster_ips_set.add(proxy.machine.ip)

    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)

    upgrade_target = RedisUpgradeTarget.from_dict(param.get("upgrade_target"))
    if upgrade_target is None:
        # If version not specified, the latest proxy will be selected.
        upgrade_target = RedisUpgradeTarget.from_package(_latest_release_proxy_package(cluster_type))

    if param.get("file_list") is not None:
        file_list = list(param["file_list"])
    else:
        trans_files = GetFileList(db_type=DBType.Redis)
        file_list = list(trans_files.redis_cluster_apply_proxy(cluster_type, upgrade_target))

    base_kwargs = replace(
        sub_kwargs,
        bk_cloud_id=bk_cloud_id,
        cluster={},
        file_list=file_list,
    )

    sub_pipeline.add_act(
        act_name=_("初始化配置"), act_component_code=GetRedisActPayloadComponent.code, kwargs=asdict(base_kwargs)
    )
    alarm_shield = param.get("alarm_shield")
    if alarm_shield:
        sub_pipeline.add_act(
            act_name=alarm_shield["act_name"],
            act_component_code=AddAlarmShieldComponent.code,
            kwargs=alarm_shield["kwargs"],
        )

    ordered_ips = sorted(cluster_ips_set)
    trans_kwargs = replace(base_kwargs, exec_ip=ordered_ips)
    sub_pipeline.add_act(act_name=_("下发介质包"), act_component_code=TransFileComponent.code, kwargs=asdict(trans_kwargs))

    acts_list = []
    upgrade_target_dict = upgrade_target.to_dict()
    for ip in ordered_ips:
        exec_cluster = {
            "ip": ip,
            "port": cluster_port,
            "cluster_type": cluster_type,
            "upgrade_target": dict(upgrade_target_dict),
        }
        if cluster_id is not None:
            # 传入 cluster_id 时不序列化明文密码, 由 RedisActPayload 在执行期懒加载
            exec_cluster["cluster_id"] = cluster_id
        else:
            exec_cluster["password"] = cluster_password
        exec_kwargs = replace(
            base_kwargs,
            exec_ip=ip,
            cluster=exec_cluster,
            get_redis_payload_func=RedisActPayload.redis_proxy_upgrade_online_payload.__name__,
        )
        acts_list.append(
            {
                "act_name": _("{}-proxy执行actuator").format(ip),
                "act_component_code": ExecuteDBActuatorScriptComponent.code,
                "kwargs": asdict(exec_kwargs),
            }
        )
    if acts_list:
        sub_pipeline.add_parallel_acts(acts_list=acts_list)
    disable_alarm_shield = param.get("disable_alarm_shield")
    if disable_alarm_shield:
        sub_pipeline.add_act(
            act_name=disable_alarm_shield["act_name"],
            act_component_code=DisableAlarmShieldComponent.code,
            kwargs=disable_alarm_shield["kwargs"],
        )
    return sub_pipeline.build_sub_process(sub_name=_("目标版本-{}").format(upgrade_target.version_name))


def _latest_release_proxy_package(cluster_type: str) -> Package:
    if is_predixy_proxy_type(cluster_type):
        return get_redis_package_v2_release(pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value)
    return get_redis_package_v2_release(pkg_type=MediumEnum.Twemproxy, series=TwemproxyVersion.TwemproxyLatest.value)
