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
import copy
import logging
from typing import Dict, List

from django.db.transaction import atomic

from backend.components import DBPrivManagerApi
from backend.components.mysql_partition.client import DBPartitionApi
from backend.configuration.constants import DBType
from backend.db_meta import api
from backend.db_meta.api.cluster.tendbha.handler import TenDBHAClusterHandler
from backend.db_meta.api.cluster.tendbsingle.handler import TenDBSingleClusterHandler
from backend.db_meta.enums import (
    ClusterEntryRole,
    ClusterEntryType,
    ClusterPhase,
    ClusterStatus,
    ClusterType,
    InstanceInnerRole,
    InstancePhase,
    InstanceRole,
    InstanceStatus,
    MachineType,
)
from backend.db_meta.enums.comm import TagType
from backend.db_meta.exceptions import ClusterNotExistException
from backend.db_meta.models import (
    Cluster,
    ClusterEntry,
    ClusterMonitorTopo,
    Machine,
    ProxyInstance,
    StorageInstance,
    StorageInstanceTuple,
    Tag,
)
from backend.db_meta.models.extra_process import ExtraProcessInstance
from backend.db_package.models import Package
from backend.db_services.mysql.dumper.models import DumperSubscribeConfig
from backend.flow.consts import MediumEnum, MySQLPrivComponent, UserName
from backend.flow.engine.bamboo.scene.common.get_real_version import get_mysql_real_version
from backend.flow.utils.cc_manage import CcManage
from backend.flow.utils.mysql.mysql_module_operate import MysqlCCTopoOperator

logger = logging.getLogger("flow")


class MySQLDBMeta(object):
    """
    根据单据信息和集群信息，更新cmdb
    类的方法一定以单据类型的小写进行命名，否则不能根据单据类型匹配对应的方法
    """

    def __init__(self, ticket_data: dict, cluster: dict):
        """
        @param ticket_data : 单据信息
        @param cluster: 集群信息
        """
        self.ticket_data = ticket_data
        self.cluster = cluster
        self.bk_biz_id = self.ticket_data["bk_biz_id"]

    def mysql_single_apply(self, builtin_cluster_tags=()) -> bool:
        """
        部署mysql单节点版集群，更新db-meta
        支持单台机器属于多个集群录入的场景
        """
        def_resource_spec = {"single": {"id": 0}}
        TenDBSingleClusterHandler.create(
            bk_biz_id=self.bk_biz_id,
            major_version=self.ticket_data["db_version"],
            ip=self.cluster["new_ip"],
            clusters=self.ticket_data["clusters"],
            db_module_id=self.ticket_data["module"],
            creator=self.ticket_data["created_by"],
            time_zone=self.cluster["time_zone_info"]["time_zone"],
            bk_cloud_id=int(self.ticket_data["bk_cloud_id"]),
            resource_spec=self.ticket_data.get("resource_spec", def_resource_spec),
            region=self.ticket_data["city"],
            zone_list=self.ticket_data.get("zone_list", []),
        )
        for tag_key in builtin_cluster_tags:
            builtin_tag = Tag.get_builtin_tag(key=tag_key, value=True, type=TagType.CLUSTER)[0]
            for cluster_info in self.ticket_data["clusters"]:
                cluster = Cluster.objects.get(bk_biz_id=self.bk_biz_id, immute_domain=cluster_info["master"])
                cluster.tags.add(builtin_tag)
        return True

    def mysql_ha_apply(self) -> bool:
        # 部署mysql主从版集群，更新cmdb
        def_resource_spec = {"backend": {"id": 0}, "proxy": {"id": 0}}
        cluster_ip_dict = {
            "new_master_ip": self.cluster["new_master_ip"],
            "new_slave_ip": self.cluster["new_slave_ip"],
            "new_proxy_1_ip": self.cluster["new_proxy_1_ip"],
            "new_proxy_2_ip": self.cluster["new_proxy_2_ip"],
        }

        kwargs = {
            "bk_biz_id": int(self.bk_biz_id),
            "db_module_id": int(self.ticket_data["module"]),
            "major_version": self.ticket_data["db_version"],
            "cluster_ip_dict": copy.deepcopy(cluster_ip_dict),
            "clusters": self.ticket_data["clusters"],
            "creator": self.ticket_data["created_by"],
            "time_zone": self.cluster["time_zone_info"]["time_zone"],
            "bk_cloud_id": int(self.ticket_data["bk_cloud_id"]),
            "resource_spec": self.ticket_data.get("resource_spec", def_resource_spec),
            "region": self.ticket_data["city"],
            "disaster_tolerance_level": self.ticket_data["disaster_tolerance_level"],
            "zone_list": self.ticket_data.get("zone_list", []),
        }
        TenDBHAClusterHandler.create(**kwargs)
        return True

    def mysql_single_destroy(self) -> bool:
        """
        下架mysql单节点版集群，删除元信息
        """
        try:
            handler = TenDBSingleClusterHandler(bk_biz_id=self.bk_biz_id, cluster_id=self.cluster["id"])
        except ClusterNotExistException:
            # decommission 采用「先提交 DB 短事务、后回收 CC」；若 CC 阶段失败导致节点重跑，
            # 此时集群在 DB 已不存在，仅当命中待补偿缓存并补跑完成时才返回 True，
            # 未命中则原样抛出，避免吞掉错误参数或在 Redis+CC 双故障时假成功。
            if api.cluster.tendbsingle.compensate_pending_cc_cleanup(
                bk_biz_id=self.bk_biz_id, cluster_id=self.cluster["id"]
            ):
                return True
            raise
        handler.decommission()
        return True

    def mysql_single_destroy_by_domain(self) -> bool:
        """
        下架mysql单节点版集群，删除元信息
        """
        try:
            cluster = Cluster.objects.get(immute_domain=self.cluster["domain"], bk_biz_id=self.cluster["bk_biz_id"])
        except Cluster.DoesNotExist:
            # 同 mysql_single_destroy：仅命中待补偿缓存并补跑完成时才返回 True，未命中原样抛出
            if api.cluster.tendbsingle.compensate_pending_cc_cleanup(
                bk_biz_id=self.cluster["bk_biz_id"], immute_domain=self.cluster["domain"]
            ):
                return True
            raise
        TenDBSingleClusterHandler(bk_biz_id=self.bk_biz_id, cluster_id=cluster.id).decommission()
        return True

    def mysql_ha_destroy(self) -> bool:
        """
        下架mysql主从版集群，删除元信息
        """
        TenDBHAClusterHandler(bk_biz_id=self.bk_biz_id, cluster_id=self.cluster["id"]).decommission()
        return True

    def mysql_proxy_add(
        self,
        new_proxies: List[Dict],
        proxy_ports: List[int],
        cluster_ids: List[int],
        target_proxy_pkg_id: int,
        template_proxy_ip: str = None,
        created_by: str = "admin",
    ) -> bool:
        """
        添加proxy节点，添加相关元信息
        @param new_proxies: 待加入的proxy机器信息，格式dict{"ip":xx, "bk_cloud_id":0 ...}
        @param proxy_ports: 机器添加的proxy端口列表
        @param cluster_ids: 哪些集群添加这些proxy实例
        @param target_proxy_pkg_id: proxy实例安装哪个版本id
        @param template_proxy_ip: 模板proxy机器ip， 替换单据专属
        @param created_by: 单据操作者
        """
        # 多proxy处理变成事务性：
        with atomic():
            for new_proxy in new_proxies:
                TenDBHAClusterHandler.mysql_proxy_add(
                    bk_biz_id=int(self.bk_biz_id),
                    bk_cloud_id=new_proxy["bk_cloud_id"],
                    proxy=new_proxy,
                    proxy_ports=proxy_ports,
                    cluster_ids=cluster_ids,
                    created_by=created_by,
                    template_proxy_ip=template_proxy_ip,
                    target_proxy_pkg_id=target_proxy_pkg_id,
                )
            return True

    @staticmethod
    def mysql_proxy_reduce(cluster_ids: List[int], origin_proxy_ip: str) -> bool:
        """
        删除proxy节点的，在cluster_ids对应集群的相关元信息
        @param cluster_ids: 需要删除proxy的相关集群ID列表
        @param origin_proxy_ip: 删除的proxy节点ip
        """

        TenDBHAClusterHandler.mysql_proxy_reduce(
            cluster_ids=cluster_ids,
            origin_proxy_ip=origin_proxy_ip,
        )
        return True

    def sync_tendbha_cluster_status(self, cluster_id: int) -> bool:
        """
        根据当前实例元数据重算 status_flag，并同步 Cluster.status（与 db_meta.signals.update_cluster_status 一致）。
        """
        cluster = Cluster.objects.get(id=cluster_id, bk_biz_id=int(self.bk_biz_id))
        if cluster.status == ClusterStatus.TEMPORARY.value:
            return True
        target_status = ClusterStatus.ABNORMAL.value if cluster.status_flag else ClusterStatus.NORMAL.value
        if cluster.status != target_status:
            cluster.status = target_status
            cluster.save(update_fields=["status"])
        return True

    def mysql_restore_slave_add_instance(self):
        """
        SLAVE 重建处理元数据步骤之一：添加新建实例信息到集群(定点回滚也用此)
        """
        mysql_pkg = Package.get_latest_package(
            version=self.ticket_data["db_version"], pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
        )
        machines = [
            {
                "ip": self.cluster["new_slave_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
            },
        ]
        storage_instances = []
        for storage_port in self.cluster["cluster_ports"]:
            storage_instances.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                }
            )
        cluster_list = []
        clusterid_list = []
        for one_cluster in self.cluster["clusters"]:
            cluster_list.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": int(one_cluster["mysql_port"]),
                    "cluster_id": one_cluster["cluster_id"],
                }
            )
            clusterid_list.append(one_cluster["cluster_id"])

        with atomic():
            api.machine.create(
                bk_cloud_id=self.cluster["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            storage_objs = api.storage_instance.create(
                instances=storage_instances,
                creator=self.ticket_data["created_by"],
                time_zone=self.cluster["time_zone"],
                status=InstanceStatus.RESTORING.value,
            )
            # 新建的实例处于游离态，关联到每个相对应的集群ID。
            api.cluster.tendbha.cluster_add_storage(cluster_list)
            # ip转移模块，ip底下关联的每个实例注册到服务(即可监控)

            MysqlCCTopoOperator(Cluster.objects.filter(id__in=clusterid_list)).transfer_instances_to_cluster_module(
                storage_objs
            )

        return True

    def mysql_add_slave_info(self):
        """
        SLAVE 重建处理元数据步骤之二: 数据同步完毕后，添加临时主从关系,(不注册域名)。仅添加从库的流程用此元数据修改函数
        """
        with atomic():
            api.cluster.tendbha.add_slave(
                cluster_id=self.cluster["cluster_id"], target_slave_ip=self.cluster["new_slave_ip"]
            )
            # 针对TendbSingle的恢复流程，全量数据恢复主从关系。
            if self.cluster.get("add_tuple_relation", True):
                api.cluster.tendbha.add_storage_tuple(
                    master_ip=self.cluster["master_ip"],
                    slave_ip=self.cluster["new_slave_ip"],
                    bk_cloud_id=self.cluster["bk_cloud_id"],
                    port_list=[self.cluster["master_port"]],
                )
            # 修改新slave实例状态: restoring->running
            slave_storage = StorageInstance.objects.get(
                machine__ip=self.cluster["new_slave_ip"],
                machine__bk_cloud_id=self.cluster["bk_cloud_id"],
                port=self.cluster["master_port"],
            )
            slave_storage.status = InstanceStatus.RUNNING.value
            if self.cluster.get("add_slave_only", False):
                slave_storage.phase = InstancePhase.ONLINE.value
            slave_storage.save()

    def mysql_restore_slave_change_cluster_info(self):
        """
        SLAVE 重建处理元数据步骤之三：切换实例，修改集群从节点域名指向新从节点
        """
        with atomic():
            api.cluster.tendbha.switch_slave(
                cluster_id=self.cluster["cluster_id"],
                target_slave_ip=self.cluster["new_slave_ip"],
                source_slave_ip=self.cluster["old_slave_ip"],
                slave_domain=self.cluster["slave_domain"],
            )

    def mysql_single_change_cluster_info(self):
        """
        TendbSingle 重建处理元数据步骤之三：切换实例，修改集群从节点域名指向新从节点
        """
        with atomic():
            api.cluster.tendbha.switch_single(
                cluster_id=self.cluster["cluster_id"],
                target_orphan_ip=self.cluster["new_orphan_ip"],
                source_orphan_ip=self.cluster["orphan_ip"],
                domains=self.cluster["domains"],
            )
            if self.cluster.get("add_tuple_relation", False):
                api.cluster.tendbha.storage_tuple.remove_storage_tuple(
                    master_ip=self.cluster["orphan_ip"],
                    slave_ip=self.cluster["new_orphan_ip"],
                    bk_cloud_id=self.cluster["bk_cloud_id"],
                    port_list=[self.cluster["orphan_port"]],
                )

    def mysql_restore_remove_old_slave(self):
        """
        SLAVE 重建处理元数据步骤之四：卸载实例，删除旧实例节点。删除完毕检查机器下是否存在实力，不存在则转移就ip到空闲模块
        卸载完毕才处理old_slave的元数据更合理
        """
        # 获取cluster_types_list
        cluster_types = (
            Cluster.objects.filter(id__in=self.cluster["cluster_ids"])
            .values_list("cluster_type", flat=True)
            .distinct()
        )
        cluster_types_list = list(cluster_types)
        with atomic():
            # 删除实例记录的主从关系
            api.cluster.tendbha.remove_storage_tuple(
                master_ip=self.cluster["master_ip"],
                slave_ip=self.cluster["old_slave_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["master_port"]],
            )
            # 删除实例与集群关联信息
            api.cluster.tendbha.remove_slave(
                cluster_id=self.cluster["cluster_id"], target_slave_ip=self.cluster["old_slave_ip"]
            )
            # 删除实例ID注册服。
            storage = StorageInstance.objects.get(
                machine__ip=self.cluster["old_slave_ip"], port=self.cluster["master_port"]
            )
            # 删除存储在密码服务的密码元信息
            DBPrivManagerApi.delete_password(
                {
                    "instances": [
                        {"ip": storage.machine.ip, "port": storage.port, "bk_cloud_id": storage.machine.bk_cloud_id}
                    ],
                    "users": [{"username": UserName.ADMIN.value, "component": MySQLPrivComponent.MYSQL.value}],
                }
            )
            for cluster_type in cluster_types_list:
                CcManage(self.bk_biz_id, cluster_type=cluster_type).delete_service_instance(
                    bk_instance_ids=[storage.bk_instance_id]
                )

            # 删除实例元数据信息
            api.storage_instance.delete(
                [
                    {
                        "ip": self.cluster["old_slave_ip"],
                        "port": self.cluster["master_port"],
                        "bk_cloud_id": self.cluster["bk_cloud_id"],
                    }
                ]
            )

        if not StorageInstance.objects.filter(machine__ip=self.cluster["old_slave_ip"]).exists():
            api.machine.delete([self.cluster["old_slave_ip"]], bk_cloud_id=self.cluster["bk_cloud_id"])

    def mysql_migrate_cluster_add_instance(self):
        """
        集群成对迁移之一：安装新节点，添加实例元数据，关联到集群，转移机器模块
        """
        mysql_pkg = Package.get_latest_package(
            version=self.ticket_data["db_version"], pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
        )

        machines = [
            {
                "ip": self.cluster["new_master_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
            },
            {
                "ip": self.cluster["new_slave_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
            },
        ]
        storage_instances = []
        for storage_port in self.cluster["cluster_ports"]:
            storage_instances.append(
                {
                    "ip": self.cluster["new_master_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.BACKEND_REPEATER.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                }
            )
            storage_instances.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                }
            )

        cluster_list = []
        clusterid_list = []
        for one_cluster in self.cluster["clusters"]:
            cluster_list.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": int(one_cluster["mysql_port"]),
                    "cluster_id": one_cluster["cluster_id"],
                }
            )
            cluster_list.append(
                {
                    "ip": self.cluster["new_master_ip"],
                    "port": int(one_cluster["mysql_port"]),
                    "cluster_id": one_cluster["cluster_id"],
                }
            )
            clusterid_list.append(one_cluster["cluster_id"])

        with atomic():
            api.machine.create(
                bk_cloud_id=self.cluster["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            storage_objs = api.storage_instance.create(
                instances=storage_instances,
                creator=self.ticket_data["created_by"],
                time_zone=self.cluster["time_zone"],
                status=InstanceStatus.RESTORING,
            )
            api.cluster.tendbha.cluster_add_storage(cluster_list)
            # 转移模块，实例ID注册服务

            clusters = Cluster.objects.filter(id__in=clusterid_list)
            MysqlCCTopoOperator(clusters).transfer_instances_to_cluster_module(storage_objs)

            api.cluster.tendbha.add_storage_tuple(
                master_ip=self.cluster["new_master_ip"],
                slave_ip=self.cluster["new_slave_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=self.cluster["cluster_ports"],
            )
        return True

    def mysql_ha_switch(self):
        """
        定义整机维度去切换后变更对应集群的元数据的方法
        变更内容：slave和master 角色对换、域名映射关系对换
        """
        slave_ip = self.cluster["slave_ip"]["ip"]
        master_ip = self.cluster["master_ip"]["ip"]

        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:

                cluster = Cluster.objects.get(id=cluster_id)
                cluster_storage_port = StorageInstance.objects.filter(cluster=cluster).all()[0].port
                slave_storage_objs = StorageInstance.objects.get(machine__ip=slave_ip, port=cluster_storage_port)
                master_storage_objs = StorageInstance.objects.get(machine__ip=master_ip, port=cluster_storage_port)
                other_slave_info = (
                    StorageInstance.objects.filter(cluster=cluster, instance_inner_role=InstanceInnerRole.SLAVE)
                    .exclude(machine__ip=slave_ip)
                    .all()
                )

                # 对换主从实例的角色信息
                slave_storage_objs.instance_role = InstanceRole.BACKEND_MASTER
                slave_storage_objs.instance_inner_role = InstanceInnerRole.MASTER
                slave_storage_objs.save()

                master_storage_objs.instance_role = InstanceRole.BACKEND_SLAVE
                master_storage_objs.instance_inner_role = InstanceInnerRole.SLAVE

                # 如果是主故障切换，旧master的状态设置为UNAVAILABLE
                if self.ticket_data.get("is_unavailable", False):
                    master_storage_objs.status = InstanceStatus.UNAVAILABLE

                master_storage_objs.save()

                # 修改db-meta主从的映射关系
                StorageInstanceTuple.objects.filter(ejector=master_storage_objs, receiver=slave_storage_objs).update(
                    ejector=slave_storage_objs, receiver=master_storage_objs
                )

                # 其他slave修复对应的映射关系
                if other_slave_info:
                    for other_slave in other_slave_info:
                        StorageInstanceTuple.objects.filter(receiver=other_slave).update(ejector=slave_storage_objs)

                # 更新集群从域名的最新映射关系
                slave_entry_list = slave_storage_objs.bind_entry.all()
                for slave_entry in slave_entry_list:
                    slave_entry.storageinstance_set.remove(slave_storage_objs)
                    slave_entry.storageinstance_set.add(master_storage_objs)

                # 更新集群的proxy-master 的最新映射关系
                proxy_list = master_storage_objs.proxyinstance_set.all()
                for proxy in proxy_list:
                    proxy.storageinstance.remove(master_storage_objs)
                    proxy.storageinstance.add(slave_storage_objs)

                cc_topo_operator = MysqlCCTopoOperator(cluster)
                cc_topo_operator.is_bk_module_created = True
                cc_topo_operator.transfer_instances_to_cluster_module(
                    instances=[master_storage_objs, slave_storage_objs],
                    is_increment=True,
                )

    def mysql_cluster_offline(self):
        """
        定义更新cluster集群的为offline 状态
        """
        cluster = Cluster.objects.get(id=self.cluster["id"])
        cluster.phase = ClusterPhase.OFFLINE
        cluster.save()
        # 修改分区配置为禁用状态 - offlinewithclu
        disable_partition_params = {
            "cluster_type": cluster.cluster_type,
            "operator": self.ticket_data["created_by"],
            "cluster_ids": [cluster.id],
        }
        try:
            DBPartitionApi.disable_partition_cluster_v2(params=disable_partition_params)
        except Exception as e:  # noqa
            logger.error(e)

    def mysql_cluster_online(self):
        """
        定义更新cluster集群的为online 状态
        """
        cluster = Cluster.objects.get(id=self.cluster["id"])
        cluster.phase = ClusterPhase.ONLINE
        cluster.save()
        # 修改分区配置为启用状态 - online
        disable_partition_params = {
            "cluster_type": cluster.cluster_type,
            "operator": self.ticket_data["created_by"],
            "cluster_ids": [cluster.id],
        }
        DBPartitionApi.enable_partition_cluster_v2(params=disable_partition_params)

    def mysql_migrate_cluster_switch_ro_slaves(self):
        """
        切换ro slaves
        """
        old_ro_slave_ip = self.cluster["old_ro_slave_ip"]
        new_ro_slave_ip = self.cluster["new_ro_slave_ip"]
        if self.cluster.get("cluster_ids"):
            for cluster_id in self.cluster["cluster_ids"]:
                api.cluster.tendbha.change_storage_cluster_entry(
                    cluster_id=cluster_id,
                    slave_ip=old_ro_slave_ip,
                    new_slave_ip=new_ro_slave_ip,
                )

    def mysql_migrate_cluster_switch_storage(self):
        """
        集群成对迁移之三：切换到新实例。修改集群对应的实例，
        """
        with atomic():
            # 先修改映射关系
            api.cluster.tendbha.change_proxy_storage_entry(
                cluster_id=self.cluster["cluster_id"],
                master_ip=self.cluster["old_master_ip"],
                new_master_ip=self.cluster["new_master_ip"],
            )
            api.cluster.tendbha.change_storage_cluster_entry(
                cluster_id=self.cluster["cluster_id"],
                slave_ip=self.cluster["old_slave_ip"],
                new_slave_ip=self.cluster["new_slave_ip"],
            )

            # 再移除旧节点
            api.cluster.tendbha.switch_storage(
                cluster_id=self.cluster["cluster_id"],
                target_storage_ip=self.cluster["new_master_ip"],
                origin_storage_ip=self.cluster["old_master_ip"],
                # 切换后从 REPEATER 转为 MASTER
                role=InstanceRole.BACKEND_MASTER.value,
            )
            api.cluster.tendbha.switch_storage(
                cluster_id=self.cluster["cluster_id"],
                target_storage_ip=self.cluster["new_slave_ip"],
                origin_storage_ip=self.cluster["old_slave_ip"],
            )
            # 去除同步关系链相关元数据
            api.cluster.tendbha.storage_tuple.remove_storage_tuple(
                master_ip=self.cluster["old_master_ip"],
                slave_ip=self.cluster["new_master_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["mysql_port"]],
            )
            # 修改所有原主节点映射的slave到新的主节点
            api.cluster.tendbha.storage_tuple.update_storage_tuple(
                master_ip=self.cluster["old_master_ip"],
                new_master_ip=self.cluster["new_master_ip"],
                exclude_ips=[self.cluster["old_master_ip"], self.cluster["old_slave_ip"]],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["mysql_port"]],
            )

    def mysql_migrate_cluster_add_tuple(self):
        """
        集群成对迁移之二：添加 实例主从对应关系
        """
        with atomic():
            api.cluster.tendbha.storage_tuple.add_storage_tuple(
                master_ip=self.cluster["old_master_ip"],
                slave_ip=self.cluster["new_master_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["master_port"]],
            )

    def mysql_rollback_remove_instance(self):
        """
        rollback_data之二： 定点恢复之卸载恢复实例修改元数据
        """
        with atomic():
            # 先解除集群关系再删除实例
            api.cluster.tendbha.cluster_remove_storage(
                cluster_id=self.cluster["cluster_id"], ip=self.cluster["rollback_ip"], port=self.cluster["master_port"]
            )
            api.storage_instance.delete(
                [
                    {
                        "bk_cloud_id": self.cluster["bk_cloud_id"],
                        "ip": self.cluster["rollback_ip"],
                        "port": self.cluster["master_port"],
                    }
                ]
            )
        if not StorageInstance.objects.filter(
            machine__bk_cloud_id=self.cluster["bk_cloud_id"], machine__ip=self.cluster["rollback_ip"]
        ).exists():
            api.machine.delete([self.cluster["rollback_ip"]], bk_cloud_id=self.cluster["bk_cloud_id"])

    def mysql_cluster_migrate_remote_instance(self):
        """
        成对迁移处理元数据步骤之四：卸载实例，删除旧实例节点。删除完毕检查机器下是否存在实例，不存在则转移就ip到空闲模块
        """
        # 获取cluster_types_list
        cluster_types = (
            Cluster.objects.filter(id__in=self.cluster["cluster_ids"])
            .values_list("cluster_type", flat=True)
            .distinct()
        )
        cluster_types_list = list(cluster_types)

        with atomic():
            # 删除实例记录的主从关系
            api.cluster.tendbha.remove_storage_tuple(
                master_ip=self.cluster["master_ip"],
                slave_ip=self.cluster["old_slave_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["backend_port"]],
            )
            # 删除实例ID注册服。
            storage = StorageInstance.objects.get(
                machine__ip=self.cluster["old_slave_ip"], port=self.cluster["backend_port"]
            )
            # 删除存储在密码服务的密码元信息
            DBPrivManagerApi.delete_password(
                {
                    "instances": [
                        {"ip": storage.machine.ip, "port": storage.port, "bk_cloud_id": storage.machine.bk_cloud_id}
                    ],
                    "users": [{"username": UserName.ADMIN.value, "component": MySQLPrivComponent.MYSQL.value}],
                }
            )

            storage = StorageInstance.objects.get(
                machine__ip=self.cluster["master_ip"], port=self.cluster["backend_port"]
            )
            # 删除存储在密码服务的密码元信息
            DBPrivManagerApi.delete_password(
                {
                    "instances": [
                        {"ip": storage.machine.ip, "port": storage.port, "bk_cloud_id": storage.machine.bk_cloud_id}
                    ],
                    "users": [{"username": UserName.ADMIN.value, "component": MySQLPrivComponent.MYSQL.value}],
                }
            )
            for cluster_type in cluster_types_list:
                cc_manage = CcManage(self.bk_biz_id, cluster_type=cluster_type)
                cc_manage.delete_service_instance(bk_instance_ids=[storage.bk_instance_id])
            # 删除实例元数据信息
            api.storage_instance.delete(
                [
                    {
                        "ip": self.cluster["old_slave_ip"],
                        "port": self.cluster["backend_port"],
                        "bk_cloud_id": self.cluster["bk_cloud_id"],
                    },
                    {
                        "ip": self.cluster["master_ip"],
                        "port": self.cluster["backend_port"],
                        "bk_cloud_id": self.cluster["bk_cloud_id"],
                    },
                ]
            )

        slave_qs = StorageInstance.objects.filter(
            machine__ip=self.cluster["old_slave_ip"], machine__bk_cloud_id=self.cluster["bk_cloud_id"]
        )
        if not slave_qs.exists():
            api.machine.delete([self.cluster["old_slave_ip"]], bk_cloud_id=self.cluster["bk_cloud_id"])

        if not StorageInstance.objects.filter(machine__ip=self.cluster["master_ip"]).exists():
            api.machine.delete([self.cluster["master_ip"]], bk_cloud_id=self.cluster["bk_cloud_id"])

    def add_tbinlogdumper(self):
        """
        添加TBinlogDumper实例
        """
        with atomic():
            new_dumper_instance_ids = TenDBHAClusterHandler(
                bk_biz_id=self.bk_biz_id, cluster_id=self.ticket_data["cluster_id"]
            ).add_tbinlogdumper(add_confs=self.ticket_data["add_confs"])

            # 将新增的dumper实例加入到dumper配置规则中
            dumper_config = DumperSubscribeConfig.objects.select_for_update().get(
                id=self.ticket_data["dumper_config_id"]
            )
            dumper_config.dumper_process_ids.extend(new_dumper_instance_ids)
            dumper_config.save(update_fields=["dumper_process_ids"])

    def reduce_tbinlogdumper(self):
        """
        减少TBinlogDumper实例
        """
        reduce_ids = self.ticket_data["reduce_ids"]
        with atomic():
            reduce_instances = ExtraProcessInstance.objects.filter(id__in=reduce_ids)
            # 删除服务实例
            for instance in reduce_instances:
                CcManage(bk_biz_id=instance.bk_biz_id, cluster_type=ClusterType.TenDBHA.value).delete_service_instance(
                    bk_instance_ids=[instance.bk_instance_id]
                )

            # 删除元信息
            reduce_instances.delete()

            # 将删除的dumper process id从配置中剔除掉
            dumper_config = DumperSubscribeConfig.objects.select_for_update().get(
                dumper_process_ids__contains=reduce_ids
            )
            dumper_config.dumper_process_ids = list(set(dumper_config.dumper_process_ids) - set(reduce_ids))
            dumper_config.save(update_fields=["dumper_process_ids"])

    def switch_tbinlogdumper(self):
        """
        迁移TBinlogDumper 实例
        """
        TenDBHAClusterHandler(
            bk_biz_id=self.bk_biz_id, cluster_id=self.ticket_data["cluster_id"]
        ).switch_tbinlogdumper_for_cluster(switch_ids=self.cluster["switch_ids"])

    def disable_tbinlogdumper(self):
        """
        禁用TBinlogDumper实例
        """
        ExtraProcessInstance.objects.filter(id__in=self.ticket_data["disable_ids"]).update(
            phase=ClusterPhase.OFFLINE.value
        )

    def enable_tbinlogdumper(self):
        """
        启动TBinlogDumper实例
        """
        ExtraProcessInstance.objects.filter(id__in=self.ticket_data["enable_ids"]).update(
            phase=ClusterPhase.ONLINE.value
        )

    def slave_recover_add_instance(self):
        # tendb ha从节点重建
        # if "resource_spec" in self.ticket_data:
        resource_spec = self.ticket_data.get("resource_spec", {}).get("new_slave", {})
        # else:
        #     cluster = Cluster.objects.get(id=self.cluster["cluster_ids"][0])
        #     resource_spec = (
        #         cluster.storageinstance_set.filter(instance_inner_role=InstanceInnerRole.MASTER.value)
        #         .first()
        #         .machine.spec_config
        #     )
        machines = [
            {
                "ip": self.cluster["install_ip"],
                "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                "machine_type": MachineType.BACKEND.value,
                "spec_config": resource_spec,
                "spec_id": resource_spec.get("id", 0),
            }
        ]
        storage_instances = []
        clusters = []
        for cluster_id in self.cluster["cluster_ids"]:
            cluster = Cluster.objects.get(id=cluster_id)
            port = cluster.storageinstance_set.get(instance_inner_role=InstanceInnerRole.MASTER.value).port
            storage_instances.append(
                {
                    "ip": self.cluster["install_ip"],
                    "port": int(port),
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(self.cluster["package"]),  # 存储真正的版本号信息
                    "phase": InstancePhase.TRANS_STAGE.value,
                }
            )
            clusters.append(
                {
                    "ip": self.cluster["install_ip"],
                    "port": int(port),
                    "cluster_id": cluster_id,
                }
            )
        with atomic():
            api.machine.create(
                machines=machines,
                bk_cloud_id=int(self.ticket_data["bk_cloud_id"]),
                creator=self.ticket_data["created_by"],
            )
            machine_objs = Machine.objects.filter(
                bk_cloud_id=self.ticket_data["bk_cloud_id"], ip=self.cluster["install_ip"]
            )
            machine_objs.update(db_module_id=self.ticket_data["db_module_id"])
            storage_objs = api.storage_instance.create(
                instances=storage_instances,
                creator=self.ticket_data["created_by"],
                time_zone=self.ticket_data["time_zone"],
                status=InstanceStatus.RESTORING.value,
            )
            # 新建的实例处于游离态，关联到每个相对应的集群ID。
            api.cluster.tendbha.cluster_add_storage(clusters)
            # ip转移模块，ip底下关联的每个实例注册到服务(即可监控)
            MysqlCCTopoOperator(
                Cluster.objects.filter(id__in=self.cluster["cluster_ids"])
            ).transfer_instances_to_cluster_module(storage_objs)

    def slave_recover_del_instance(self):
        """
        实例卸载完毕修改元数据 废弃
        """

        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:
                cluster = Cluster.objects.get(id=cluster_id)
                master = cluster.main_storage_instances()[0]
                old_slave = StorageInstance.objects.get(
                    machine__ip=self.cluster["uninstall_ip"],
                    port=master.port,
                    machine__bk_cloud_id=cluster.bk_cloud_id,
                )
                api.cluster.tendbha.remove_storage_tuple(
                    master_ip=master.machine.ip,
                    slave_ip=old_slave.machine.ip,
                    bk_cloud_id=cluster.bk_cloud_id,
                    port_list=[master.port],
                )
                api.cluster.tendbha.remove_slave(cluster_id=cluster.id, target_slave_ip=old_slave.machine.ip)
                CcManage(cluster.bk_biz_id, cluster_type=cluster.cluster_type).delete_service_instance(
                    bk_instance_ids=[old_slave.bk_instance_id]
                )
                # 删除实例元数据信息
                api.storage_instance.delete(
                    [
                        {
                            "ip": old_slave.machine.ip,
                            "port": old_slave.port,
                            "bk_cloud_id": cluster.bk_cloud_id,
                        }
                    ]
                )
            if not StorageInstance.objects.filter(
                machine__ip=self.cluster["uninstall_ip"], machine__bk_cloud_id=cluster.bk_cloud_id
            ).exists():
                api.machine.delete(machines=[self.cluster["uninstall_ip"]], bk_cloud_id=cluster.bk_cloud_id)

    def ro_slave_recover_del_instance(self):
        """
        ro slave 实例卸载完毕修改元数据
        """

        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:
                cluster = Cluster.objects.get(id=cluster_id)
                master = cluster.main_storage_instances()[0]
                ro_slave_ip = self.cluster["uninstall_ip"]
                old_slave = cluster.storageinstance_set.get(machine__ip=ro_slave_ip, port=master.port)
                api.cluster.tendbha.remove_storage_tuple(
                    master_ip=master.machine.ip,
                    slave_ip=old_slave.machine.ip,
                    bk_cloud_id=cluster.bk_cloud_id,
                    port_list=[master.port],
                )
                api.cluster.tendbha.remove_slave(cluster_id=cluster.id, target_slave_ip=old_slave.machine.ip)
                CcManage(cluster.bk_biz_id, cluster_type=cluster.cluster_type).delete_service_instance(
                    bk_instance_ids=[old_slave.bk_instance_id]
                )
                # 删除实例元数据信息
                api.storage_instance.delete(
                    [
                        {
                            "ip": old_slave.machine.ip,
                            "port": old_slave.port,
                            "bk_cloud_id": cluster.bk_cloud_id,
                        }
                    ]
                )
            if not StorageInstance.objects.filter(
                machine__ip=ro_slave_ip, machine__bk_cloud_id=cluster.bk_cloud_id
            ).exists():
                api.machine.delete(machines=[ro_slave_ip], bk_cloud_id=cluster.bk_cloud_id)
            # 删除cluster entry
            for ce in ClusterEntry.objects.filter(storageinstance__machine__ip=ro_slave_ip).all():
                ce.delete(keep_parents=True)

    def update_upgrade_slaves_dbmodule(self):
        """
        更新升级后slave的db moudule id
        """
        with atomic():
            new_slave_ip = self.cluster["new_slave_ip"]
            db_module_id = self.cluster["db_module_id"]
            Machine.objects.filter(ip=new_slave_ip).update(db_module_id=db_module_id)
            StorageInstance.objects.filter(machine__ip=new_slave_ip).update(db_module_id=db_module_id)

    def dissolve_master_slave_relationship(self):
        """
        解绑主从关系
        """
        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:
                cluster = Cluster.objects.get(id=cluster_id)
                master = cluster.main_storage_instances()[0]
                old_slave = cluster.storageinstance_set.get(machine__ip=self.cluster["old_slave_ip"], port=master.port)
                api.cluster.tendbha.remove_storage_tuple(
                    master_ip=master.machine.ip,
                    slave_ip=old_slave.machine.ip,
                    bk_cloud_id=cluster.bk_cloud_id,
                    port_list=[master.port],
                )
                api.cluster.tendbha.remove_slave(cluster_id=cluster.id, target_slave_ip=old_slave.machine.ip)

    def del_cluster_old_machine_meta(self):
        """
        删除旧从节点的元数据
        """
        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:
                cluster = Cluster.objects.get(id=cluster_id)
                master = cluster.main_storage_instances()[0]
                instance = StorageInstance.objects.get(machine__ip=self.cluster["uninstall_ip"], port=master.port)
                # 删除服务实例
                CcManage(cluster.bk_biz_id, cluster_type=cluster.cluster_type).delete_service_instance(
                    bk_instance_ids=[instance.bk_instance_id]
                )
                # 删除实例元数据信息
                api.storage_instance.delete(
                    [
                        {
                            "ip": instance.machine.ip,
                            "port": instance.port,
                            "bk_cloud_id": cluster.bk_cloud_id,
                        }
                    ]
                )
                if not StorageInstance.objects.filter(
                    machine__ip=self.cluster["uninstall_ip"], machine__bk_cloud_id=cluster.bk_cloud_id
                ).exists():
                    api.machine.delete(machines=[self.cluster["uninstall_ip"]], bk_cloud_id=cluster.bk_cloud_id)

    def tendb_modify_storage_status(self):
        storage = StorageInstance.objects.get(id=self.cluster["storage_id"])
        storage.status = self.cluster["storage_status"]
        storage.phase = self.cluster["phase"]
        storage.save()

        # 针对tendbHa主从切换后的is standby slave节点直接原地重建，修复域名的映射关系
        cluster_id = self.cluster.get("cluster_id", None)
        if cluster_id is not None:
            cluster = Cluster.objects.get(id=cluster_id)
            if cluster.cluster_type == ClusterType.TenDBHA.value and storage.is_stand_by:
                master_storage = cluster.storageinstance_set.get(instance_inner_role=InstanceInnerRole.MASTER.value)
                for be in master_storage.bind_entry.filter(
                    cluster_entry_type=ClusterEntryType.DNS.value, role=ClusterEntryRole.SLAVE_ENTRY.value
                ):
                    be.storageinstance_set.remove(master_storage)
                    be.storageinstance_set.add(storage)
                    be.save()

    def migrate_cluster_add_instance(self):
        """
        集群成对迁移之一：安装新节点，添加实例元数据，关联到集群，转移机器模块
        """
        mysql_pkg = Package.get_latest_package(
            version=self.ticket_data["db_version"], pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
        )
        # if "resource_spec" in self.ticket_data:
        resource_spec_master = self.ticket_data.get("resource_spec", {}).get("master", {})
        resource_spec_slave = self.ticket_data.get("resource_spec", {}).get("slave", {})
        # else:
        #     cluster = Cluster.objects.get(id=self.cluster["cluster_ids"][0])
        #     resource_spec_master = (
        #         cluster.storageinstance_set.filter(instance_inner_role=InstanceInnerRole.MASTER.value)
        #         .first()
        #         .machine.spec_config
        #     )
        #     resource_spec_slave = resource_spec_master

        machines = [
            {
                "ip": self.cluster["new_master_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
                "spec_config": resource_spec_master,
                "spec_id": resource_spec_master.get("id", 0),
            },
            {
                "ip": self.cluster["new_slave_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
                "spec_config": resource_spec_slave,
                "spec_id": resource_spec_slave.get("id", 0),
            },
        ]
        storage_instances = []
        for storage_port in self.cluster["cluster_ports"]:
            storage_instances.append(
                {
                    "ip": self.cluster["new_master_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.BACKEND_REPEATER.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                    "phase": InstancePhase.TRANS_STAGE.value,
                }
            )
            storage_instances.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                    "phase": InstancePhase.TRANS_STAGE.value,
                }
            )

        cluster_list = []
        clusterid_list = []
        for cluster_id in self.ticket_data["cluster_ids"]:
            cluster_model = Cluster.objects.get(id=cluster_id)
            master = cluster_model.storageinstance_set.get(instance_inner_role=InstanceInnerRole.MASTER.value)
            cluster_list.append(
                {
                    "ip": self.cluster["new_slave_ip"],
                    "port": master.port,
                    "cluster_id": cluster_model.id,
                }
            )
            cluster_list.append(
                {
                    "ip": self.cluster["new_master_ip"],
                    "port": master.port,
                    "cluster_id": cluster_model.id,
                }
            )
            clusterid_list.append(cluster_model.id)
        with atomic():
            api.machine.create(
                bk_cloud_id=self.ticket_data["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            machines_objs = Machine.objects.filter(
                bk_cloud_id=self.ticket_data["bk_cloud_id"],
                ip__in=[self.cluster["new_slave_ip"], self.cluster["new_master_ip"]],
            )
            machines_objs.update(db_module_id=self.ticket_data["db_module_id"])
            storage_objs = api.storage_instance.create(
                instances=storage_instances,
                creator=self.ticket_data["created_by"],
                time_zone=self.ticket_data["time_zone"],
                status=InstanceStatus.RESTORING,
            )
            api.cluster.tendbha.cluster_add_storage(cluster_list)
            # 转移模块，实例ID注册服务
            clusters = Cluster.objects.filter(id__in=clusterid_list)
            MysqlCCTopoOperator(clusters).transfer_instances_to_cluster_module(storage_objs)

            api.cluster.tendbha.add_storage_tuple(
                master_ip=self.cluster["new_master_ip"],
                slave_ip=self.cluster["new_slave_ip"],
                bk_cloud_id=self.ticket_data["bk_cloud_id"],
                port_list=self.cluster["cluster_ports"],
            )
        return True

    def migrate_single_add_instance(self):
        """
        logdb成对迁移：安装新节点，添加实例元数据，关联到集群，转移机器模块
        """
        mysql_pkg = Package.get_latest_package(
            version=self.ticket_data["db_version"], pkg_type=MediumEnum.MySQL, db_type=DBType.MySQL
        )

        machines = [
            {
                "ip": self.cluster["new_orphan_ip"],
                "bk_biz_id": int(self.bk_biz_id),
                "machine_type": MachineType.SINGLE.value,
                "spec_config": self.cluster["spec_config"],
                "spec_id": self.cluster["spec_id"],
            },
        ]
        storage_instances = []
        for storage_port in self.cluster["cluster_ports"]:
            storage_instances.append(
                {
                    "ip": self.cluster["new_orphan_ip"],
                    "port": int(storage_port),
                    "instance_role": InstanceRole.ORPHAN.value,
                    "is_stand_by": False,  # 添加新建
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                    "phase": InstancePhase.TRANS_STAGE.value,
                }
            )

        cluster_list = []
        clusterid_list = []
        for cluster_id in self.ticket_data["cluster_ids"]:
            cluster_model = Cluster.objects.get(id=cluster_id)
            master = cluster_model.storageinstance_set.get(instance_inner_role=InstanceInnerRole.ORPHAN.value)
            cluster_list.append(
                {
                    "ip": self.cluster["new_orphan_ip"],
                    "port": master.port,
                    "cluster_id": cluster_model.id,
                }
            )
            clusterid_list.append(cluster_model.id)
        with atomic():
            api.machine.create(
                bk_cloud_id=self.ticket_data["bk_cloud_id"], machines=machines, creator=self.ticket_data["created_by"]
            )
            machines_objs = Machine.objects.filter(
                bk_cloud_id=self.ticket_data["bk_cloud_id"],
                ip__in=[self.cluster["new_orphan_ip"]],
            )
            machines_objs.update(db_module_id=self.ticket_data["db_module_id"])
            storage_objs = api.storage_instance.create(
                instances=storage_instances,
                creator=self.ticket_data["created_by"],
                time_zone=self.ticket_data["time_zone"],
                status=InstanceStatus.RESTORING,
            )
            api.cluster.tendbha.cluster_add_storage(cluster_list)
            # 转移模块，实例ID注册服务
            clusters = Cluster.objects.filter(id__in=clusterid_list)
            MysqlCCTopoOperator(clusters).transfer_instances_to_cluster_module(storage_objs)
        return True

    def migrate_cluster_add_tuple(self):
        """
        添加主从关系链
        """
        with atomic():
            api.cluster.tendbha.storage_tuple.add_storage_tuple(
                master_ip=self.cluster["master_ip"],
                slave_ip=self.cluster["new_master_ip"],
                bk_cloud_id=self.cluster["bk_cloud_id"],
                port_list=[self.cluster["master_port"]],
            )
            # 数据恢复完毕,修改新实例为running状态
            new_master_storage = StorageInstance.objects.get(
                machine__ip=self.cluster["new_master_ip"],
                port=self.cluster["new_master_port"],
                machine__bk_cloud_id=self.cluster["bk_cloud_id"],
            )
            new_master_storage.status = InstanceStatus.RUNNING.value
            new_master_storage.save()
            new_slave_storage = StorageInstance.objects.get(
                machine__ip=self.cluster["new_slave_ip"],
                port=self.cluster["new_slave_port"],
                machine__bk_cloud_id=self.cluster["bk_cloud_id"],
            )
            new_slave_storage.status = InstanceStatus.RUNNING.value
            new_slave_storage.save()

    def uninstall_instance(self):
        """
        实例卸载完毕修改元数据
        """
        with atomic():
            for port in self.cluster["ports"]:
                storage = StorageInstance.objects.get(
                    machine__ip=self.cluster["uninstall_ip"],
                    machine__bk_cloud_id=self.cluster["bk_cloud_id"],
                    port=port,
                )
                cc_manage = CcManage(storage.bk_biz_id, cluster_type=storage.cluster_type)
                cc_manage.delete_service_instance(bk_instance_ids=[storage.bk_instance_id])
                storage.delete()

            if not StorageInstance.objects.filter(
                machine__ip=storage.machine.ip, machine__bk_cloud_id=storage.machine.bk_cloud_id
            ).exists():
                api.machine.delete(machines=[storage.machine.ip], bk_cloud_id=storage.machine.bk_cloud_id)

    def update_proxy_instance_version(self):
        """
        升级后更新proxy版本信息
        """
        with atomic():
            if self.cluster.get("port"):
                ProxyInstance.objects.filter(
                    machine__ip=self.cluster["proxy_ip"],
                    port=self.cluster["port"],
                ).update(version=self.cluster["version"])
            else:
                ProxyInstance.objects.filter(
                    machine__ip=self.cluster["proxy_ip"],
                ).update(version=self.cluster["version"])

    def update_proxy_instance_status(self):
        """
        更新proxy状态
        """
        with atomic():
            if self.cluster.get("port"):
                ProxyInstance.objects.filter(
                    machine__ip=self.cluster["proxy_ip"],
                    port=self.cluster["port"],
                ).update(phase=self.cluster["phase"], status=self.cluster["status"])
            else:
                ProxyInstance.objects.filter(
                    machine__ip=self.cluster["proxy_ip"],
                ).update(phase=self.cluster["phase"], status=self.cluster["status"])

    def update_mysql_instance_version(self):
        """
        升级后更新mysql版本信息
        """
        with atomic():
            StorageInstance.objects.filter(
                machine__ip=self.cluster["ip"],
            ).update(version=self.cluster["version"])

    def update_machine_system_info(self):
        """
        更新machine system info
        """
        machines = []
        if self.cluster.get("system_info"):
            system_info = self.cluster.get("system_info")
            for ip in self.cluster["ip_list"]:
                machines.append({"ip": ip, "system_info": system_info[ip]})
        if machines:
            api.machine.update_system_info(bk_cloud_id=self.cluster["bk_cloud_id"], machines=machines)

    def update_cluster_module(self):
        """
        更新主机模块ID
        """
        new_module_id = self.cluster.get("new_module_id")
        major_version = self.cluster.get("major_version")
        with atomic():
            for cluster_id in self.cluster["cluster_ids"]:
                if major_version:
                    Cluster.objects.filter(id=cluster_id).update(
                        db_module_id=new_module_id, major_version=major_version
                    )
                else:
                    Cluster.objects.filter(id=cluster_id).update(db_module_id=new_module_id)

    def clear_machines(self):
        """
        清理机器信息
        """
        api.machine.clear_info_for_machine(machines=self.ticket_data["clear_hosts"])

    def mysql_single_destroy_for_revoke(self) -> bool:
        """
        mysql单节点版集群终止后，删除相关的集群原信息
        """
        try:
            cluster = Cluster.objects.get(immute_domain=self.cluster["domain"], bk_biz_id=self.cluster["bk_biz_id"])
        except Cluster.DoesNotExist:
            # 若撤回清理中 DB 已删但 CC 失败，重跑时一并补偿未完成的 CC 清理
            logger.info(f"the cluster [{self.cluster['domain']}] is not exist")
            api.cluster.tendbsingle.compensate_pending_cc_cleanup(
                bk_biz_id=self.cluster["bk_biz_id"], immute_domain=self.cluster["domain"]
            )
            return True

        TenDBSingleClusterHandler(bk_biz_id=self.bk_biz_id, cluster_id=cluster.id).decommission()
        return True

    def mysql_ha_destroy_for_revoke(self) -> bool:
        """
        mysql主从版集群终止后，删除相关的集群原信息
        """
        try:
            cluster = Cluster.objects.get(immute_domain=self.cluster["domain"], bk_biz_id=self.cluster["bk_biz_id"])
        except Cluster.DoesNotExist:
            logger.info(f"the cluster [{self.cluster['domain']}] is not exist")
            return True

        TenDBHAClusterHandler(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id).decommission()
        return True

    def tendb_exchange_domain(self):
        """
        交换主从域名
        """
        with atomic():
            src_cluster = Cluster.objects.get(id=self.cluster["source_cluster_id"])
            dst_cluster = Cluster.objects.get(id=self.cluster["destination_cluster_id"])
            source_master_entry = ClusterEntry.objects.get(id=self.cluster["source_master_entry_id"])
            destination_master_entry = ClusterEntry.objects.get(id=self.cluster["destination_master_entry_id"])

            src_master_domain = self.cluster["source_master_domain"]
            dst_master_domain = self.cluster["destination_master_domain"]

            # Cluster.name 没有唯一键约束，直接互换
            src_cluster.name = self.cluster["destination_cluster_name"]
            dst_cluster.name = self.cluster["source_cluster_name"]

            # destination_cluster_name = dst_cluster.name
            # source_cluster_name = src_cluster.name
            # src_cluster.name = destination_cluster_name
            # dst_cluster.name = source_cluster_name

            src_cluster.save(update_fields=["name"])
            dst_cluster.save(update_fields=["name"])

            # Cluster.immute_domain 三步交换，避免唯一键 1062 冲突
            tmp_src_domain = "__tmp_exchange_{}__{}".format(src_cluster.id, src_master_domain)
            src_cluster.immute_domain = tmp_src_domain
            src_cluster.save(update_fields=["immute_domain"])

            dst_cluster.immute_domain = src_master_domain
            dst_cluster.save(update_fields=["immute_domain"])

            src_cluster.immute_domain = dst_master_domain
            src_cluster.save(update_fields=["immute_domain"])

            # ClusterEntry(master).entry 三步交换，避免 unique_together(cluster_entry_type, entry) 1062 冲突
            tmp_src_master_entry = "__tmp_exchange_entry_{}".format(source_master_entry.id)
            source_master_entry.entry = tmp_src_master_entry
            source_master_entry.save(update_fields=["entry"])

            destination_master_entry.entry = src_master_domain
            destination_master_entry.save(update_fields=["entry"])

            source_master_entry.entry = dst_master_domain
            source_master_entry.save(update_fields=["entry"])

            if (
                src_cluster.cluster_type == ClusterType.TenDBCluster.value
                or src_cluster.cluster_type == ClusterType.TenDBHA.value
            ):
                # TenDBHA 一定有从库域名 TenDBCluster 不一定有从库域名
                src_slave_entry_id = self.cluster["source_slave_entry_id"]
                dst_slave_entry_id = self.cluster["destination_slave_entry_id"]
                src_slave_domain = self.cluster.get("source_slave_domain")
                dst_slave_domain = self.cluster.get("destination_slave_domain")

                if src_slave_entry_id > 0 and dst_slave_entry_id > 0:
                    # 两边都有从库域名，三步交换避免唯一键冲突
                    source_slave_entry = ClusterEntry.objects.get(id=src_slave_entry_id)
                    destination_slave_entry = ClusterEntry.objects.get(id=dst_slave_entry_id)

                    tmp_src_slave_entry = "__tmp_exchange_slave_entry_{}".format(source_slave_entry.id)
                    source_slave_entry.entry = tmp_src_slave_entry
                    source_slave_entry.save(update_fields=["entry"])

                    destination_slave_entry.entry = src_slave_domain
                    destination_slave_entry.save(update_fields=["entry"])

                    source_slave_entry.entry = dst_slave_domain
                    source_slave_entry.save(update_fields=["entry"])
                elif src_slave_entry_id > 0:
                    # 只有源侧有，直接改成目标侧的从库域名（无冲突）
                    source_slave_entry = ClusterEntry.objects.get(id=src_slave_entry_id)
                    source_slave_entry.entry = dst_slave_domain
                    source_slave_entry.save(update_fields=["entry"])
                elif dst_slave_entry_id > 0:
                    # 只有目标侧有，直接改成源侧的从库域名（无冲突）
                    destination_slave_entry = ClusterEntry.objects.get(id=dst_slave_entry_id)
                    destination_slave_entry.entry = src_slave_domain
                    destination_slave_entry.save(update_fields=["entry"])
            return True

    def tendb_exchange_add_cc(self):
        # 移除集群底下的实存储实例和proxy代理层cc模块
        src_cluster = Cluster.objects.get(id=self.cluster["source_cluster_id"])
        dst_cluster = Cluster.objects.get(id=self.cluster["destination_cluster_id"])
        with atomic():
            ClusterMonitorTopo.objects.filter(cluster_id__in=[src_cluster.id, dst_cluster.id]).delete()
        src_storages = src_cluster.storageinstance_set.all()
        src_cc_topo_operator = MysqlCCTopoOperator(src_cluster)
        src_cc_topo_operator.transfer_instances_to_cluster_module(src_storages, is_increment=True)

        dst_storages = dst_cluster.storageinstance_set.all()
        dst_cc_topo_operator = MysqlCCTopoOperator(dst_cluster)
        dst_cc_topo_operator.transfer_instances_to_cluster_module(dst_storages, is_increment=True)

        if (
            src_cluster.cluster_type == ClusterType.TenDBCluster.value
            or src_cluster.cluster_type == ClusterType.TenDBHA.value
        ):
            src_proxys = src_cluster.proxyinstance_set.all()
            src_cc_topo_operator.transfer_instances_to_cluster_module(src_proxys, is_increment=True)
        if (
            dst_cluster.cluster_type == ClusterType.TenDBCluster.value
            or dst_cluster.cluster_type == ClusterType.TenDBHA.value
        ):
            dst_proxys = dst_cluster.proxyinstance_set.all()
            dst_cc_topo_operator.transfer_instances_to_cluster_module(dst_proxys, is_increment=True)

        return True

    def tendb_exchange_clb(self):
        with atomic():
            src_cluster = Cluster.objects.get(id=self.cluster["source_cluster_id"])
            dst_cluster = Cluster.objects.get(id=self.cluster["destination_cluster_id"])
            entry_filter = dict(
                cluster_entry_type__in=[ClusterEntryType.CLB.value, ClusterEntryType.CLBDNS.value],
                role__in=(ClusterEntryRole.MASTER_ENTRY.value, ClusterEntryRole.SLAVE_ENTRY.value),
            )
            # 先冻结两侧要交换的 entry id 列表，避免两次 update 的 WHERE 条件互相命中导致 swap 失效
            src_entry_ids = list(
                ClusterEntry.objects.filter(cluster_id=src_cluster.id, **entry_filter).values_list("id", flat=True)
            )
            dst_entry_ids = list(
                ClusterEntry.objects.filter(cluster_id=dst_cluster.id, **entry_filter).values_list("id", flat=True)
            )
            ClusterEntry.objects.filter(id__in=src_entry_ids).update(cluster_id=dst_cluster.id)
            ClusterEntry.objects.filter(id__in=dst_entry_ids).update(cluster_id=src_cluster.id)
