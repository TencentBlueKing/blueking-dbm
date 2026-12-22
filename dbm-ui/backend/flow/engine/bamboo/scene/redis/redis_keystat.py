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

from backend.configuration.constants import DBType
from backend.core.encrypt.constants import AsymmetricCipherConfigType
from backend.core.encrypt.handlers import AsymmetricHandler
from backend.db_meta.api.cluster.nosqlcomm.redis_cluster_repo import DbmClusterRepository
from backend.db_meta.enums import InstanceRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models.cluster import Cluster
from backend.db_proxy.models import DBCloudProxy
from backend.exec_host.allocator import ExecHostAllocator, snapshot_keystat_pkg
from backend.exec_host.models import ExecHostScene
from backend.flow.consts import ConfigDefaultEnum, RedisActuatorActionEnum
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.redis.exec_actuator_job2 import RedisExecJobComponent2
from backend.flow.plugins.components.collections.redis.redis_keystat_restore_policy import (
    RedisKeystatRecordPolicyComponent,
    need_keystat_maxmemory_policy_steps,
)
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext

logger = logging.getLogger("flow")


class RedisKeystatFlow(object):
    """
    redis 内存分析统计

    元数据 major_version < 6：不涉及 maxmemory-policy（不下发 change、不编排记录/二次确认）。
    元数据 major_version >= 6：
      1) DRS confxx/CONFIG get 记录 maxmemory-policy
      2) actuator keystat（payload.change_maxmemory_policy=true；内部再看 live Major 决定是否临时改/defer）
      3) actuator 按记录值二次确认 maxmemory-policy（仅在 keystat 成功后执行）

    部署顺序：必须先把含 atom keystat_set_maxmemory_policy 的 dbactuator 以及 redis-keystat 工具包
    （key-splitter / rdb / redis-cli）下发到 ExecHost，再上新 Flow；
    否则分析成功后会卡在未知 atom（即便 defer 已恢复 policy，单据仍失败）。
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表，是dict格式
        """
        self.root_id = root_id
        self.data = data

    @staticmethod
    def __get_nginx_ip(bk_cloud_id: int) -> str:
        nginx = DBCloudProxy.objects.filter(bk_cloud_id=bk_cloud_id).last()
        if not nginx or not nginx.internal_address:
            raise Exception(_("未配置云区域{}的 nginx 代理(DBCloudProxy)，无法编排 Redis 内存分析").format(bk_cloud_id))
        return nginx.internal_address

    @staticmethod
    def __get_token(bk_cloud_id: int) -> str:
        token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{bk_cloud_id}_dbactuator_token"
        )
        return token

    def run_flow(self):
        clusters = self._load_and_validate_clusters()

        trans_files = GetFileList(db_type=DBType.Redis)
        file_list = trans_files.get_db_actuator_package() + trans_files.redis_keystat_package()
        keystat_pkg = snapshot_keystat_pkg()
        # nginx / token 为纯读校验，放在占槽之前，避免校验失败后槽位泄漏
        cluster_nginx = {}
        cluster_token = {}
        for info in self.data["infos"]:
            cluster = clusters[info["cluster_id"]]
            cluster_nginx[cluster.id] = self.__get_nginx_ip(cluster.bk_cloud_id)
            cluster_token[cluster.id] = self.__get_token(cluster.bk_cloud_id)

        try:
            cluster_exec_ip, trans_targets = self._acquire_exec_hosts(clusters)
            redis_pipeline = Builder(root_id=self.root_id, data=self.data)
            self._add_trans_file_acts(redis_pipeline, file_list, trans_targets)

            # 元数据 Major < 6：不编排策略节点，且 keystat payload.change_maxmemory_policy=false
            # 元数据 Major >= 6：DRS 记录 + actuator 二次确认；是否临时改仍由 live Major 决定
            policy_infos = [
                {"cluster_id": info["cluster_id"], "ins": info["ins"]}
                for info in self.data["infos"]
                if need_keystat_maxmemory_policy_steps(clusters[info["cluster_id"]].major_version)
            ]
            if policy_infos:
                redis_pipeline.add_act(
                    act_name=_("记录 maxmemory-policy"),
                    act_component_code=RedisKeystatRecordPolicyComponent.code,
                    kwargs={"set_trans_data_dataclass": CommonContext.__name__, "infos": policy_infos},
                )

            # 生成下发任务
            acts_list = []
            for info in self.data["infos"]:
                cluster = clusters[info["cluster_id"]]
                acts_list.append(
                    {
                        "act_name": _("实例内存分析统计: {}").format(cluster.immute_domain),
                        "act_component_code": RedisExecJobComponent2.code,
                        "kwargs": self.make_kwargs(
                            cluster,
                            info,
                            exec_ip=cluster_exec_ip[cluster.id],
                            nginx_ip=cluster_nginx[cluster.id],
                            db_cloud_token=cluster_token[cluster.id],
                            keystat_pkg=keystat_pkg,
                        ),
                    }
                )

            redis_pipeline.add_parallel_acts(acts_list=acts_list)

            # keystat 成功后，用中心机 actuator 按分析前记录值再对齐一次（DRS 不允许 confxx set）
            if policy_infos:
                restore_acts = []
                for info in policy_infos:
                    cluster = clusters[info["cluster_id"]]
                    restore_acts.append(
                        {
                            "act_name": _("二次确认 maxmemory-policy: {}").format(cluster.immute_domain),
                            "act_component_code": RedisExecJobComponent2.code,
                            "kwargs": self.make_restore_kwargs(
                                cluster,
                                info,
                                exec_ip=cluster_exec_ip[cluster.id],
                            ),
                        }
                    )
                redis_pipeline.add_parallel_acts(acts_list=restore_acts)

            redis_pipeline.run_pipeline()
        except Exception:
            try:
                ExecHostAllocator.release_by_root_id(self.root_id)
            except Exception:
                logger.exception(_("释放 ExecHost 槽位失败 root_id={}").format(self.root_id))
            raise

    def _load_and_validate_clusters(self):
        # 检查输入的记录是否合法
        cluster_ids = [info["cluster_id"] for info in self.data["infos"]]
        cluster_ids = list(set(cluster_ids))
        if len(cluster_ids) != len(self.data["infos"]):
            raise Exception("input records contain duplicate cluster_ids")

        if len(cluster_ids) == 0:
            raise Exception("input records contain no cluster_ids")

        clusters = DbmClusterRepository.fetch_many_cluster_dict(id__in=cluster_ids)
        if len(clusters) != len(cluster_ids):
            raise Exception("input records contain invalid cluster_ids")

        # 支持的集群类型
        support_cluster_types = [
            ClusterType.TendisTwemproxyRedisInstance.value,
            ClusterType.TendisPredixyRedisCluster.value,
            ClusterType.TendisRedisInstance.value,
        ]
        # check input records is valid
        for info in self.data["infos"]:
            cluster = clusters[info["cluster_id"]]
            if not cluster:
                raise Exception(f"cluster_id:{info['cluster_id']} not exist")

            # check bk_biz_id is the same
            if cluster.bk_biz_id != self.data["bk_biz_id"]:
                msg = f"cluster_id:{info['cluster_id']} not belong to bk_biz_id:{self.data['bk_biz_id']}, "
                raise Exception(msg + f"but belong to bk_biz_id:{cluster.bk_biz_id}")
            # check cluster type is supported
            if cluster.cluster_type not in support_cluster_types:
                raise Exception(f"cluster_type:{cluster.cluster_type} not supported")

        # check input records is valid, include ins, storage_list, cluster_shard_num, analyzed_shard_num
        for info in self.data["infos"]:
            cluster = clusters[info["cluster_id"]]
            if info["ins"] is None or len(info["ins"]) == 0:
                raise Exception(f"cluster_id:{cluster.id} no ins list")
            storage_list = DbmClusterRepository.fetch_storage_list(cluster_id=cluster.id)
            if not storage_list or len(storage_list) == 0:
                raise Exception(f"cluster_id:{cluster.id} no storage list")

            # check if all ins in storage_list, 如果不在，则抛出异常
            # 注意：ins 中的 addr 是 ip:port 格式，storage_list 中的 addr 是 ip:port 格式
            for ins in info["ins"]:
                if ins["addr"] not in [item["ip"] + ":" + str(item["port"]) for item in storage_list]:
                    raise Exception(f"ins:{ins['addr']} not in storage_list, storage_list: {storage_list}")

            if cluster.cluster_type == ClusterType.TendisTwemproxyRedisInstance.value:
                shard_list = DbmClusterRepository.build_shard_list_by_instance_list(storage_list)
                info["cluster_shard_num"] = len(shard_list)
                info["analyzed_shard_num"] = len(info["ins"])
            elif cluster.cluster_type == ClusterType.TendisPredixyRedisCluster.value:
                # TendisPredixyRedisCluster 没有分片信息，所以cluster_shard_num就是master数量
                master_num = sum(item["instance_role"] == InstanceRole.REDIS_MASTER.value for item in storage_list)
                info["cluster_shard_num"] = master_num
                info["analyzed_shard_num"] = len(info["ins"])
            elif cluster.cluster_type == ClusterType.TendisRedisInstance:
                # TendisRedisInstance 主从版，只有一个主节点，所以cluster_shard_num就是1
                info["cluster_shard_num"] = 1
                info["analyzed_shard_num"] = len(info["ins"])
            else:
                raise Exception(f"cluster_type:{cluster.cluster_type} not supported")
        return clusters

    def _acquire_exec_hosts(self, clusters):
        cluster_exec_ip = {}
        trans_targets = {}
        try:
            for info in self.data["infos"]:
                cluster = clusters[info["cluster_id"]]
                host = ExecHostAllocator.acquire_for_cluster(
                    cluster,
                    self.root_id,
                    self.data,
                    ExecHostScene.REDIS_KEYSTAT.value,
                    created_by=self.data.get("created_by") or "system",
                )
                cluster_exec_ip[cluster.id] = host.ip
                trans_targets[(host.bk_cloud_id, host.ip)] = host.ip
        except Exception:
            try:
                ExecHostAllocator.release_by_root_id(self.root_id)
            except Exception:
                logger.exception(_("释放 ExecHost 槽位失败 root_id={}").format(self.root_id))
            raise
        return cluster_exec_ip, trans_targets

    @staticmethod
    def _add_trans_file_acts(pipeline, file_list, trans_targets):
        trans_acts = []
        for cloud_id, exec_ip in trans_targets:
            act_kwargs = ActKwargs()
            act_kwargs.set_trans_data_dataclass = CommonContext.__name__
            act_kwargs.file_list = file_list
            act_kwargs.is_update_trans_data = True
            act_kwargs.bk_cloud_id = cloud_id
            act_kwargs.exec_ip = exec_ip
            trans_acts.append(
                {
                    "act_name": _("下发介质包: {}").format(exec_ip),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(act_kwargs),
                }
            )
        if len(trans_acts) == 1:
            pipeline.add_act(
                act_name=trans_acts[0]["act_name"],
                act_component_code=trans_acts[0]["act_component_code"],
                kwargs=trans_acts[0]["kwargs"],
            )
        elif trans_acts:
            pipeline.add_parallel_acts(acts_list=trans_acts)

    @classmethod
    def make_kwargs(
        cls, cluster: Cluster, info: dict, exec_ip: str, nginx_ip: str, db_cloud_token: str, keystat_pkg: dict
    ) -> dict:
        proxy_pwd = "not_used"
        passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster.immute_domain)
        redis_pwd = passwd_ret["redis_password"]
        return {
            "set_trans_data_dataclass": CommonContext.__name__,
            "get_trans_data_ip_var": None,
            "bk_cloud_id": cluster.bk_cloud_id,
            "exec_ip": exec_ip,
            "db_act_template": {
                "action": RedisActuatorActionEnum.KEYSTAT.value,
                "exec_account": "root",  # 执行脚本的用户，一般是root
                "sudo_account": "root",  # 执行actuator的用户，这里必须是必须用户.
                "file_path": ConfigDefaultEnum.DATA_DIRS[0],
                "payload": {
                    "cluster_id": cluster.id,
                    "cluster_shard_num": info["cluster_shard_num"],
                    "analyzed_shard_num": info["analyzed_shard_num"],
                    "bk_cloud_id": cluster.bk_cloud_id,
                    "exec_ip": exec_ip,
                    "api_server": "http://" + nginx_ip,
                    "db_cloud_token": db_cloud_token,
                    "check_interval": 60,  # 写入流量分析检查间隔时间，单位：秒
                    "record_id": info["record_id"],
                    "proxy_pwd": proxy_pwd,
                    "redis_password": redis_pwd,
                    "ins_list": info["ins"],
                    "check_last_visit": info["check_last_visit"],
                    "delimiter": info["delimiter"],
                    # 元数据 Major < 6 时为 false，禁止 actuator 改 maxmemory-policy（避免 live 偏高漏恢复）
                    "change_maxmemory_policy": need_keystat_maxmemory_policy_steps(cluster.major_version),
                    "keystat_pkg": keystat_pkg,
                },
            },
        }

    @classmethod
    def make_restore_kwargs(cls, cluster: Cluster, info: dict, exec_ip: str) -> dict:
        passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster.immute_domain)
        redis_pwd = passwd_ret["redis_password"]
        addrs = [ins["addr"] for ins in (info.get("ins") or []) if ins.get("addr")]
        return {
            "set_trans_data_dataclass": CommonContext.__name__,
            "get_trans_data_ip_var": None,
            "bk_cloud_id": cluster.bk_cloud_id,
            "exec_ip": exec_ip,
            "payload_func": {
                "module": "backend.flow.plugins.components.collections.redis.redis_keystat_restore_policy",
                "function": "inject_keystat_restore_policies",
            },
            "db_act_template": {
                "action": RedisActuatorActionEnum.KEYSTAT_SET_MAXMEMORY_POLICY.value,
                "exec_account": "root",
                "sudo_account": "root",
                "file_path": ConfigDefaultEnum.DATA_DIRS[0],
                "payload": {
                    "redis_password": redis_pwd,
                    "addrs": addrs,
                    # addr_policies 由 payload_func 从 trans_data 注入
                    "addr_policies": {},
                },
            },
        }
