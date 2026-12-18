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
from dataclasses import asdict
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.db_meta.enums import AccessLayer
from backend.db_meta.models import Machine, ProxyInstance, StorageInstance
from backend.db_services.ipchooser.constants import BkOsTypeCode
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import probe_clean_sub_flow
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.redis.atom_jobs import DirtyProxyMachineClear, DirtyRedisMachineClear
from backend.flow.plugins.components.collections.common.exec_clear_machine import ClearMachineScriptComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta

logger = logging.getLogger("flow")


class DirtyMachineClearFlow(object):
    """
    脏机清理流程
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表,是dict格式
        """
        self.root_id = root_id
        self.data = data
        self.data["clear_hosts"] = self.data.pop("hosts")
        # 清理的机器云区域相同，任取一台即可
        self.data["bk_cloud_id"] = self.data["clear_hosts"][0]["bk_cloud_id"]
        self.precheck()

    def precheck(self):
        for host in self.data["clear_hosts"]:
            ip = host["ip"]
            proxy_inst = ProxyInstance.objects.filter(
                machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"]
            ).first()
            storage_inst = StorageInstance.objects.filter(
                machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"]
            ).first()

            if proxy_inst:
                # 如果是proxy机器,其上任意实例属于某个集群,则报错
                for proxy_inst in ProxyInstance.objects.filter(
                    machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"]
                ):
                    cluster = proxy_inst.cluster.first()
                    if cluster:
                        logger.error(
                            "ip:{} is  proxy instance and belong to cluster:{}".format(ip, cluster.immute_domain)
                        )
                        raise Exception(
                            "ip:{} is  proxy instance and belong to cluster:{}".format(ip, cluster.immute_domain)
                        )

            if storage_inst:
                # 如果是storage机器,其上任意实例属于某个集群,则报错
                for storage_inst in StorageInstance.objects.filter(
                    machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"]
                ):
                    cluster = storage_inst.cluster.first()
                    if cluster:
                        logger.error(
                            "ip:{} is  storage instance and belong to cluster:{}".format(ip, cluster.immute_domain)
                        )

    def dirty_machine_clear_flow(self):
        """
        脏机器清理元数据和进程
        self.data:{
            "bk_biz_id": 1,
            "bk_cloud_id":0,
            "only_clear_dbmeta":True/False,
            "force": True/False,
            "clear_hosts":[
                {"ip":"a.a.a.a"},
            ]
        }
        """
        # 加个前置检查，以免误删。
        self.precheck_4_clean()

        # 物理清理机器需要 db_type/os_type 来选择清机脚本与执行账号
        self.data["db_type"] = self.data.get("db_type") or DBType.Redis.value
        # os_type 用于选 JOB 脚本语言, 统一转成字符串枚举值
        self.data["os_type"] = str(self.data.get("os_type") or BkOsTypeCode.LINUX.value)

        redis_pipeline = Builder(root_id=self.root_id, data=self.data)
        trans_files = GetFileList(db_type=DBType.Redis)
        act_kwargs = ActKwargs()
        act_kwargs.set_trans_data_dataclass = CommonContext.__name__
        act_kwargs.file_list = trans_files.redis_base()
        act_kwargs.is_update_trans_data = True
        act_kwargs.bk_cloud_id = self.data["bk_cloud_id"]

        sub_pipelines = []
        for host in self.data["clear_hosts"]:
            ip = host["ip"]
            params = {
                "ip": ip,
                "force": self.data.get("force", False),
                "only_clear_dbmeta": self.data.get("only_clear_dbmeta", False),
            }
            proxy_inst = ProxyInstance.objects.filter(
                machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"], bk_biz_id=self.data["bk_biz_id"]
            ).first()
            storage_inst = StorageInstance.objects.filter(
                machine__ip=ip, machine__bk_cloud_id=self.data["bk_cloud_id"], bk_biz_id=self.data["bk_biz_id"]
            ).first()
            if proxy_inst:
                sub_builder = DirtyProxyMachineClear(
                    root_id=self.root_id, ticket_data=self.data, sub_kwargs=act_kwargs, param=params
                )
                sub_pipelines.append(sub_builder)
            if storage_inst:
                sub_builder = DirtyRedisMachineClear(
                    root_id=self.root_id, ticket_data=self.data, sub_kwargs=act_kwargs, param=params
                )
                sub_pipelines.append(sub_builder)
        if sub_pipelines:
            redis_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)

        # 脏机清理: 实例下架/元数据清理完成后, 物理清理机器上的 redis 残留
        # (进程、/usr/local 二进制目录、/home/mysql 软链、/data 下目录、/etc/profile 环境变量)
        # 只清元数据的场景不动物理机
        if not self.data.get("only_clear_dbmeta", False):
            clear_ips = self.get_clean_targets()
            if clear_ips:
                # 清机脚本不会清理探针进程和 /home/mysql/dbha-v2 目录，物理清理前先停止并清理探针
                if env.ENABLE_DBHA_V2:
                    probe_ips = list(dict.fromkeys(item["ip"] for item in clear_ips))
                    redis_pipeline.add_sub_pipeline(
                        sub_flow=probe_clean_sub_flow(
                            root_id=self.root_id,
                            data=self.data,
                            bk_cloud_id=self.data["bk_cloud_id"],
                            ips=probe_ips,
                        )
                    )
                redis_pipeline.add_act(
                    act_name=_("清理机器"),
                    act_component_code=ClearMachineScriptComponent.code,
                    kwargs={"exec_ips": clear_ips},
                )

        # 清理主机池(DirtyMachine)中对应主机的记录
        meta_kwargs = ActKwargs(
            set_trans_data_dataclass=CommonContext.__name__,
            is_update_trans_data=False,
            cluster={
                "meta_func_name": RedisDBMeta.clear_dirty_machines.__name__,
                "clear_hosts": self.data["clear_hosts"],
                "bk_cloud_id": self.data["bk_cloud_id"],
            },
        )
        redis_pipeline.add_act(
            act_name=_("清理主机池数据"),
            act_component_code=RedisDBMetaComponent.code,
            kwargs=asdict(meta_kwargs),
        )
        redis_pipeline.run_pipeline()

    def get_clean_targets(self):
        """
        只对元数据中确实存在的主机执行物理清理, 避免对不存在/越权主机下发清机脚本
        """
        clear_hosts = self.data["clear_hosts"]
        existing_ips = set(
            Machine.objects.filter(
                ip__in=[host["ip"] for host in clear_hosts],
                bk_cloud_id=self.data["bk_cloud_id"],
                bk_biz_id=self.data["bk_biz_id"],
            ).values_list("ip", flat=True)
        )
        return [
            {"ip": host["ip"], "bk_cloud_id": host.get("bk_cloud_id", self.data["bk_cloud_id"])}
            for host in clear_hosts
            if host["ip"] in existing_ips
        ]

    def precheck_4_clean(self):
        """
        元数据前置检查：
        1. 不能属于任何集群
        2. 必须传入正确的 bizID 和 IP
        """
        for host in self.data["clear_hosts"]:
            ip = host["ip"]
            try:
                host_obj = Machine.objects.get(
                    ip=ip, bk_cloud_id=self.data["bk_cloud_id"], bk_biz_id=self.data["bk_biz_id"]
                )
                if host_obj.access_layer == AccessLayer.PROXY:
                    for proxy_obj in ProxyInstance.objects.filter(machine=host_obj).all():
                        if proxy_obj.cluster.count() > 0:
                            raise Exception("proxy {} in cluster , can't do this .".format(proxy_obj))
                elif host_obj.access_layer == AccessLayer.STORAGE:
                    for inst_obj in StorageInstance.objects.filter(machine=host_obj).all():
                        if inst_obj.cluster.count() > 0:
                            raise Exception("storage {} in cluster , can't do this .".format(inst_obj))
            except Machine.DoesNotExist:
                logger.info("{} host does not exists , ignore ".format(ip))
            except Exception as e:
                raise Exception("unkown exception... bugs {}:{}".format(ip, e))
