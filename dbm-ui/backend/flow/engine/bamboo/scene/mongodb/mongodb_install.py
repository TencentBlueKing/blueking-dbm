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
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend import env
from backend.db_meta.enums.cluster_type import ClusterType
from backend.flow.consts import DEPENDENCIES_PLUGINS, MongoDBClusterRole
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.mongodb.mongodb_install_dbmon import add_install_dbmon
from backend.flow.engine.bamboo.scene.mongodb.sub_task.mongos_install import mongos_install
from backend.flow.engine.bamboo.scene.mongodb.sub_task.replicaset_install import replicaset_install
from backend.flow.plugins.components.collections.common.bind_cluster_tags import BindClusterTagsComponent
from backend.flow.plugins.components.collections.common.install_nodeman_plugin import (
    InstallNodemanPluginServiceComponent,
)
from backend.flow.plugins.components.collections.mongodb.add_domain_to_dns import ExecAddDomainToDnsOperationComponent
from backend.flow.plugins.components.collections.mongodb.add_password_to_db import (
    ExecAddPasswordToDBOperationComponent,
)
from backend.flow.plugins.components.collections.mongodb.add_relationship_to_meta import (
    ExecAddRelationshipOperationComponent,
)
from backend.flow.plugins.components.collections.mongodb.exec_actuator_job import ExecuteDBActuatorJobComponent
from backend.flow.plugins.components.collections.mongodb.mongodb_apply_summary import (
    MongoReplicaSetApplySummaryComponent,
    MongoShardApplySummaryComponent,
    add_mongodb_apply_summary_output_act,
    add_mongodb_batch_apply_summary_output_act,
)
from backend.flow.plugins.components.collections.mongodb.send_media import ExecSendMediaOperationComponent
from backend.flow.utils.mongodb.calculate_cluster import calculate_cluster
from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs
from backend.flow.utils.mongodb.version_utils import extract_mongodb_version_tuple

logger = logging.getLogger("flow")


def resolve_deploy_cluster_tags(tags) -> list:
    """校验部署标签。空值表示不绑定。形状与单据 DeployClusterTagsField 一致。

    在编排阶段失败，避免绕过单据校验的参数拖到部署中途才报错。
    """

    if not tags:
        return []
    if not isinstance(tags, list):
        raise ValueError(_("集群标签必须是列表，例如 [{{'env': 'test'}}]，实际: {}").format(tags))

    normalized = []
    keys = set()
    for tag in tags:
        if not isinstance(tag, dict) or len(tag) != 1:
            raise ValueError(_("每个标签必须包含一个键值对: {}").format(tag))
        key, value = next(iter(tag.items()))
        if not isinstance(key, str) or not key.strip() or len(key) > 64:
            raise ValueError(_("标签键不能为空且不能超过64个字符: {}").format(key))
        if not isinstance(value, str) or len(value) > 255:
            raise ValueError(_("标签值必须是不超过255个字符的字符串: {}").format(value))
        if key in keys:
            raise ValueError(_("同一集群的标签键不能重复: {}").format(key))
        keys.add(key)
        normalized.append({key: value})
    return normalized


def bind_cluster_tags_kwargs(bk_biz_id, immute_domain: str, tags: list) -> dict:
    """构造绑定集群标签节点参数。标签写入走 BindClusterTagsComponent，与 Redis 部署一致。"""

    return {
        "cluster": {
            "bk_biz_id": int(bk_biz_id),
            "immute_domain": immute_domain,
            "tags": resolve_deploy_cluster_tags(tags),
        }
    }


def _append_bind_cluster_tags_act(pipeline: Builder, bk_biz_id, immute_domain: str, tags, act_name: str):
    """串行追加绑定节点。无标签则跳过。多个副本集不能并行 get_or_create 同一新标签。"""

    tags = resolve_deploy_cluster_tags(tags)
    if not tags:
        return
    pipeline.add_act(
        act_name=act_name,
        act_component_code=BindClusterTagsComponent.code,
        kwargs=bind_cluster_tags_kwargs(bk_biz_id, immute_domain, tags),
    )


def mongodb_needs_sessions_balance(db_version: str) -> bool:
    """MongoDB 6 及以上的分片集群才均衡 config.system.sessions。

    db_version 为空或无法解析时抛出 ValueError，避免 6 及以上的集群静默跳过均衡。
    """

    if not db_version:
        raise ValueError("db_version is required to balance config.system.sessions")
    major = extract_mongodb_version_tuple(str(db_version))[0]
    return major >= 6


def install_plugin(pipeline: Builder, get_kwargs: ActKwargs, new_cluster: bool):
    """安装蓝鲸插件；测试环境可用 MONGODB_SKIP_INSTALL_PLUGIN=true 跳过。"""

    if getattr(env, "MONGODB_SKIP_INSTALL_PLUGIN", False):
        logger.warning("MONGODB_SKIP_INSTALL_PLUGIN=true, skip nodeman plugin install")
        return

    acts_list = []
    for plugin_name in DEPENDENCIES_PLUGINS:
        acts_list.append(
            {
                "act_name": _("安装[{}]插件".format(plugin_name)),
                "act_component_code": InstallNodemanPluginServiceComponent.code,
                "kwargs": get_kwargs.get_install_plugin_kwargs(plugin_name=plugin_name, new_cluster=new_cluster),
            }
        )
    pipeline.add_parallel_acts(acts_list=acts_list)


class MongoDBInstallFlow(object):
    """MongoDB安装flow"""

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        传入参数
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表，是dict格式
        """

        self.root_id = root_id
        # 计算cluster分布
        payload_clusters = calculate_cluster(data)
        self.data = payload_clusters
        self.get_kwargs = ActKwargs()
        self.get_kwargs.payload = payload_clusters
        self.get_kwargs.get_init_info()
        self.get_kwargs.get_file_path()

    def prepare_job(self, pipeline: Builder):
        """
        准备工作
        """

        # 获取appdba和appmonitor密码
        self.get_kwargs.get_app_dba_monitor_pwd()

        # 安装蓝鲸插件
        install_plugin(pipeline=pipeline, get_kwargs=self.get_kwargs, new_cluster=True)

        # 介质下发——job的api可以多个IP并行执行
        kwargs = self.get_kwargs.get_send_media_kwargs(media_type="all")
        pipeline.add_act(
            act_name=_("MongoDB-介质下发"), act_component_code=ExecSendMediaOperationComponent.code, kwargs=kwargs
        )

        # 创建原子任务执行目录
        kwargs = self.get_kwargs.get_create_dir_kwargs()
        pipeline.add_act(
            act_name=_("MongoDB-创建原子任务执行目录"),
            act_component_code=ExecuteDBActuatorJobComponent.code,
            kwargs=kwargs,
        )

        # 机器初始化——job的api可以多个IP并行执行
        kwargs = self.get_kwargs.get_os_init_kwargs()
        pipeline.add_act(
            act_name=_("MongoDB-机器初始化"), act_component_code=ExecuteDBActuatorJobComponent.code, kwargs=kwargs
        )

    def install_dbmon(self, data: dict, pipeline: Builder):
        """
        install_dbmon, please run this after add_relationship_to_meta
        """
        ip_list = self.get_kwargs.payload["hosts"]
        exec_ips = [host["ip"] for host in ip_list]
        bk_cloud_id = ip_list[0]["bk_cloud_id"]
        add_install_dbmon(self.root_id, data, pipeline, exec_ips, bk_cloud_id, allow_empty_instance=True)

    def multi_replicaset_install_flow(self):
        """
        multi replicaset install流程
        """

        resolve_deploy_cluster_tags(self.data.get("tags"))
        for replicaset_info in self.data.get("sets") or []:
            resolve_deploy_cluster_tags(replicaset_info.get("tags"))

        # 创建流程实例
        pipeline = Builder(root_id=self.root_id, data=self.data)

        # 下发介质和os初始化
        self.prepare_job(pipeline=pipeline)

        # 复制集安装——子流程并行
        sub_pipelines = []
        for replicaset_info in self.data["sets"]:
            self.get_kwargs.replicaset_info = replicaset_info
            sub_pipline = replicaset_install(
                root_id=self.root_id,
                ticket_data=self.data,
                sub_kwargs=self.get_kwargs,
                cluster=False,
                cluster_role="",
                config_svr=False,
            )
            sub_pipelines.append(sub_pipline)
        pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)

        # 复制集关系写入meta
        for replicaset_info in self.data["sets"]:
            kwargs = self.get_kwargs.get_add_relationship_to_meta_kwargs(replicaset_info=replicaset_info)
            pipeline.add_act(
                act_name=_("MongoDB--添加复制集{}关系到meta".format(replicaset_info["set_id"])),
                act_component_code=ExecAddRelationshipOperationComponent.code,
                kwargs=kwargs,
            )

        # 安装dbmon
        self.install_dbmon(data=self.data, pipeline=pipeline)

        # 写入副本集信息摘要(地区/域名/端口)，供前端「执行摘要」展示
        summary_items = [
            {
                "bk_biz_id": self.data["bk_biz_id"],
                "domain_name": replicaset_info["nodes"][0]["domain"],
                "region": self.data.get("city") or "",
                "port": replicaset_info["port"],
            }
            for replicaset_info in self.data["sets"]
        ]
        add_mongodb_batch_apply_summary_output_act(
            pipeline=pipeline,
            items=summary_items,
            component_code=MongoReplicaSetApplySummaryComponent.code,
        )

        # 摘要之后串行绑定。集群此时已 ONLINE，绑定失败不能挡住 dbmon 和摘要，
        # 也不能并行 get_or_create 同一个新标签（唯一约束）。
        for replicaset_info in self.data["sets"]:
            domain = replicaset_info["nodes"][0]["domain"]
            _append_bind_cluster_tags_act(
                pipeline,
                self.data["bk_biz_id"],
                domain,
                replicaset_info.get("tags") or self.data.get("tags"),
                _("{}-绑定集群标签").format(domain),
            )

        # 运行流程
        pipeline.run_pipeline()

    def cluster_install_flow(self):
        """
        cluster install流程
        """

        resolve_deploy_cluster_tags(self.data.get("tags"))

        # 创建流程实例
        pipeline = Builder(root_id=self.root_id, data=self.data)

        # 下发介质和os初始化
        self.prepare_job(pipeline=pipeline)

        # 保存配置到dbconfig
        self.get_kwargs.save_conf(namespace=ClusterType.MongoShardedCluster.value)
        # 密码服务获取管理用户密码 shard，config的密码保持一致
        self.get_kwargs.get_user_password_kwargs()

        # cluster安装
        # config和shard安装——子流程并行
        sub_pipelines = []
        # 安装shard
        for replicaset_info in self.data["shards"]:
            self.get_kwargs.replicaset_info = replicaset_info
            sub_pipline = replicaset_install(
                root_id=self.root_id,
                ticket_data=self.data,
                sub_kwargs=self.get_kwargs,
                cluster=True,
                cluster_role=MongoDBClusterRole.ShardSvr,
                config_svr=False,
            )
            sub_pipelines.append(sub_pipline)
        # 安装config
        self.get_kwargs.replicaset_info = self.data["config"]
        sub_pipline = replicaset_install(
            root_id=self.root_id,
            ticket_data=self.data,
            sub_kwargs=self.get_kwargs,
            cluster=True,
            cluster_role=MongoDBClusterRole.ConfigSvr,
            config_svr=True,
        )
        sub_pipelines.append(sub_pipline)
        pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)

        # mongos安装——子流程并行
        self.get_kwargs.mongos_info = self.data["mongos"]
        sub_pipline = mongos_install(
            root_id=self.root_id, ticket_data=self.data, sub_kwargs=self.get_kwargs, increase_mongos=False
        )
        pipeline.add_sub_pipeline(sub_flow=sub_pipline)

        # 添加shard到cluster
        kwargs = self.get_kwargs.get_add_shard_to_cluster_kwargs()
        pipeline.add_act(
            act_name=_("MongoDB--添加shards到cluster"),
            act_component_code=ExecuteDBActuatorJobComponent.code,
            kwargs=kwargs,
        )

        # cluster关系写入meta
        kwargs = self.get_kwargs.get_add_relationship_to_meta_kwargs(replicaset_info={})
        pipeline.add_act(
            act_name=_("MongoDB--添加关系到meta"),
            act_component_code=ExecAddRelationshipOperationComponent.code,
            kwargs=kwargs,
        )

        # 创建默认用户
        kwargs = self.get_kwargs.get_default_user_kwargs(cluster_type=ClusterType.MongoShardedCluster.value)
        pipeline.add_act(
            act_name=_("MongoDB--创建默认用户"), act_component_code=ExecuteDBActuatorJobComponent.code, kwargs=kwargs
        )
        # 保存默认用户到密码服务
        kwargs = self.get_kwargs.get_save_default_pwd_kwargs(cluster_type=ClusterType.MongoShardedCluster.value)
        pipeline.add_act(
            act_name=_("MongoDB--保存默认用户密码"),
            act_component_code=ExecAddPasswordToDBOperationComponent.code,
            kwargs=kwargs,
        )

        # cluster初始配置
        kwargs = self.get_kwargs.get_mongodb_cluster_init_kwargs()
        pipeline.add_act(
            act_name=_("MongoDB--cluster初始化设置"),
            act_component_code=ExecuteDBActuatorJobComponent.code,
            kwargs=kwargs,
        )

        # 均衡脚本用 dba 执行。MongoDB 6 起先给 dba 补上 config.system.sessions 的
        # splitChunk / moveChunk，再按 UUID 分割点把 chunk 摊到各个分片。
        # 脚本不打开 balancer，结束时确认 balancer 已关闭。
        if mongodb_needs_sessions_balance(self.data.get("db_version")):
            kwargs = self.get_kwargs.get_grant_sessions_chunk_role_kwargs()
            pipeline.add_act(
                act_name=_("MongoDB--授予config.system.sessions均衡权限"),
                act_component_code=ExecuteDBActuatorJobComponent.code,
                kwargs=kwargs,
            )
            kwargs = self.get_kwargs.get_balance_sessions_kwargs()
            pipeline.add_act(
                act_name=_("MongoDB--均衡config.system.sessions"),
                act_component_code=ExecuteDBActuatorJobComponent.code,
                kwargs=kwargs,
            )

        # 域名写入dns
        kwargs = self.get_kwargs.get_add_domain_to_dns_kwargs(cluster=True)
        pipeline.add_act(
            act_name=_("MongoDB--添加domain到dns"),
            act_component_code=ExecAddDomainToDnsOperationComponent.code,
            kwargs=kwargs,
        )

        # 安装dbmon
        self.install_dbmon(data=self.data, pipeline=pipeline)

        # 写入分片集群信息摘要(地区/域名/端口)，供前端「执行摘要」展示
        add_mongodb_apply_summary_output_act(
            pipeline=pipeline,
            bk_biz_id=self.data["bk_biz_id"],
            domain_name=self.data["mongos"]["domain"],
            region=self.data.get("city") or "",
            port=self.data["mongos"]["port"],
            component_code=MongoShardApplySummaryComponent.code,
        )

        # 放在默认用户、DNS、dbmon 和摘要之后。绑定失败时集群已经可用，节点可重试。
        _append_bind_cluster_tags_act(
            pipeline,
            self.data["bk_biz_id"],
            self.data["mongos"]["domain"],
            self.data.get("tags"),
            _("绑定集群标签"),
        )

        # 运行流程
        pipeline.run_pipeline()
