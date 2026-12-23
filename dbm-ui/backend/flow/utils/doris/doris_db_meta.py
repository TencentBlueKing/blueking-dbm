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
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import RANDOM_REGION
from backend.flow.consts import DorisRoleEnum, LevelInfoEnum
from backend.flow.utils.doris.consts import DEFAULT_BE_WEB_PORT

logger = logging.getLogger("flow")


class DorisDBMeta(object):
    """
    根据单据信息和集群信息，更新cmdb
    类的方法一定以单据类型的小写进行命名，否则不能根据单据类型匹配对应的方法
    规定：
    Machine:
        access_layer:          storage
    StorageInstance:
        access_layer:          storage
        machine_type:          follower/observer/backend
        instance_role:         hot/cold/master/follower/observer
        instance_inner_role:   orphan
    """

    def __init__(self, ticket_data: dict):
        """
        @param ticket_data : 单据信息
        """
        self.ticket_data = ticket_data
        self.role_machine_dict = {
            DorisRoleEnum.HOT.value: MachineType.DORIS_BACKEND.value,
            DorisRoleEnum.COLD.value: MachineType.DORIS_BACKEND.value,
            DorisRoleEnum.WARM.value: MachineType.DORIS_BACKEND.value,
            DorisRoleEnum.FOLLOWER.value: MachineType.DORIS_FOLLOWER.value,
            DorisRoleEnum.OBSERVER.value: MachineType.DORIS_OBSERVER.value,
        }
        self.role_instance_dict = {
            DorisRoleEnum.HOT.value: InstanceRole.DORIS_BACKEND_HOT.value,
            DorisRoleEnum.COLD.value: InstanceRole.DORIS_BACKEND_COLD.value,
            DorisRoleEnum.WARM.value: InstanceRole.DORIS_BACKEND_WARM.value,
            DorisRoleEnum.FOLLOWER.value: InstanceRole.DORIS_FOLLOWER.value,
            DorisRoleEnum.OBSERVER.value: InstanceRole.DORIS_OBSERVER.value,
        }
        self.role_port_dict = {
            DorisRoleEnum.HOT.value: DEFAULT_BE_WEB_PORT,
            DorisRoleEnum.COLD.value: DEFAULT_BE_WEB_PORT,
            DorisRoleEnum.WARM.value: DEFAULT_BE_WEB_PORT,
            DorisRoleEnum.FOLLOWER.value: ticket_data.get("query_port", 0),
            DorisRoleEnum.OBSERVER.value: ticket_data.get("query_port", 0),
        }

    def __get_node_ips_by_role(self, role: str) -> list:
        if role not in self.ticket_data["nodes"]:
            return []
        return [node["ip"] for node in self.ticket_data["nodes"][role]]

    def __generate_machine(self) -> list:
        machines = []
        for role in self.role_machine_dict.keys():
            for ip in self.__get_node_ips_by_role(role):
                machine = {
                    "ip": ip,
                    "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                    "machine_type": self.role_machine_dict[role],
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
        for role, role_nodes in self.ticket_data["nodes"].items():
            for node in role_nodes:
                instances.append(
                    {
                        "ip": node["ip"],
                        "port": self.role_port_dict[role],
                        "instance_role": self.role_instance_dict[role],
                        "db_version": self.ticket_data.get("db_version", ""),
                    }
                )
        return instances

    def write(self) -> bool:
        function_name = self.ticket_data["ticket_type"].lower()
        if hasattr(self, function_name):
            return getattr(self, function_name)()

        logger.error(_("找不到单据类型需要变更的cmdb函数{}，请联系系统管理员").format(function_name))
        return False

    def doris_apply(self) -> bool:
        # 部署doris，更新cmdb
        machines = self.__generate_machine()
        storage_instances = self.__generate_storage_instance()
        bk_cloud_region = self.ticket_data.get("bk_cloud_region") or ""
        if not bk_cloud_region and self.ticket_data.get("city_code") == RANDOM_REGION:
            # 兼容发版前已提交的旧随机地域单据（仅有 city_code="default"），保留 region="default" 语义
            bk_cloud_region = RANDOM_REGION
        cluster = {
            "bk_cloud_id": self.ticket_data["bk_cloud_id"],
            "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
            "name": self.ticket_data["cluster_name"],
            "alias": self.ticket_data["cluster_alias"],
            "immute_domain": self.ticket_data["domain"],
            "db_module_id": int(LevelInfoEnum.TendataModuleDefault),
            "storages": storage_instances,
            "creator": self.ticket_data["created_by"],
            "major_version": self.ticket_data["db_version"],
            "tags": self.ticket_data.get("tags", []),
            "disaster_tolerance_level": self.ticket_data.get("disaster_tolerance_level") or "",
            "bk_cloud_region": bk_cloud_region,
            "cloud_zone_list": self.ticket_data.get("bk_cloud_zone_list") or [],
        }

        with atomic():
            # 绑定事务更新cmdb
            api.machine.create(
                bk_cloud_id=self.ticket_data["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            api.storage_instance.create(instances=storage_instances, creator=self.ticket_data["created_by"])
            api.cluster.doris.create(**cluster)

        return True

    def doris_scale_up(self) -> bool:
        machines = self.__generate_machine()
        storage_instances = self.__generate_storage_instance()

        with atomic():
            # 绑定事务更新cmdb
            api.machine.create(
                bk_cloud_id=self.ticket_data["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            api.storage_instance.create(instances=storage_instances, creator=self.ticket_data["created_by"])
            api.cluster.doris.scale_up(
                cluster_id=self.ticket_data["cluster_id"],
                storages=storage_instances,
            )
        return True

    def doris_destroy(self) -> bool:
        api.cluster.doris.destroy(self.ticket_data["cluster_id"])
        return True

    def doris_disable(self) -> bool:
        api.cluster.doris.disable(self.ticket_data["cluster_id"])
        return True

    def doris_enable(self) -> bool:
        api.cluster.doris.enable(self.ticket_data["cluster_id"])
        return True

    def doris_shrink(self) -> bool:
        storage_instances = self.__generate_storage_instance()
        api.cluster.doris.shrink(
            cluster_id=self.ticket_data["cluster_id"],
            storages=storage_instances,
        )
        return True

    def doris_upgrade(self) -> bool:
        cluster_id = self.ticket_data["cluster_id"]
        new_version = self.ticket_data["new_version"]
        logger.info("doris_upgrade meta start: cluster_id=%s, new_version=%s", cluster_id, new_version)
        api.cluster.doris.upgrade(
            cluster_id=cluster_id,
            new_major_version=new_version,
        )
        logger.info("doris_upgrade meta done: cluster_id=%s", cluster_id)
        return True

    def doris_replace(self) -> bool:
        """
        替换集群节点：先添加新节点，再删除旧节点
        ticket_data 中 new_nodes 和 old_nodes 分别存放新旧节点信息
        """
        origin_nodes = self.ticket_data.get("nodes", {})
        origin_ticket_type = self.ticket_data.get("ticket_type", "")

        new_nodes = self.ticket_data.get("new_nodes", {})
        old_nodes = self.ticket_data.get("old_nodes", {})

        has_new = any(new_nodes.get(role) for role in new_nodes)
        has_old = any(old_nodes.get(role) for role in old_nodes)

        if has_new:
            logger.info(
                "doris_replace: adding new nodes %s", {k: [n["ip"] for n in v] for k, v in new_nodes.items() if v}
            )
            self.ticket_data["nodes"] = new_nodes
            machines = self.__generate_machine()
            storage_instances = self.__generate_storage_instance()
            with atomic():
                api.machine.create(
                    bk_cloud_id=self.ticket_data["bk_cloud_id"],
                    machines=machines,
                    creator=self.ticket_data["created_by"],
                )
                api.storage_instance.create(instances=storage_instances, creator=self.ticket_data["created_by"])
                api.cluster.doris.scale_up(
                    cluster_id=self.ticket_data["cluster_id"],
                    storages=storage_instances,
                )
            logger.info("doris_replace: new nodes added successfully")

        if has_old:
            logger.info(
                "doris_replace: removing old nodes %s", {k: [n["ip"] for n in v] for k, v in old_nodes.items() if v}
            )
            self.ticket_data["nodes"] = old_nodes
            storage_instances = self.__generate_storage_instance()
            with atomic():
                api.cluster.doris.shrink(
                    cluster_id=self.ticket_data["cluster_id"],
                    storages=storage_instances,
                )
            logger.info("doris_replace: old nodes removed successfully")

        # 恢复原始值
        self.ticket_data["nodes"] = origin_nodes
        self.ticket_data["ticket_type"] = origin_ticket_type
        return True

    def clear_machines(self):
        """
        清理机器信息
        """
        api.cluster.doris.clear_machine(machines=self.ticket_data["clear_hosts"])
