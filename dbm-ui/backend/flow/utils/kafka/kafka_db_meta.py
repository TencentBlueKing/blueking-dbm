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

from django.db.transaction import atomic
from django.utils.translation import gettext as _

from backend.db_meta import api
from backend.db_meta.enums import InstanceRole, MachineType
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.constants import IpSource
from backend.flow.consts import DEFAULT_DB_MODULE_ID, KafkaRoleEnum
from backend.flow.utils.kafka.kafka_module_operate import KafkaCCTopoOperator

logger = logging.getLogger("flow")


class KafkaMeta(object):
    """
    根据单据信息和集群信息，更新cmdb
    类的方法一定以单据类型的小写进行命名，否则不能根据单据类型匹配对应的方法
    """

    def __init__(self, ticket_data: dict):
        """
        @param ticket_data : 单据信息
        """
        self.ticket_data = ticket_data
        self.role_machine_dict = {
            "broker": MachineType.BROKER.value,
            "zookeeper": MachineType.ZOOKEEPER.value,
        }
        self.role_instance_dict = {
            "broker": InstanceRole.BROKER.value,
            "zookeeper": InstanceRole.ZOOKEEPER.value,
        }
        self.role_port_dict = {
            "zookeeper": 2181,
            "broker": ticket_data.get("port", 0),
        }

    def __get_node_ips_by_role(self, role: str) -> list:
        if role not in self.ticket_data["nodes"]:
            return []
        return [node["ip"] for node in self.ticket_data["nodes"][role]]

    def __get_node_by_role(self, role: str) -> list:
        if role not in self.ticket_data["nodes"]:
            return []
        return self.ticket_data["nodes"][role]

    def __generate_machine(self) -> list:
        machines = []
        for role in self.role_machine_dict.keys():
            for node in self.__get_node_by_role(role):
                machine = {
                    "ip": node["ip"],
                    "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                    "machine_type": self.role_machine_dict[role],
                    "bk_cloud_id": node["bk_cloud_id"],
                }
                if self.ticket_data["ip_source"] == IpSource.RESOURCE_POOL:
                    role_spec = self.ticket_data["resource_spec"].get(role, {"id": 0})
                    machine.update(
                        {
                            "spec_id": role_spec["id"],
                            "spec_config": role_spec,
                        }
                    )
                machines.append(machine)
        return machines

    def __generate_storage_instance(self) -> list:
        instances = []
        for role in self.role_instance_dict.keys():
            for node in self.__get_node_by_role(role):
                instances.append(
                    {
                        "ip": node["ip"],
                        "port": self.role_port_dict[role],
                        "instance_role": self.role_instance_dict[role],
                        "bk_cloud_id": node["bk_cloud_id"],
                        "db_version": self.ticket_data.get("db_version", ""),
                    }
                )
        return instances

    def __generate_new(self) -> (list, list):
        machines = []
        instances = []
        if self.ticket_data["new_nodes"].get("zookeeper"):
            for node in self.ticket_data["new_nodes"]["zookeeper"]:
                machine = {
                    "ip": node["ip"],
                    "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                    "machine_type": "zookeeper",
                    "bk_cloud_id": node["bk_cloud_id"],
                }
                if self.ticket_data["ip_source"] == IpSource.RESOURCE_POOL:
                    role_spec = self.ticket_data["resource_spec"].get(KafkaRoleEnum.ZOOKEEPER.value, {"id": 0})
                    machine.update(
                        {
                            "spec_id": role_spec["id"],
                            "spec_config": role_spec,
                        }
                    )
                machines.append(machine)
                instances.append(
                    {
                        "ip": node["ip"],
                        "port": self.role_port_dict["zookeeper"],
                        "instance_role": "zookeeper",
                        "bk_cloud_id": node["bk_cloud_id"],
                    }
                )
        if self.ticket_data["new_nodes"].get("broker"):
            for node in self.ticket_data["new_nodes"]["broker"]:
                machine = {
                    "ip": node["ip"],
                    "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                    "machine_type": "broker",
                    "bk_cloud_id": node["bk_cloud_id"],
                }
                if self.ticket_data["ip_source"] == IpSource.RESOURCE_POOL:
                    role_spec = self.ticket_data["resource_spec"].get(KafkaRoleEnum.BROKER.value, {"id": 0})
                    machine.update(
                        {
                            "spec_id": role_spec["id"],
                            "spec_config": role_spec,
                        }
                    )
                machines.append(machine)
                instances.append(
                    {
                        "ip": node["ip"],
                        "port": self.role_port_dict["broker"],
                        "instance_role": "broker",
                        "bk_cloud_id": node["bk_cloud_id"],
                    }
                )
        return machines, instances

    def __generate_old_storage_instance(self) -> list:
        instances = []
        if self.ticket_data["old_nodes"].get("zookeeper"):
            for ip in [node["ip"] for node in self.ticket_data["old_nodes"]["zookeeper"]]:
                instances.append(
                    {
                        "ip": ip,
                        "port": self.role_port_dict["zookeeper"],
                        "instance_role": "zookeeper",
                    }
                )
        if self.ticket_data["old_nodes"].get("broker"):
            for ip in [node["ip"] for node in self.ticket_data["old_nodes"]["broker"]]:
                instances.append(
                    {
                        "ip": ip,
                        "port": self.role_port_dict["broker"],
                        "instance_role": "broker",
                    }
                )
        return instances

    def __get_new_broker_ips(self) -> list:
        if self.ticket_data["new_nodes"].get("broker"):
            return [node["ip"] for node in self.ticket_data["new_nodes"]["broker"]]
        else:
            return []

    def write(self) -> bool:
        function_name = self.ticket_data["ticket_type"].lower()
        if hasattr(self, function_name):
            return getattr(self, function_name)()
        else:
            logger.error(_("找不到单据类型需要变更的cmdb函数，请联系系统管理员"))
            return False

    def kafka_apply(self) -> bool:
        # 部署kafka集群，更新cmdb
        machines = self.__generate_machine()
        storage_instances = self.__generate_storage_instance()
        bk_cloud_id = machines[0]["bk_cloud_id"]
        bk_cloud_region = self.ticket_data.get("bk_cloud_region") or ""
        if not bk_cloud_region and self.ticket_data.get("city_code") == "default":
            # 兼容发版前已提交的旧随机地域单据（仅有 city_code="default"），保留 region="default" 语义
            bk_cloud_region = "default"
        cluster = {
            "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
            "name": self.ticket_data["cluster_name"],
            "alias": self.ticket_data["cluster_alias"],
            "immute_domain": self.ticket_data["domain"],
            "db_version": self.ticket_data["db_version"],
            "db_module_id": DEFAULT_DB_MODULE_ID,
            "storages": storage_instances,
            "creator": self.ticket_data["created_by"],
            "bk_cloud_id": bk_cloud_id,
            "disaster_tolerance_level": self.ticket_data["disaster_tolerance_level"],
            "tags": self.ticket_data.get("tags", []),
            "bk_cloud_region": bk_cloud_region,
            "cloud_zone_list": self.ticket_data.get("bk_cloud_zone_list") or [],
        }

        with atomic():
            # 兼容旧集群broker及zk混部的情况
            uniq_machines = []
            for machine in machines:
                if check_machines_duplicate(uniq_machines, machine["ip"]):
                    # 跳过IP重复的machine 实体
                    continue
                else:
                    uniq_machines.append(machine)

            # 绑定事务更新cmdb
            api.machine.create(
                bk_cloud_id=bk_cloud_id,
                machines=uniq_machines,
                creator=self.ticket_data["created_by"],
            )
            api.storage_instance.create(instances=storage_instances, creator=self.ticket_data["created_by"])
            new_cluster = api.cluster.kafka.create(**cluster)
            # 兼容 broker及zk 混部的场景, 分批插入实例到CC
            broker_storage_objs = list(new_cluster.storageinstance_set.filter(instance_role=InstanceRole.BROKER))
            # first add broker instance to cc
            cc_topo_operator = KafkaCCTopoOperator(new_cluster, self.ticket_data)
            cc_topo_operator.transfer_instances_to_cluster_module(broker_storage_objs)
            # 判断是否为混部的标记
            hybrid_tag = len(uniq_machines) != len(machines)
            # 若为混部，需要修改zk 实例对象的machineType，写入数据库
            if hybrid_tag:
                new_cluster.storageinstance_set.filter(instance_role=InstanceRole.ZOOKEEPER).update(
                    machine_type=MachineType.ZOOKEEPER.value
                )
            zk_storage_objs = list(new_cluster.storageinstance_set.filter(instance_role=InstanceRole.ZOOKEEPER))
            # is_increment=True 支持混部ZK的主机落在多个模块下
            cc_topo_operator.transfer_instances_to_cluster_module(instances=zk_storage_objs, is_increment=hybrid_tag)

        return True

    def kafka_scale_up(self) -> bool:
        # 扩容kafka集群，更新cmdb
        machines = self.__generate_machine()
        storage_instances = self.__generate_storage_instance()
        bk_cloud_id = machines[0]["bk_cloud_id"]
        cluster = Cluster.objects.get(id=self.ticket_data["cluster_id"])
        with atomic():
            # 绑定事务更新cmdb
            api.machine.create(
                bk_cloud_id=bk_cloud_id,
                machines=machines,
                creator=self.ticket_data["created_by"],
            )
            storage_objs = api.storage_instance.create(
                instances=storage_instances, creator=self.ticket_data["created_by"]
            )
            api.cluster.kafka.scale_up(cluster_id=self.ticket_data["cluster_id"], storages=storage_instances)
            KafkaCCTopoOperator(cluster, self.ticket_data).transfer_instances_to_cluster_module(storage_objs)

        return True

    def kafka_destroy(self) -> bool:
        api.cluster.kafka.destroy(self.ticket_data["cluster_id"])
        return True

    def kafka_disable(self) -> bool:
        api.cluster.kafka.disable(self.ticket_data["cluster_id"])
        return True

    def kafka_enable(self) -> bool:
        api.cluster.kafka.enable(self.ticket_data["cluster_id"])
        return True

    def kafka_shrink(self) -> bool:
        # 缩容kafka集群 更新cmdb
        storage_instances = self.__generate_storage_instance()
        with atomic():
            # 删除集群绑定关系
            api.cluster.kafka.shrink(
                cluster_id=self.ticket_data["cluster_id"],
                storages=storage_instances,
            )
        return True

    def kafka_replace(self) -> bool:
        # 替换kafka集群 更新cmdb
        new_machines, new_storage_instances = self.__generate_new()
        old_storage_instances = self.__generate_old_storage_instance()
        bk_cloud_id = new_machines[0]["bk_cloud_id"]
        cluster = Cluster.objects.get(id=self.ticket_data["cluster_id"])
        with atomic():
            # 绑定事务更新cmdb
            api.machine.create(
                bk_cloud_id=bk_cloud_id,
                machines=new_machines,
                creator=self.ticket_data["created_by"],
            )
            storage_objs = api.storage_instance.create(
                instances=new_storage_instances, creator=self.ticket_data["created_by"]
            )
            api.cluster.kafka.replace(
                cluster_id=self.ticket_data["cluster_id"],
                old_storages=old_storage_instances,
                new_storages=new_storage_instances,
            )
            KafkaCCTopoOperator(cluster, self.ticket_data).transfer_instances_to_cluster_module(storage_objs)
        return True

    def clear_machines(self):
        """
        清理机器信息
        """
        api.cluster.kafka.clear_machine(machines=self.ticket_data["clear_hosts"])


def check_machines_duplicate(machines: list, ip: str) -> bool:
    """
    判断ip是否存在于machines列表中，machines为machine_info_dict列表
    """
    machine_ips = [machine["ip"] for machine in machines]
    return ip in machine_ips
