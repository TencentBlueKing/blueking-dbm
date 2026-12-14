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
from typing import Dict, List, Optional

from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, Machine
from backend.db_services.redis.autofix.probe_ctl import is_probe_deploy_biz_enabled
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import deploy_probe_with_metadata_sub_flow
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.redis.atom_jobs import (
    ClusterDbmonInstallAtomJob,
    ClusterIPsDbmonInstallAtomJob,
    SingleClusterDbmonInstallAtomJob,
)
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_probe_metadata import collect_ip_metadata_map

logger = logging.getLogger("flow")


# Redis 机器标准化流程 dbmon，介质重新下发，exporter 重写
class RedisDbmonSceneFlow(object):
    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表,是dict格式
        """
        self.root_id = root_id
        self.data = data

    @staticmethod
    def __get_cluster_info(bk_biz_id: int, hosts: List) -> dict:
        """获取集群现有信息"""
        if len(hosts) == 0:
            hosts = [machine_obj.ip for machine_obj in Machine.objects.filter(bk_biz_id=bk_biz_id)]
        return query_cluster_by_hosts(hosts)

    def batch_ips_update_dbmon(self):
        """### 适用于 集群中Master 机房裁撤/迁移替换场景 (成对替换)
        步骤：   获取机器实例列表--> 按照机器重装dbmon
        self.data (Dict):
        {
          "bk_biz_id":"", # 必须有
          "bk_cloud_id":11, # 必须有
          "hosts":[1.1.a.1,2.2.2.b], # 可选， 不传就是app 下所有redis机器
          "ticket_type": "REDIS_INSTALL_DBMON"
        }
        """
        # 去重；hosts 可选，不传时 __get_cluster_info 会取业务下所有 redis 机器
        hosts_set = set(self.data.get("hosts") or [])

        hosts_cluster_info = self.__get_cluster_info(self.data["bk_biz_id"], list(hosts_set))

        ips_group_by_cluster = {}
        for one_host in hosts_cluster_info:
            if not ips_group_by_cluster.get(one_host["cluster"]):
                ips_group_by_cluster[one_host["cluster"]] = []
            ips_group_by_cluster[one_host["cluster"]].append(one_host["ip"])

        # 实际需要标准化的机器以查询结果为准：hosts 不传时这里是业务下全部 redis 机器，
        # 不能用 hosts_set，否则探针配置刷新会被整体跳过
        probe_ips = list({one_host["ip"] for one_host in hosts_cluster_info})

        redis_pipeline = Builder(root_id=self.root_id, data=self.data)
        trans_files = GetFileList(db_type=DBType.Redis)
        act_kwargs = ActKwargs()
        act_kwargs.set_trans_data_dataclass = CommonContext.__name__
        act_kwargs.file_list = trans_files.redis_base()
        act_kwargs.is_update_trans_data = True
        act_kwargs.bk_cloud_id = self.data["bk_cloud_id"]

        # ### 部署DBMON #############################################################################
        sub_pipelines = []
        for cluster_domain, ips in ips_group_by_cluster.items():
            params = {
                "cluster_domain": cluster_domain,
                "ips": ips,
                "is_stop": False,
            }
            sub_builder = ClusterIPsDbmonInstallAtomJob(self.root_id, self.data, act_kwargs, params)
            sub_pipelines.append(sub_builder)
        redis_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        # ### 部署DBMON ########################################################################## 完毕 ###

        # 探针升级（停止旧探针 + 下发最新介质包 + 按指定元数据生成配置并启动）
        # 当 env.ENABLE_DBHA_V2 = False 或业务不在 probe_deploy_bizs 白名单内时禁用
        if env.ENABLE_DBHA_V2 and is_probe_deploy_biz_enabled(self.data.get("bk_biz_id")):
            ip_metadata_map = collect_ip_metadata_map(probe_ips)
            if ip_metadata_map:
                redis_pipeline.add_sub_pipeline(
                    sub_flow=deploy_probe_with_metadata_sub_flow(
                        root_id=self.root_id,
                        data=self.data,
                        bk_cloud_id=self.data["bk_cloud_id"],
                        ip_metadata_map=ip_metadata_map,
                    )
                )
            else:
                logger.warning("skip probe upgrade, probe metadata is incomplete, ips: %s", probe_ips)

        redis_pipeline.run_pipeline()

    def batch_clusters_update_dbmon(self):
        """集群机器整体重装dbmon
        self.data (Dict):
        {
          "bk_biz_id":"",
          "bk_cloud_id":0,
          "cluster_ids":[1,2,3],
          "is_stop": True/False, # 是否停止dbmon
        }
        """
        # 先cluster_id去重
        cluster_ids_set = set()
        for cluster_id in self.data["cluster_ids"]:
            cluster_ids_set.add(cluster_id)
        clusters = []
        for cluster_id in cluster_ids_set:
            try:
                cluster = Cluster.objects.get(id=cluster_id)
                clusters.append(cluster)
            except Cluster.DoesNotExist:
                raise Exception("cluster_id {} not exist".format(cluster_id))

        redis_pipeline = Builder(root_id=self.root_id, data=self.data)
        trans_files = GetFileList(db_type=DBType.Redis)
        act_kwargs = ActKwargs()
        act_kwargs.set_trans_data_dataclass = CommonContext.__name__
        act_kwargs.file_list = trans_files.redis_base()
        act_kwargs.is_update_trans_data = True
        act_kwargs.bk_cloud_id = self.data["bk_cloud_id"]

        single_clusters, other_clusters = [], []
        for c in clusters:
            if c.cluster_type == ClusterType.TendisRedisInstance.value:
                single_clusters.append(c)
            else:
                other_clusters.append(c)

        # 有主从的实例，需要按机器聚合下
        sub_pipelines = []
        if len(single_clusters) > 0:
            reinstall_dbmon = SingleClusterDbmonInstallAtomJob(
                self.root_id,
                self.data,
                act_kwargs,
                single_clusters,
                {
                    "is_stop": self.data.get("is_stop", False),
                    "restart_exporter": self.data.get("restart_exporter", False),
                },
            )
            sub_pipelines.append(reinstall_dbmon)

        # 集群架构
        for cluster in other_clusters:
            sub_pipeline = SubBuilder(root_id=self.root_id, data=self.data)

            passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster.immute_domain)
            params = {
                "cluster_domain": cluster.immute_domain,
                "redis_password": passwd_ret.get("redis_password", "NO_REDIS_PAS_CONFIED"),
                "proxy_password": passwd_ret.get("redis_proxy_password", "NO_PROXY_PAS_CONFIED"),
                "is_stop": self.data.get("is_stop", False),
                "restart_exporter": self.data.get("restart_exporter", False),
            }
            reinstall_dbmon = ClusterDbmonInstallAtomJob(self.root_id, self.data, act_kwargs, params)
            sub_pipeline.add_sub_pipeline(reinstall_dbmon)

            # 让GSE-重新下发exporter配置 （集群级别）
            if self.data.get("restart_exporter", False):
                act_kwargs.cluster = {
                    "meta_func_name": RedisDBMeta.flush_gse_exporter_config.__name__,
                    "cluster_id": cluster.id,
                    "immute_domain": cluster.immute_domain,
                }
                sub_pipeline.add_act(
                    act_name=_("重新下发GSE配置"),
                    act_component_code=RedisDBMetaComponent.code,
                    kwargs=asdict(act_kwargs),
                )

            act_kwargs.cluster = {
                "meta_func_name": RedisDBMeta.trigger_operate_collector_reinstall.__name__,
                "cluster_id": cluster.id,
                "immute_domain": cluster.immute_domain,
            }
            sub_pipeline.add_act(
                act_name=_("重新加载触发器配置"),
                act_component_code=RedisDBMetaComponent.code,
                kwargs=asdict(act_kwargs),
            )

            sub_pipelines.append(
                sub_pipeline.build_sub_process(sub_name=_("集群架构-{}-重新标准化").format(cluster.immute_domain))
            )
        redis_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)

        # 探针升级（停止旧探针 + 下发最新介质包 + 按指定元数据生成配置并启动）
        # 当 env.ENABLE_DBHA_V2 = False 或业务不在 probe_deploy_bizs 白名单内时禁用
        if env.ENABLE_DBHA_V2 and is_probe_deploy_biz_enabled(self.data.get("bk_biz_id")):
            probe_ips = set()
            for c in clusters:
                probe_ips.update(c.proxyinstance_set.values_list("machine__ip", flat=True))
                probe_ips.update(c.storageinstance_set.values_list("machine__ip", flat=True))
            ip_metadata_map = collect_ip_metadata_map(list(probe_ips))
            if ip_metadata_map:
                redis_pipeline.add_sub_pipeline(
                    sub_flow=deploy_probe_with_metadata_sub_flow(
                        root_id=self.root_id,
                        data=self.data,
                        bk_cloud_id=self.data["bk_cloud_id"],
                        ip_metadata_map=ip_metadata_map,
                    )
                )
            else:
                logger.warning("skip probe upgrade, probe metadata is incomplete, ips: %s", list(probe_ips))

        redis_pipeline.run_pipeline()
