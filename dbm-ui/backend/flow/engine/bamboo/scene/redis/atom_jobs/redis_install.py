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
from backend.db_meta.enums import InstanceRole
from backend.db_meta.models import AppCache
from backend.db_services.redis.autofix.probe_ctl import is_probe_deploy_biz_enabled
from backend.flow.consts import DEPENDENCIES_PLUGINS
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import deploy_probe_with_metadata_sub_flow
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.common.download_backup_client import DownloadBackupClientComponent
from backend.flow.plugins.components.collections.common.install_nodeman_plugin import (
    InstallNodemanPluginServiceComponent,
)
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.common_act_dataclass import DownloadBackupClientKwargs, InstallNodemanPluginKwargs
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_probe_metadata import build_storage_metadata, collect_ip_metadata_map
from backend.ticket.constants import TicketType

cluster_apply_ticket = [
    TicketType.REDIS_SINGLE_APPLY.value,
    TicketType.REDIS_CLUSTER_APPLY.value,
    TicketType.REDIS_CLUSTER_SHARD_NUM_UPDATE.value,
    TicketType.REDIS_CLUSTER_TYPE_UPDATE.value,
]

logger = logging.getLogger("flow")


def _ensure_install_ports(param: Dict):
    """补齐实例安装端口列表。"""
    if param["instance_numb"] != 0 and len(param["ports"]) == 0:
        for i in range(0, param["instance_numb"]):
            param["ports"].append(param["start_port"] + i)


def _probe_install_metadata(exec_ip: str, act_kwargs: ActKwargs, param: Dict) -> list:
    """
    按安装参数逐组构造探针元数据。

    主从版单机多实例不同密码场景下，install_redis_params 会按所属集群分组
    （见 redis_cluster_master_rep/_group_install_params_by_cluster），
    每组是一个独立 cluster、密码各不相同，必须逐组用各自的 cluster_id/immute_domain
    解析密码，不能合并成一份，否则同机其它集群的实例会写入错误密码。
    """
    items = []
    install_redis_params = param.get("install_redis_params") or [param]
    for install_param in install_redis_params:
        items.extend(
            build_storage_metadata(
                cloud_id=int(act_kwargs.cluster["bk_cloud_id"]),
                biz_id=int(act_kwargs.cluster["bk_biz_id"]),
                cluster_type=install_param.get("cluster_type") or act_kwargs.cluster["cluster_type"],
                ip=install_param.get("ip") or exec_ip,
                ports=install_param.get("ports") or [],
                instance_role=install_param.get("meta_role") or param.get("meta_role", ""),
                passwd=_probe_install_passwd(install_param, act_kwargs),
            )
        )
    return items


def _probe_install_passwd(param: Dict, act_kwargs: ActKwargs) -> str:
    """
    探针元数据使用的实例密码。
    申请单据从 param 取；部分场景（slots 迁移等）cluster 里已带 redis_password；
    其余场景（扩容/迁移/替换/自愈等）回查集群密码服务。
    """
    passwd = (
        param.get("requirepass")
        or act_kwargs.cluster.get("requirepass")
        or act_kwargs.cluster.get("redis_password")
        or ""
    )
    if passwd:
        return passwd

    domain = act_kwargs.cluster.get("immute_domain") or act_kwargs.cluster.get("domain_name") or ""
    if not domain:
        return ""
    try:
        return PayloadHandler.redis_get_password_by_domain(domain).get("redis_password", "")
    except Exception as e:  # noqa
        logger.warning("get redis password for probe metadata failed, domain: %s, err: %s", domain, e)
        return ""


def _add_install_redis_act(
    sub_pipeline: SubBuilder,
    exec_ip: str,
    ticket_data,
    act_kwargs: ActKwargs,
    param: Dict,
    load_modules: list,
):
    """添加 Redis 实例安装节点。"""
    install_kwargs = deepcopy(act_kwargs)
    install_exec_ip = param.get("ip", exec_ip)
    _ensure_install_ports(param)

    install_kwargs.cluster["exec_ip"] = install_exec_ip
    install_kwargs.cluster["start_port"] = param["start_port"]
    install_kwargs.cluster["inst_num"] = param["instance_numb"]
    install_kwargs.cluster["ports"] = param.get("ports", [])
    if param.get("cluster_id"):
        install_kwargs.cluster["cluster_id"] = param["cluster_id"]
    if param.get("immute_domain"):
        install_kwargs.cluster["immute_domain"] = param["immute_domain"]
    install_kwargs.cluster["domain_name"] = install_kwargs.cluster["immute_domain"]
    if ticket_data["ticket_type"] in cluster_apply_ticket:
        # 集群申请单据时，下面参数需要从param中获取，不能从已有配置中获取
        install_kwargs.cluster["requirepass"] = param["requirepass"]
        install_kwargs.cluster["databases"] = param["databases"]
        install_kwargs.cluster["maxmemory"] = param["maxmemory"]
        install_kwargs.cluster["load_modules"] = load_modules
        install_kwargs.get_redis_payload_func = RedisActPayload.get_install_redis_apply_payload.__name__
    else:
        install_kwargs.get_redis_payload_func = RedisActPayload.get_redis_install_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("{}-{}-安装实例").format(install_exec_ip, str(param.get("ports", []))[:17]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(install_kwargs),
    )


def RedisBatchInstallAtomJob(
    root_id,
    ticket_data,
    sub_kwargs: ActKwargs,
    param: Dict,
    to_install_dbmon: bool = True,
    to_trans_files: bool = True,
    to_install_puglins: bool = True,
    to_install_redis: bool = True,
    load_modules: list = [],
) -> SubBuilder:
    """
    ### SubBuilder: Redis安装原籽任务
    #### 备注： 主从创建的时候， 不创建主从关系(包含元数据 以及真实的同步状态)

    Args:
        param (Dict): {
            "ip":"1.1.1.x",
            "ports":[],
            "meta_role":"redis_slave",
            "start_port":30000,
            "instance_numb":12,

            // 资源池新增 2023-06
            "spec_id": 0,
            "spec_config": "xx",
        }
    """
    act_kwargs = deepcopy(sub_kwargs)
    act_kwargs.cluster.pop("ins_pair_map", None)
    act_kwargs.cluster.pop("slave_ins_map", None)
    act_kwargs.cluster.pop("proxy_ips", None)
    act_kwargs.cluster.pop("slave_ports", None)
    act_kwargs.cluster.pop("master_ports", None)
    app = AppCache.get_app_attr(act_kwargs.cluster["bk_biz_id"], "db_app_abbr")
    app_name = AppCache.get_app_attr(act_kwargs.cluster["bk_biz_id"], "bk_biz_name")
    atom_name = ""

    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    exec_ip = param["ip"]
    _ensure_install_ports(param)

    if to_trans_files:
        # 下发介质包
        atom_name += _("下发介质")
        trans_files = GetFileList(db_type=DBType.Redis)
        act_kwargs.file_list = trans_files.redis_cluster_apply_backend(act_kwargs.cluster["db_version"])
        act_kwargs.exec_ip = exec_ip
        sub_pipeline.add_act(
            act_name=_("Redis-{}-下发介质包").format(exec_ip),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(act_kwargs),
        )

        # ./dbactuator_redis --atom-job-list="sys_init"
        act_kwargs.get_redis_payload_func = RedisActPayload.get_sys_init_payload.__name__
        sub_pipeline.add_act(
            act_name=_("Redis-{}-初始化机器").format(exec_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    if to_install_puglins:
        # 安装插件
        atom_name += _("|安装插件")
        acts_list = []
        acts_list.append(
            {
                "act_name": _("Redis-{}-安装backup-client工具").format(exec_ip),
                "act_component_code": DownloadBackupClientComponent.code,
                "kwargs": asdict(
                    DownloadBackupClientKwargs(
                        bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                        bk_biz_id=int(ticket_data["bk_biz_id"]),
                        ip_list=[exec_ip],
                    ),
                ),
            }
        )
        for plugin_name in DEPENDENCIES_PLUGINS:
            acts_list.append(
                {
                    "act_name": _("安装[{}]插件".format(plugin_name)),
                    "act_component_code": InstallNodemanPluginServiceComponent.code,
                    "kwargs": asdict(
                        InstallNodemanPluginKwargs(
                            bk_cloud_id=int(act_kwargs.cluster["bk_cloud_id"]), ips=[exec_ip], plugin_name=plugin_name
                        )
                    ),
                    "timeout": 300,
                }
            )
        sub_pipeline.add_parallel_acts(acts_list=acts_list)

    if to_install_redis:
        # 安装Redis实例
        atom_name += _("安装实例")
        install_redis_params = param.get("install_redis_params") or [param]
        for install_param in install_redis_params:
            _add_install_redis_act(sub_pipeline, exec_ip, ticket_data, act_kwargs, install_param, load_modules)

        # 写入元数据
        act_kwargs.cluster["spec_id"] = param.get("spec_id", 0)
        act_kwargs.cluster["spec_config"] = param.get("spec_config", {})
        act_kwargs.cluster["meta_func_name"] = RedisDBMeta.redis_install.__name__
        if InstanceRole.REDIS_SLAVE.value == param["meta_role"]:
            act_kwargs.cluster["new_master_ips"] = []
            act_kwargs.cluster["new_slave_ips"] = [exec_ip]
        elif InstanceRole.REDIS_MASTER.value == param["meta_role"]:
            act_kwargs.cluster["new_master_ips"] = [exec_ip]
            act_kwargs.cluster["new_slave_ips"] = []
        else:
            raise Exception("unkown instance role {}:{}", param["meta_role"], exec_ip)
        act_kwargs.cluster["start_port"] = param["start_port"]
        act_kwargs.cluster["inst_num"] = param["instance_numb"]
        act_kwargs.cluster["ports"] = param.get("ports", [])
        sub_pipeline.add_act(
            act_name=_("{}-{}-写入元数据").format(exec_ip, str(param.get("ports", []))[:17]),
            act_component_code=RedisDBMetaComponent.code,
            kwargs=asdict(act_kwargs),
        )

    # 部署bkdbmon
    if to_install_dbmon:
        act_kwargs.cluster["servers"] = [
            {
                "app": app,
                "app_name": app_name,
                "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
                "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
                "server_ip": exec_ip,
                "server_ports": param["ports"],
                "meta_role": param["meta_role"],
                "cluster_name": act_kwargs.cluster["cluster_name"],
                "cluster_type": act_kwargs.cluster["cluster_type"],
                "cluster_domain": act_kwargs.cluster["immute_domain"],
                "server_shards": param.get("server_shards", {}),
                "cache_backup_mode": param.get("cache_backup_mode", ""),
            }
        ]
        act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__

        sub_pipeline.add_act(
            act_name=_("Redis-{}-安装监控").format(exec_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    # 部署 dbha-v2 探针（下发介质包 + 解压 + 按指定元数据生成配置并启动），此时实例元数据已写入
    # 当 env.ENABLE_DBHA_V2 = False、处于回档演练场景，或业务不在 probe_deploy_bizs 白名单内时跳过
    if (
        env.ENABLE_DBHA_V2
        and not ticket_data.get("is_rollback_drill", False)
        and is_probe_deploy_biz_enabled(ticket_data.get("bk_biz_id"))
    ):
        new_metadata = _probe_install_metadata(exec_ip, act_kwargs, param)
        # 同机存量实例 + 本次新增实例一起下发，避免覆盖掉其它集群/实例的探针配置
        ip_metadata_map = collect_ip_metadata_map([exec_ip], new_metadata)
        if ip_metadata_map:
            sub_pipeline.add_sub_pipeline(
                sub_flow=deploy_probe_with_metadata_sub_flow(
                    root_id=root_id,
                    data=ticket_data,
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    ip_metadata_map=ip_metadata_map,
                )
            )
        else:
            logger.warning("skip probe deploy, probe metadata is incomplete, ip: %s", exec_ip)

    return sub_pipeline.build_sub_process(sub_name=_("Redis-{}-{}").format(exec_ip, atom_name))
