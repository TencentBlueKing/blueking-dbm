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
from dataclasses import asdict
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterEntryRole, InstanceRole
from backend.db_meta.models import AppCache, Cluster
from backend.db_services.redis.autofix.probe_ctl import is_probe_deploy_biz_enabled
from backend.flow.consts import (
    DEFAULT_MONITOR_TIME,
    DEFAULT_REDIS_SYSTEM_CMDS,
    DBActuatorTypeEnum,
    DnsOpType,
    RedisActuatorActionEnum,
    RedisBackupEnum,
)
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import (
    probe_start_with_metadata_sub_flow,
    probe_stop_sub_flow,
)
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.redis.atom_jobs import AccessManagerAtomJob
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.get_redis_payload import GetRedisActPayloadComponent
from backend.flow.plugins.components.collections.redis.redis_cluster_shutdown_snapshot import (
    RedisClusterShutdownMetaSnapshotComponent,
)
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_probe_metadata import collect_ip_metadata_map

logger = logging.getLogger("flow")


class RedisClusterShutdownFlow(object):
    """
    redis下架流程
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表，是dict格式
        """
        self.root_id = root_id
        self.data = data

    @staticmethod
    def __get_cluster_info(bk_biz_id: int, cluster_id: int) -> dict:
        cluster = Cluster.objects.get(id=cluster_id, bk_biz_id=bk_biz_id)
        proxy_map = {proxy.machine.ip: proxy.port for proxy in cluster.proxyinstance_set.all()}
        redis_map = defaultdict(list)
        redis_master_map = defaultdict(list)
        for ins in cluster.storageinstance_set.all():
            redis_map[ins.machine.ip].append(ins.port)

        for ins in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value):
            redis_master_map[ins.machine.ip].append(ins.port)

        return {
            "domain_name": cluster.immute_domain,
            "cluster_name": cluster.name,
            "bk_cloud_id": cluster.bk_cloud_id,
            "cluster_type": cluster.cluster_type,
            "proxy_map": proxy_map,
            "redis_map": dict(redis_map),
            "redis_master_map": dict(redis_master_map),
            "db_version": cluster.major_version,
        }

    def redis_cluster_shutdown_flow(self):
        """
        主要逻辑：
            1、初始化信息（需要获取:proxy_ip_list/redis_ip_list/all_ip_list)
            2、下发介质包
            6、删除域名
            3、下架proxy层
            4、下架redis层
            5、删除元数据
            7、挪CC
        """
        redis_pipeline = Builder(root_id=self.root_id, data=self.data)

        # 第一个节点：保存集群下架前的元数据快照，用于审计与追溯
        redis_pipeline.add_act(
            act_name=_("保存下架集群元数据快照"),
            act_component_code=RedisClusterShutdownMetaSnapshotComponent.code,
            kwargs={"bk_biz_id": self.data["bk_biz_id"], "cluster_id": self.data["cluster_id"]},
        )

        trans_files = GetFileList(db_type=DBType.Redis)
        cluster_info = self.__get_cluster_info(self.data["bk_biz_id"], self.data["cluster_id"])
        proxy_ips = list(cluster_info["proxy_map"].keys())
        redis_ips = list(cluster_info["redis_map"].keys())
        redis_master_ips = list(cluster_info["redis_master_map"].keys())
        all_ips = proxy_ips + redis_ips
        act_kwargs = ActKwargs()
        act_kwargs.set_trans_data_dataclass = CommonContext.__name__
        act_kwargs.file_list = trans_files.redis_base()
        act_kwargs.is_update_trans_data = True
        import time

        # 正常的“删除集群”单据默认走永久备份；分片变更等场景触发的下架子流程可通过 backup_type 指定为常规备份
        backup_type = self.data.get("backup_type") or RedisBackupEnum.FOREVER_BACKUP.value
        backup_identify_prefix = "FOREVER" if backup_type == RedisBackupEnum.FOREVER_BACKUP.value else "NORMAL"

        act_kwargs.cluster = {
            **cluster_info,
            "backup_type": backup_type,
            "backup_identify": "{}{}-{}".format(
                backup_identify_prefix, self.data.get("uid"), time.strftime("%Y%m%d%H", time.localtime(time.time()))
            ),  # 集群删除的备份标识
            **cluster_info["redis_map"],
            **cluster_info["proxy_map"],
            "monitor_time_ms": DEFAULT_MONITOR_TIME,
            # 集群下架时，默认先关闭，所以这个实例应该没有请求了才对，所以这里应该是强制下架
            "ignore_req": True,
            "ignore_keys": DEFAULT_REDIS_SYSTEM_CMDS + redis_ips,
        }
        act_kwargs.bk_cloud_id = cluster_info["bk_cloud_id"]

        app = AppCache.get_app_attr(self.data["bk_biz_id"], "db_app_abbr")
        app_name = AppCache.get_app_attr(self.data["bk_biz_id"], "bk_biz_name")

        redis_pipeline.add_act(
            act_name=_("初始化配置"), act_component_code=GetRedisActPayloadComponent.code, kwargs=asdict(act_kwargs)
        )

        act_kwargs.exec_ip = all_ips
        redis_pipeline.add_act(
            act_name=_("下发介质包"), act_component_code=TransFileComponent.code, kwargs=asdict(act_kwargs)
        )
        #  监听请求。集群是先关闭再下架，所以理论上这里是没请求才对
        acts_list = []
        for ip in redis_master_ips:
            act_kwargs.exec_ip = ip
            act_kwargs.get_redis_payload_func = RedisActPayload.redis_capturer.__name__
            acts_list.append(
                {
                    "act_name": _("redis请求检查: {}").format(ip),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )
        redis_pipeline.add_parallel_acts(acts_list=acts_list)

        # 做一次永久备份
        acts_list = []
        for ip in redis_master_ips:
            act_kwargs.exec_ip = ip
            act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_backup_payload.__name__
            acts_list.append(
                {
                    "act_name": _("redis备份: {}").format(ip),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )

        redis_pipeline.add_parallel_acts(acts_list=acts_list)

        params = {
            "cluster_id": self.data["cluster_id"],
            "op_type": DnsOpType.CLUSTER_DELETE,
            "role": [
                ClusterEntryRole.NODE_ENTRY.value,
                ClusterEntryRole.PROXY_ENTRY.value,
                ClusterEntryRole.MASTER_ENTRY.value,
                ClusterEntryRole.SLAVE_ENTRY.value,
            ],
        }
        access_sub_builder = AccessManagerAtomJob(self.root_id, self.data, act_kwargs, params)
        redis_pipeline.add_sub_pipeline(sub_flow=access_sub_builder)

        # 卸载dbmon前置
        acts_list = []
        for ip in proxy_ips + redis_ips:
            act_kwargs.exec_ip = ip
            act_kwargs.cluster = {
                "servers": [
                    {
                        "bk_biz_id": str(self.data["bk_biz_id"]),
                        "bk_cloud_id": act_kwargs.bk_cloud_id,
                        # TODO 这里暂时不考虑机器复用的情况，直接传空列表。如果后面机器复用的话，这里需要查询出剩余的端口列表
                        "server_ports": [],
                        "meta_role": "",
                        "cluster_domain": cluster_info["domain_name"],
                        "app": app,
                        "app_name": app_name,
                        "cluster_name": cluster_info["cluster_name"],
                        "cluster_type": cluster_info["cluster_type"],
                    }
                ]
            }
            act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
            acts_list.append(
                {
                    "act_name": _("{}卸载bkdbmon").format(ip),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )
        redis_pipeline.add_parallel_acts(acts_list=acts_list)

        acts_list = []
        for ip in proxy_ips:
            # proxy执行下架
            act_kwargs.exec_ip = ip
            act_kwargs.cluster = {
                "ip": ip,
                "port": cluster_info["proxy_map"][ip],
                "operate": DBActuatorTypeEnum.Proxy.value + "_" + RedisActuatorActionEnum.Shutdown.value,
            }
            act_kwargs.get_redis_payload_func = RedisActPayload.proxy_operate_payload.__name__
            acts_list.append(
                {
                    "act_name": _("{}下架proxy实例").format(ip),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )

        for ip in redis_ips:
            act_kwargs.cluster = {"is_cluster_shutdown": True}
            act_kwargs.exec_ip = ip
            act_kwargs.get_redis_payload_func = RedisActPayload.redis_shutdown_payload.__name__
            acts_list.append(
                {
                    "act_name": _("{}下架redis实例").format(ip),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )
        redis_pipeline.add_parallel_acts(acts_list=acts_list)

        # TODO 这里是否要清理配置文件？ dbconf暂时没接口

        # 集群元数据删除
        act_kwargs.cluster = {
            "meta_func_name": RedisDBMeta.cluster_shutdown.__name__,
            "cluster_type": cluster_info["cluster_type"],
        }
        redis_pipeline.add_act(
            act_name=_("删除集群元数据"), act_component_code=RedisDBMetaComponent.code, kwargs=asdict(act_kwargs)
        )

        # 探针处理：
        # 1. 机器上仍有其它集群/实例存活：按「本机剩余实例」刷新探针配置，避免同机其它实例掉出监控
        # 2. 机器上已无任何 Redis 实例：停止探针进程（探针目录由主机回收流程 probe_clean_sub_flow 清理）
        # 当 env.ENABLE_DBHA_V2 = False 或业务不在 probe_deploy_bizs 白名单内时跳过
        probe_ips = list(dict.fromkeys(all_ips))
        if env.ENABLE_DBHA_V2 and is_probe_deploy_biz_enabled(self.data.get("bk_biz_id")) and probe_ips:
            # 编排期元数据尚未删除，需显式排除本次下架的 ip:port（含 proxy 与 storage）
            exclude_ip_ports = {ip: [port] for ip, port in cluster_info["proxy_map"].items()}
            for ip, ports in cluster_info["redis_map"].items():
                exclude_ip_ports.setdefault(ip, []).extend(ports)
            remaining_metadata = collect_ip_metadata_map(probe_ips, exclude=exclude_ip_ports)
            if remaining_metadata:
                redis_pipeline.add_sub_pipeline(
                    sub_flow=probe_start_with_metadata_sub_flow(
                        root_id=self.root_id,
                        data=self.data,
                        bk_cloud_id=cluster_info["bk_cloud_id"],
                        ip_metadata_map=remaining_metadata,
                        # 探针可能未接入，刷新失败不阻断下架单据
                        error_ignorable=True,
                    )
                )
            stop_probe_ips = [ip for ip in probe_ips if ip not in remaining_metadata]
            if stop_probe_ips:
                redis_pipeline.add_sub_pipeline(
                    sub_flow=probe_stop_sub_flow(
                        root_id=self.root_id,
                        data=self.data,
                        bk_cloud_id=cluster_info["bk_cloud_id"],
                        ips=stop_probe_ips,
                    )
                )

        redis_pipeline.run_pipeline()
