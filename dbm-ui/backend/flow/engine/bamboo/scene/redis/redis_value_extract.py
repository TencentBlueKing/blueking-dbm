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

import logging
from dataclasses import asdict
from typing import Dict, Optional

from django.conf import settings
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import InstanceRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import Cluster
from backend.exec_host.allocator import ExecHostAllocator, snapshot_keystat_pkg
from backend.exec_host.models import ExecHostScene
from backend.flow.consts import ConfigDefaultEnum, RedisActuatorActionEnum
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.redis.exec_actuator_job2 import RedisExecJobComponent2
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext

logger = logging.getLogger("flow")

MEMORY_CLUSTER_TYPES = {
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.TendisRedisInstance.value,
}


def get_fileserver():
    return {
        "url": settings.BKREPO_ENDPOINT_URL,
        "bucket": settings.BKREPO_BUCKET,
        "password": settings.BKREPO_PASSWORD,
        "username": settings.BKREPO_USERNAME,
        "project": settings.BKREPO_PROJECT,
    }


class RedisValueExtractFlow(object):
    """内存版 Redis 从 Slave dump RDB 并提取 Value。"""

    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.data = data

    def run_flow(self):
        rules = self.data.get("rules") or []
        if not rules:
            raise Exception(_("rules 不能为空"))

        keystat_pkg = snapshot_keystat_pkg()
        trans_files = GetFileList(db_type=DBType.Redis)
        file_list = trans_files.get_db_actuator_package() + trans_files.redis_keystat_package()
        fileserver = get_fileserver()
        prepared = []
        for rule in rules:
            cluster = Cluster.objects.get(id=rule["cluster_id"], bk_biz_id=self.data["bk_biz_id"])
            if cluster.cluster_type not in MEMORY_CLUSTER_TYPES:
                raise Exception(_("集群 {} 不是内存版 Redis，不支持提取 Value").format(cluster.immute_domain))
            slaves = self._select_slaves(cluster, rule.get("slaves") or [])
            if not slaves:
                raise Exception(_("集群 {} 没有可用的 Slave 实例").format(cluster.immute_domain))
            prepared.append({"cluster": cluster, "slaves": slaves, "rule": rule})

        trans_targets = {}
        cluster_exec = {}
        try:
            for item in prepared:
                cluster = item["cluster"]
                host = ExecHostAllocator.acquire_for_cluster(
                    cluster,
                    self.root_id,
                    self.data,
                    ExecHostScene.REDIS_VALUE_EXTRACT.value,
                    created_by=self.data.get("created_by") or "system",
                )
                cluster_exec[cluster.id] = {
                    "cluster": cluster,
                    "host": host,
                    "slaves": item["slaves"],
                    "rule": item["rule"],
                }
                trans_targets[(host.bk_cloud_id, host.ip)] = True

            pipeline = Builder(root_id=self.root_id, data=self.data)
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

            acts_list = []
            for item in cluster_exec.values():
                cluster = item["cluster"]
                host = item["host"]
                rule = item["rule"]
                acts_list.append(
                    {
                        "act_name": _("提取 Value: {}").format(cluster.immute_domain),
                        "act_component_code": RedisExecJobComponent2.code,
                        "kwargs": self.make_kwargs(cluster, rule, item["slaves"], host.ip, keystat_pkg, fileserver),
                    }
                )
            pipeline.add_parallel_acts(acts_list=acts_list)
            pipeline.run_pipeline()
        except Exception:
            try:
                ExecHostAllocator.release_by_root_id(self.root_id)
            except Exception:
                logger.exception(_("释放 ExecHost 槽位失败 root_id={}").format(self.root_id))
            raise

    @staticmethod
    def _select_slaves(cluster, slave_addrs):
        qs = cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_SLAVE).select_related("machine")
        slaves = [{"addr": f"{ins.machine.ip}:{ins.port}"} for ins in qs]
        if not slave_addrs:
            return slaves
        slave_set = {item["addr"] for item in slaves}
        selected = []
        for addr in slave_addrs:
            if addr not in slave_set:
                raise Exception(_("实例 {} 不是集群 {} 的 Slave").format(addr, cluster.immute_domain))
            selected.append({"addr": addr})
        return selected

    @classmethod
    def make_kwargs(cls, cluster, rule, slaves, exec_ip, keystat_pkg, fileserver):
        passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster.immute_domain)
        keys = rule.get("keys") or []
        if isinstance(keys, str):
            keys = [line.strip() for line in keys.splitlines() if line.strip()]
        return {
            "set_trans_data_dataclass": CommonContext.__name__,
            "get_trans_data_ip_var": None,
            "bk_cloud_id": cluster.bk_cloud_id,
            "exec_ip": exec_ip,
            "db_act_template": {
                "action": RedisActuatorActionEnum.VALUE_EXTRACT.value,
                "exec_account": "root",
                "sudo_account": "root",
                "file_path": ConfigDefaultEnum.DATA_DIRS[0],
                "payload": {
                    "cluster_id": cluster.id,
                    "domain": cluster.immute_domain,
                    "bk_cloud_id": cluster.bk_cloud_id,
                    "exec_ip": exec_ip,
                    "redis_password": passwd_ret["redis_password"],
                    "ins_list": slaves,
                    "path": rule.get("path") or "",
                    "white_regex": rule.get("white_regex") or "",
                    "black_regex": rule.get("black_regex") or "",
                    "keys": keys,
                    "check_interval": 10,
                    "fileserver": fileserver,
                    "keystat_pkg": keystat_pkg,
                },
            },
        }
