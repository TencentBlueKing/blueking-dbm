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

from copy import deepcopy
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.db_meta.enums import InstanceRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.flow.consts import MongoDBClusterRole, MongoDBManagerUser
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.flow.plugins.components.collections.mongodb.add_domain_to_dns import ExecAddDomainToDnsOperationComponent
from backend.flow.plugins.components.collections.mongodb.add_password_to_db import (
    ExecAddPasswordToDBOperationComponent,
)
from backend.flow.plugins.components.collections.mongodb.delete_domain_from_dns import (
    ExecDeleteDomainFromDnsOperationComponent,
)
from backend.flow.plugins.components.collections.mongodb.delete_password_from_db import (
    ExecDeletePasswordFromDBOperationComponent,
)
from backend.flow.plugins.components.collections.mongodb.exec_actuator_job import ExecuteDBActuatorJobComponent
from backend.flow.plugins.components.collections.mongodb.mongo_add_alarm_shield import MongoAddAlarmShieldComponent
from backend.flow.plugins.components.collections.mongodb.mongodb_capcity_chgs_meta import MongoDBCapcityMetaComponent
from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs
from backend.flow.utils.mongodb.skip_primary_confirm import should_skip_primary_confirm


def migrate_mongod_replace(
    root_id: str,
    ticket_data: Optional[Dict],
    sub_sub_kwargs: ActKwargs,
    cluster_role: str,
    info: dict,
) -> SubBuilder:
    """
    mongod替换流程
    """

    # 获取变量
    sub_sub_get_kwargs = deepcopy(sub_sub_kwargs)

    # 创建子流程
    sub_sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)

    # 获取参数
    instance_role_exclude_backup = [
        InstanceRole.MONGO_M1.value,
        InstanceRole.MONGO_M2.value,
        InstanceRole.MONGO_M3.value,
        InstanceRole.MONGO_M4.value,
        InstanceRole.MONGO_M5.value,
        InstanceRole.MONGO_M6.value,
        InstanceRole.MONGO_M7.value,
        InstanceRole.MONGO_M8.value,
        InstanceRole.MONGO_M9.value,
        InstanceRole.MONGO_M10.value,
    ]
    new_node = info["target"]  # 新节点信息
    sub_sub_get_kwargs.payload["app"] = sub_sub_get_kwargs.payload["bk_app_abbr"]

    sub_sub_get_kwargs.replicaset_info["port"] = sub_sub_get_kwargs.db_instance["port"]

    admin_user = MongoDBManagerUser.DbaUser.value
    # 删除老实例密码使用 获取密码使用
    sub_sub_get_kwargs.payload["nodes"] = [
        {
            "ip": info["ip"],
            "domain": sub_sub_get_kwargs.db_instance.get("domain", ""),
            "port": sub_sub_get_kwargs.db_instance["port"],
            "bk_cloud_id": info["bk_cloud_id"],
            "instance_role": sub_sub_get_kwargs.db_instance["instance_role"],
        }
    ]

    # 获取密码
    get_password = {}
    get_password["usernames"] = sub_sub_get_kwargs.manager_users
    sub_sub_get_kwargs.payload["passwords"] = sub_sub_get_kwargs.get_password_from_db(info=get_password)["passwords"]

    # 主备切换参数
    admin_password = sub_sub_get_kwargs.payload["passwords"][admin_user]
    step_down_info = {
        "exec_ip": "",
        "exec_bk_cloud_id": 0,
        "ip": "",
        "port": 0,
        "target_ip": info["ip"],
        "admin_user": admin_user,
        "admin_password": admin_password,
    }

    # 添加新节点
    port = sub_sub_get_kwargs.db_instance["port"]
    target = {
        "ip": new_node["ip"],
        "port": port,
        "priority": "",
        "hidden": "",
    }
    add_node_info = {
        "exec_ip": new_node["ip"],
        "exec_bk_cloud_id": new_node["bk_cloud_id"],
        "ip": "",
        "port": 0,
        "bk_cloud_id": info["bk_cloud_id"],
        "admin_user": admin_user,
        "admin_password": admin_password,
        "target": target,
    }
    if sub_sub_get_kwargs.db_instance["instance_role"] in instance_role_exclude_backup:
        add_node_info["target"]["priority"] = "1"
        add_node_info["target"]["hidden"] = "0"
    elif sub_sub_get_kwargs.db_instance["instance_role"] == InstanceRole.MONGO_BACKUP.value:
        add_node_info["target"]["priority"] = "0"
        add_node_info["target"]["hidden"] = "1"

    # 副本集移除老节点信息 移除节点作为执行操作节点
    source = {
        "ip": info["ip"],
        "port": port,
    }
    remove_node_info = {
        "exec_ip": new_node["ip"],
        "exec_bk_cloud_id": new_node["bk_cloud_id"],
        "ip": new_node["ip"],
        "port": port,
        "bk_cloud_id": info["bk_cloud_id"],
        "admin_user": admin_user,
        "admin_password": admin_password,
        "source": source,
    }

    # 下架节点信息
    nodes_info = [
        {
            "ip": info["ip"],
            "domain": sub_sub_get_kwargs.db_instance.get("domain", ""),
            "port": sub_sub_get_kwargs.db_instance["port"],
            "bk_cloud_id": info["bk_cloud_id"],
        }
    ]

    if cluster_role:
        sub_sub_get_kwargs.cluster_type = ClusterType.MongoShardedCluster.value
        cluster_name = sub_sub_get_kwargs.db_instance["seg_range"]
        sub_sub_get_kwargs.payload["cluster_type"] = ClusterType.MongoShardedCluster.value
        sub_sub_get_kwargs.payload["set_id"] = sub_sub_get_kwargs.db_instance["seg_range"]
        cluster_conf_name = sub_sub_get_kwargs.db_instance["cluster_name"]
        sub_sub_get_kwargs.payload["key_file"] = sub_sub_get_kwargs.get_cluster_key_file(
            cluster_name=cluster_conf_name
        )
        sub_sub_get_kwargs.payload["config_nodes"] = []
        sub_sub_get_kwargs.payload["shards_nodes"] = []
        sub_sub_get_kwargs.payload["mongos_nodes"] = []
        if cluster_role == MongoDBClusterRole.ConfigSvr.value:
            sub_sub_get_kwargs.payload["config_nodes"] = [
                {
                    "ip": info["ip"],
                    "domain": sub_sub_get_kwargs.db_instance.get("domain", ""),
                    "port": sub_sub_get_kwargs.db_instance["port"],
                    "bk_cloud_id": info["bk_cloud_id"],
                }
            ]

        elif cluster_role == MongoDBClusterRole.ShardSvr.value:
            shard_nodes = {
                "nodes": [
                    {
                        "ip": info["ip"],
                        "domain": sub_sub_get_kwargs.db_instance.get("domain", ""),
                        "port": sub_sub_get_kwargs.db_instance["port"],
                        "bk_cloud_id": info["bk_cloud_id"],
                    }
                ]
            }
            sub_sub_get_kwargs.payload["shards_nodes"].append(shard_nodes)
    else:
        # 副本集下架需要检查连接
        sub_sub_get_kwargs.cluster_type = ClusterType.MongoReplicaSet.value
        cluster_name = sub_sub_get_kwargs.db_instance["cluster_name"]
        sub_sub_get_kwargs.payload["cluster_type"] = ClusterType.MongoReplicaSet.value
        sub_sub_get_kwargs.payload["set_id"] = cluster_name
        key_file = sub_sub_get_kwargs.get_cluster_key_file(cluster_name=cluster_name)
        sub_sub_get_kwargs.replicaset_info["key_file"] = key_file
        sub_sub_get_kwargs.payload["key_file"] = key_file

    # 公共参数
    node_info = nodes_info[0]
    sub_sub_get_kwargs.replicaset_info["set_id"] = cluster_name
    sub_sub_get_kwargs.replicaset_info["nodes"] = [
        {
            "ip": new_node["ip"],
            "domain": sub_sub_get_kwargs.db_instance.get("domain", ""),
            "bk_cloud_id": info["bk_cloud_id"],
            "port": sub_sub_get_kwargs.db_instance["port"],
        }
    ]

    sub_sub_get_kwargs.payload["bk_cloud_id"] = info["bk_cloud_id"]

    # mognod安装
    kwargs = sub_sub_get_kwargs.get_install_mongod_kwargs(node=new_node, cluster_role=cluster_role)
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-mongod安装-{}:{}".format(new_node["ip"], str(sub_sub_get_kwargs.db_instance["port"]))),
        act_component_code=ExecuteDBActuatorJobComponent.code,
        kwargs=kwargs,
    )

    # 执行为new ip
    exec_ip = new_node["ip"]
    exec_ip_bk_cloud_id = new_node["bk_cloud_id"]

    # mognod替换 需要适配 cluster
    if sub_sub_get_kwargs.db_instance["role_status"] == "primary":
        # 只跳过暂停。后面的主备切换照常做。
        if not should_skip_primary_confirm(ticket_data):
            sub_sub_pipeline.add_act(act_name=_("primary切换-人工确认"), act_component_code=PauseComponent.code, kwargs={})
        # 检查源端是否为主，如果为主则进行主备切换
        step_down_info["exec_ip"] = exec_ip
        step_down_info["exec_bk_cloud_id"] = exec_ip_bk_cloud_id
        # 在new ip 上通过 primary ip 去连接 db 执行操作 副本集中其他节点可能挂了
        step_down_info["ip"] = sub_sub_get_kwargs.db_instance["primary_ip"]
        step_down_info["port"] = sub_sub_get_kwargs.db_instance["primary_port"]
        kwargs = sub_sub_get_kwargs.get_step_down_kwargs(info=step_down_info)
        sub_sub_pipeline.add_act(
            act_name=_("MongoDB-主备切换-{}:{}".format(info["ip"], str(sub_sub_get_kwargs.db_instance["port"]))),
            act_component_code=ExecuteDBActuatorJobComponent.code,
            kwargs=kwargs,
        )
    # 添加新节点到副本集中
    # 操作ip为非需要替换的ip
    add_node_info["ip"] = sub_sub_get_kwargs.db_instance["primary_ip"]
    add_node_info["port"] = sub_sub_get_kwargs.db_instance["primary_port"]
    kwargs = sub_sub_get_kwargs.get_res_replace_add_node_kwargs(info=add_node_info)
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-添加node-{}:{}".format(new_node["ip"], str(sub_sub_get_kwargs.db_instance["port"]))),
        act_component_code=ExecuteDBActuatorJobComponent.code,
        kwargs=kwargs,
    )

    # 副本集更改dns
    # 添加新的dns
    if not cluster_role:
        kwargs = sub_sub_get_kwargs.get_add_domain_to_dns_kwargs(cluster=False)
        sub_sub_pipeline.add_act(
            act_name=_("MongoDB-添加新实例的domain到dns"),
            act_component_code=ExecAddDomainToDnsOperationComponent.code,
            kwargs=kwargs,
        )
        # 删除老的dns
        kwargs = sub_sub_get_kwargs.get_delete_domain_kwargs()
        sub_sub_pipeline.add_act(
            act_name=_("MongoDB-删除老实例的domain指向"),
            act_component_code=ExecDeleteDomainFromDnsOperationComponent.code,
            kwargs=kwargs,
        )

    # 密码服务修改密码
    # 添加新实例密码
    kwargs = sub_sub_get_kwargs.get_add_password_to_db_kwargs(
        usernames=[
            MongoDBManagerUser.DbaUser.value,
            MongoDBManagerUser.AppDbaUser.value,
            MongoDBManagerUser.MonitorUser.value,
            MongoDBManagerUser.AppMonitorUser.value,
        ],
        info=sub_sub_get_kwargs.replicaset_info,
    )
    # 用户获取密码
    kwargs = sub_sub_get_kwargs.get_password_from_db(info=kwargs)
    # 是否是部署单据
    kwargs["create"] = False
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-保存新实例的dba用户及额外管理用户密码"),
        act_component_code=ExecAddPasswordToDBOperationComponent.code,
        kwargs=kwargs,
    )
    # 删除老实例密码
    kwargs = sub_sub_get_kwargs.get_delete_pwd_kwargs()
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-删除老实例的dba用户及额外管理用户密码"),
        act_component_code=ExecDeletePasswordFromDBOperationComponent.code,
        kwargs=kwargs,
    )

    # 修改 meta
    kwargs = sub_sub_get_kwargs.get_scale_change_meta(info=info, instance=sub_sub_get_kwargs.db_instance)
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-mongod修改meta"), act_component_code=MongoDBCapcityMetaComponent.code, kwargs=kwargs
    )

    # 下架老实例
    # 屏蔽老实例监控
    act_name = _("MongoDB-mongod下架前屏蔽告警-{}:{}".format(info["ip"], str(sub_sub_get_kwargs.db_instance["port"])))
    kwargs = sub_sub_get_kwargs.get_add_alarm_shield_kwargs(
        ip=info["ip"], port=sub_sub_get_kwargs.db_instance["port"], description=act_name
    )
    sub_sub_pipeline.add_act(
        act_name=act_name,
        act_component_code=MongoAddAlarmShieldComponent.code,
        kwargs=kwargs,
    )

    # 下架节点设置为隐藏
    kwargs = sub_sub_get_kwargs.get_mongod_hidden_kwargs(
        info=info, hidden=True, port=sub_sub_get_kwargs.db_instance["port"]
    )
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-mongod下架前隐藏-{}:{}".format(info["ip"], str(sub_sub_get_kwargs.db_instance["port"]))),
        act_component_code=ExecuteDBActuatorJobComponent.code,
        kwargs=kwargs,
    )
    # 从复制集中移除老节点
    kwargs = sub_sub_get_kwargs.get_reduce_node_kwargs(info=remove_node_info)
    sub_sub_pipeline.add_act(
        act_name=_("MongoDB-移除node-{}:{}".format(node_info["ip"], str(sub_sub_get_kwargs.db_instance["port"]))),
        act_component_code=ExecuteDBActuatorJobComponent.code,
        kwargs=kwargs,
    )

    return sub_sub_pipeline.build_sub_process(
        sub_name=_("MongoDB--mongod替换--{}:{}".format(info["ip"], str(sub_sub_get_kwargs.db_instance["port"])))
    )
