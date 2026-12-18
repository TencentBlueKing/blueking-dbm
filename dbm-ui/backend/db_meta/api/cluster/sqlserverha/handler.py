"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from typing import List

from django.db import transaction

from backend.db_meta import api
from backend.db_meta.api.cluster.base.handler import ClusterHandler
from backend.db_meta.enums import (
    ClusterEntryRole,
    ClusterEntryType,
    ClusterPhase,
    ClusterType,
    InstanceInnerRole,
    InstancePhase,
    InstanceRole,
    InstanceStatus,
    MachineType,
)
from backend.db_meta.models import Cluster, ClusterEntry, ClusterMonitorTopo, StorageInstance, StorageInstanceTuple
from backend.db_services.dbbase.cluster.tags import add_cluster_tag_keys
from backend.flow.utils.cc_manage import CcManage
from backend.flow.utils.sqlserver.sqlserver_host import Host
from backend.flow.utils.sqlserver.sqlserver_module_operate import SqlserverCCTopoOperator


class SqlserverHAClusterHandler(ClusterHandler):
    # 「必须」 集群类型
    cluster_type = ClusterType.SqlserverHA

    @classmethod
    @transaction.atomic
    def create(
        cls,
        bk_biz_id: int,
        db_module_id: int,
        major_version: str,
        master_ip: str,
        slave_ip: str,
        clusters: list,
        creator: str,
        time_zone: str,
        bk_cloud_id: int,
        resource_spec: dict,
        sync_type: str,
        disaster_tolerance_level: str,
        bk_cloud_region: str,
        cloud_zone_list: List,
        is_increment: bool = False,
    ):
        """
        1: 录入机器信息
        2：录入相关实例信息
        3：录入集群信息
        :param bk_cloud_region: 必填，云地域，地域随机时为 default
        :param cloud_zone_list: 必填，云可用区列表，空列表代表随机
        """

        # 录入机器
        machines = [
            {
                "ip": master_ip,
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.SQLSERVER_HA.value,
                "spec_id": resource_spec[MachineType.SQLSERVER_HA.value]["id"],
                "spec_config": resource_spec[MachineType.SQLSERVER_HA.value],
            },
            {
                "ip": slave_ip,
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.SQLSERVER_HA.value,
                "spec_id": resource_spec[MachineType.SQLSERVER_HA.value]["id"],
                "spec_config": resource_spec[MachineType.SQLSERVER_HA.value],
            },
        ]
        api.machine.create(machines=machines, creator=creator, bk_cloud_id=bk_cloud_id)

        # 录入机器对应的集群信息
        new_clusters = []
        storage_objs = []

        for cluster in clusters:
            name = cluster["name"]
            immute_domain = cluster["immutable_domain"]
            slave_domain = cluster["slave_domain"]
            storages = [
                {
                    "ip": master_ip,
                    "port": cluster["port"],
                    "instance_role": InstanceRole.BACKEND_MASTER.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": major_version,
                },
                {
                    "ip": slave_ip,
                    "port": cluster["port"],
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": major_version,
                },
            ]

            api.cluster.sqlserverha.create_pre_check(bk_biz_id, name, immute_domain, db_module_id, slave_domain)
            storage_objs.extend(api.storage_instance.create(instances=storages, creator=creator, time_zone=time_zone))
            c = api.cluster.sqlserverha.create(
                bk_biz_id=bk_biz_id,
                name=name,
                immute_domain=immute_domain,
                db_module_id=db_module_id,
                slave_domain=slave_domain,
                storages=storages,
                creator=creator,
                bk_cloud_id=bk_cloud_id,
                major_version=major_version,
                sync_type=sync_type,
                disaster_tolerance_level=disaster_tolerance_level,
                bk_cloud_region=bk_cloud_region,
                cloud_zone_list=cloud_zone_list,
            )
            new_clusters.append(c)
            # 增加集群标签的录取
            cluster_tags = cluster.get("tags", [])
            add_cluster_tag_keys(
                bk_biz_id=bk_biz_id,
                cluster_ids=[c.id],
                tags=cluster_tags,
            )

        # 主机转移模块、添加对应的服务实例
        SqlserverCCTopoOperator(new_clusters).transfer_instances_to_cluster_module(
            instances=storage_objs, is_increment=is_increment
        )

    @transaction.atomic
    def decommission(self):
        """「必须」下架集群,ha下架逻辑于single一致，直接复用"""
        api.cluster.sqlserversingle.decommission(self.cluster)

    def topo_graph(self):
        """「必须」提供集群关系拓扑图"""
        pass

    @classmethod
    @transaction.atomic
    def switch_role(cls, cluster_ids: list, old_master: Host, new_master: Host, is_force: bool = False):
        """
        切换元信息，已机器维度去变更，关联的cluster都要处理
        @param cluster_ids: 关联的cluster_id 列表
        @param old_master: 旧的master机器
        @param new_master: 新的master机器
        @param is_force: 是否是强制切换
        """
        for cluster_id in cluster_ids:
            cluster = Cluster.objects.get(id=cluster_id)
            old_master_storage_objs = cluster.storageinstance_set.get(machine__ip=old_master.ip)
            new_master_storage_objs = cluster.storageinstance_set.get(machine__ip=new_master.ip)
            other_slave_info = (
                StorageInstance.objects.filter(cluster=cluster, instance_inner_role=InstanceInnerRole.SLAVE)
                .exclude(machine__ip=new_master.ip)
                .all()
            )

            # 对换主从实例的角色信息
            new_master_storage_objs.instance_role = InstanceRole.BACKEND_MASTER
            new_master_storage_objs.instance_inner_role = InstanceInnerRole.MASTER
            new_master_storage_objs.save()

            old_master_storage_objs.instance_role = InstanceRole.BACKEND_SLAVE
            old_master_storage_objs.instance_inner_role = InstanceInnerRole.SLAVE
            if is_force:
                # 如果是强制切换，旧master状态改成异常
                old_master_storage_objs.status = InstanceStatus.UNAVAILABLE
            old_master_storage_objs.save()

            # 修改db-meta主从的映射关系
            StorageInstanceTuple.objects.filter(
                ejector=old_master_storage_objs, receiver=new_master_storage_objs
            ).update(ejector=new_master_storage_objs, receiver=old_master_storage_objs)

            # 其他slave修复对应的映射关系
            if other_slave_info:
                for other_slave in other_slave_info:
                    StorageInstanceTuple.objects.filter(receiver=other_slave).update(ejector=new_master_storage_objs)

            # 更新集群从域名的最新映射关系
            master_entry_list = old_master_storage_objs.bind_entry.filter(role=ClusterEntryRole.MASTER_ENTRY).all()
            for master_entry in master_entry_list:
                master_entry.storageinstance_set.remove(old_master_storage_objs)
                master_entry.storageinstance_set.add(new_master_storage_objs)

            slave_entry_list = new_master_storage_objs.bind_entry.filter(role=ClusterEntryRole.SLAVE_ENTRY).all()
            for slave_entry in slave_entry_list:
                slave_entry.storageinstance_set.remove(new_master_storage_objs)
                slave_entry.storageinstance_set.add(old_master_storage_objs)

            cc_topo_operator = SqlserverCCTopoOperator(cluster)
            cc_topo_operator.is_bk_module_created = True
            cc_topo_operator.transfer_instances_to_cluster_module(
                instances=[new_master_storage_objs, old_master_storage_objs],
                is_increment=True,
            )

    @classmethod
    @transaction.atomic
    def cluster_reset(
        cls,
        cluster_id: int,
        new_cluster_name: str,
        new_immutable_domain: str,
        creator: str,
        new_slave_domain: str = None,
    ):
        """
        集群重置元数据，作为原子性处理
        @param cluster_id: 集群id
        @param new_cluster_name: 新集群名称
        @param new_immutable_domain: 新的集群主域名
        @param new_slave_domain: 新的集群从域名
        @param creator: 操作者
        """
        # 获取集群相关信息
        cluster = Cluster.objects.get(id=cluster_id)
        objs = cluster.storageinstance_set.all()
        master = objs.get(is_stand_by=True, instance_role__in=[InstanceRole.BACKEND_MASTER, InstanceRole.ORPHAN])

        # 更新集群状态
        cluster.phase = ClusterPhase.ONLINE
        cluster.name = new_cluster_name
        cluster.immute_domain = new_immutable_domain
        cluster.save()

        # 更新域名信息
        ClusterEntry.objects.filter(cluster=cluster).delete()
        cluster_entry = ClusterEntry.objects.create(
            cluster=cluster, cluster_entry_type=ClusterEntryType.DNS, entry=new_immutable_domain, creator=creator
        )
        cluster_entry.storageinstance_set.add(master)

        if new_slave_domain:
            standby_slave = objs.get(is_stand_by=True, instance_role=InstanceRole.BACKEND_SLAVE)
            cluster_slave_entry = ClusterEntry.objects.create(
                cluster=cluster,
                cluster_entry_type=ClusterEntryType.DNS,
                entry=new_slave_domain,
                creator=creator,
                role=ClusterEntryRole.SLAVE_ENTRY.value,
            )
            cluster_slave_entry.storageinstance_set.add(standby_slave)

        cc_manage = CcManage(cluster.bk_biz_id, cluster.cluster_type)

        # 删除旧的服务实例
        cc_manage.delete_service_instance(bk_instance_ids=[i.bk_instance_id for i in objs])
        # 删除cluster模块
        ClusterMonitorTopo.objects.filter(cluster_id=cluster.id).delete()

        # 创建模块
        SqlserverCCTopoOperator(cluster).transfer_instances_to_cluster_module(instances=objs, is_increment=True)

    @classmethod
    @transaction.atomic
    def switch_slave(
        cls,
        bk_biz_id: int,
        cluster_ids: list,
        old_slave_host: Host,
        new_slave_host: Host,
        resource_spec: dict,
        creator: str,
    ):
        """
        slave 新机重建后元数据更改
        @param bk_biz_id: 业务id
        @param cluster_ids: 关联的集群id列表
        @param old_slave_host: 旧的slave机器信息
        @param new_slave_host: 新的slave机器信息
        @param resource_spec: 新机器规格信息
        @param creator: 操作者
        """

        # 录入新机器的machine信息
        api.machine.create(
            machines=[
                {
                    "ip": new_slave_host.ip,
                    "bk_biz_id": int(bk_biz_id),
                    "machine_type": MachineType.SQLSERVER_HA.value,
                    "spec_id": resource_spec[MachineType.SQLSERVER_HA.value]["id"],
                    "spec_config": resource_spec[MachineType.SQLSERVER_HA.value],
                },
            ],
            creator=creator,
            bk_cloud_id=new_slave_host.bk_cloud_id,
        )

        clusters = []
        new_slave_objs = []
        for cluster_id in cluster_ids:
            # 每个集群维度遍历变更信息
            cluster = Cluster.objects.get(id=cluster_id)
            old_slave_obj = cluster.storageinstance_set.get(machine__ip=old_slave_host.ip)

            storages = [
                {
                    "ip": new_slave_host.ip,
                    "port": old_slave_obj.port,
                    "instance_role": old_slave_obj.instance_role,
                    "is_stand_by": old_slave_obj.is_stand_by,  # 标记实例属于切换组实例
                    "db_version": cluster.major_version,
                }
            ]
            # 建立集群对应的实例信息
            new_slave_obj = api.storage_instance.create(
                instances=storages, creator=creator, time_zone=old_slave_obj.time_zone
            )[0]
            new_slave_obj.db_module_id = cluster.db_module_id
            new_slave_obj.machine.db_module_id = cluster.db_module_id
            new_slave_obj.save()
            new_slave_obj.machine.save()
            cluster.storageinstance_set.add(new_slave_obj)

            new_slave_objs.append(new_slave_obj)
            clusters.append(cluster)

            # 切换slave域名信息
            slave_entry_list = old_slave_obj.bind_entry.filter(cluster_entry_type=ClusterEntryType.DNS.value).all()
            for slave_entry in slave_entry_list:
                slave_entry.storageinstance_set.remove(old_slave_obj)
                slave_entry.storageinstance_set.add(new_slave_obj)

            # 替换关联的主从关系信息
            StorageInstanceTuple.objects.filter(receiver=old_slave_obj).update(receiver=new_slave_obj)

        # 添加对应cmdb服务实例信息
        SqlserverCCTopoOperator(clusters).transfer_instances_to_cluster_module(new_slave_objs)

    @classmethod
    @transaction.atomic
    def add_slave(
        cls,
        bk_biz_id: int,
        cluster_ids: list,
        new_slave_host: Host,
        resource_spec: dict,
        creator: str,
        is_stand_by: bool = False,
    ):
        """
        slave 添加元数据更改
        @param bk_biz_id: 业务id
        @param cluster_ids: 关联的集群id列表
        @param new_slave_host: 新的slave机器信息
        @param resource_spec: 新机器规格信息
        @param creator: 操作者
        @param is_stand_by: 是否作为互切备机
        """

        # 录入新机器的machine信息
        api.machine.create(
            machines=[
                {
                    "ip": new_slave_host.ip,
                    "bk_biz_id": int(bk_biz_id),
                    "machine_type": MachineType.SQLSERVER_HA.value,
                    "spec_id": resource_spec[MachineType.SQLSERVER_HA.value]["id"],
                    "spec_config": resource_spec[MachineType.SQLSERVER_HA.value],
                },
            ],
            creator=creator,
            bk_cloud_id=new_slave_host.bk_cloud_id,
        )

        clusters = []
        new_slave_objs = []
        for cluster_id in cluster_ids:
            # 每个集群维度遍历变更信息
            cluster = Cluster.objects.get(id=cluster_id)

            storages = [
                {
                    "ip": new_slave_host.ip,
                    "port": cluster.storageinstance_set.get(instance_role=InstanceRole.BACKEND_MASTER).port,
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": is_stand_by,
                    "db_version": cluster.major_version,
                }
            ]
            # 建立集群对应的实例信息
            new_slave_obj = api.storage_instance.create(
                instances=storages, creator=creator, time_zone=cluster.time_zone
            )[0]
            new_slave_obj.db_module_id = cluster.db_module_id
            new_slave_obj.machine.db_module_id = cluster.db_module_id
            new_slave_obj.save(update_fields=["db_module_id"])
            new_slave_obj.machine.save(update_fields=["db_module_id"])

            # 关联集群
            cluster.storageinstance_set.add(new_slave_obj)

            # 添加映射关系
            master_storage_obj = cluster.storageinstance_set.get(instance_role=InstanceRole.BACKEND_MASTER)
            StorageInstanceTuple.objects.create(ejector=master_storage_obj, receiver=new_slave_obj)

            new_slave_objs.append(new_slave_obj)
            clusters.append(cluster)

        # 添加对应cmdb服务实例信息
        SqlserverCCTopoOperator(clusters).transfer_instances_to_cluster_module(new_slave_objs)

    @classmethod
    @transaction.atomic
    def reduce_slave(
        cls,
        cluster_ids: list,
        old_slave_host: Host,
    ):
        for cluster_id in cluster_ids:
            # 每个集群维度遍历变更信息
            cluster = Cluster.objects.get(id=cluster_id)
            cc_manage = CcManage(cluster.bk_biz_id, cluster.cluster_type)
            old_slave_obj = cluster.storageinstance_set.get(machine__ip=old_slave_host.ip)

            # 替换域名关联信息
            entry_list = old_slave_obj.bind_entry.filter(cluster_entry_type=ClusterEntryType.DNS.value).all()
            for entry in entry_list:
                entry.storageinstance_set.remove(old_slave_obj)

            # 删除旧实例信息
            cc_manage.delete_service_instance(bk_instance_ids=[old_slave_obj.bk_instance_id])
            old_slave_obj.delete(keep_parents=True)

            if not old_slave_obj.machine.storageinstance_set.exists():
                # 转移主机到待回收
                cc_manage.recycle_host([old_slave_obj.machine.bk_host_id])
                # 删除主机信息
                old_slave_obj.machine.delete(keep_parents=True)

    def get_remote_address(self) -> StorageInstance:
        """查询DRS访问远程数据库的地址"""
        return StorageInstance.objects.get(
            cluster=self.cluster, instance_inner_role=InstanceInnerRole.MASTER.value
        ).ip_port

    @classmethod
    @transaction.atomic
    def modify_status(
        cls,
        cluster_id: int,
        ip_list: list,
    ):
        cluster = Cluster.objects.get(id=cluster_id)
        if cluster.is_dbha_disabled() or cluster.cluster_type == ClusterType.SqlserverSingle:
            # 对未接入dbha的主从集群做处理
            # 获取对单节点集群做处理
            StorageInstance.objects.filter(cluster=cluster, machine__ip__in=ip_list).update(
                status=InstanceStatus.UNAVAILABLE
            )

    @classmethod
    @transaction.atomic
    def migrate_cluster_for_always_on(
        cls, bk_biz_id: int, cluster_ids: List[int], new_master_host: Host, new_stand_by_host: Host, creator: str
    ):
        # 录入新机器的machine信息
        # 录入机器
        machines = [
            {
                "ip": new_master_host.ip,
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.SQLSERVER_HA.value,
                "spec_id": new_master_host.spec["id"],
                "spec_config": new_master_host.spec,
            },
            {
                "ip": new_stand_by_host.ip,
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.SQLSERVER_HA.value,
                "spec_id": new_stand_by_host.spec["id"],
                "spec_config": new_stand_by_host.spec,
            },
        ]
        api.machine.create(machines=machines, creator=creator, bk_cloud_id=new_master_host.bk_cloud_id)

        clusters = []
        storage_objs = []
        for cluster_id in cluster_ids:
            # 每个集群维度遍历变更信息
            cluster = Cluster.objects.get(id=cluster_id)
            old_master_obj = cluster.storageinstance_set.get(instance_role=InstanceRole.BACKEND_MASTER)
            old_stand_by_obj = cluster.storageinstance_set.get(
                instance_role=InstanceRole.BACKEND_SLAVE, is_stand_by=True
            )

            storages = [
                {
                    "ip": new_master_host.ip,
                    "port": old_master_obj.port,
                    "instance_role": InstanceRole.BACKEND_MASTER.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": cluster.major_version,
                },
                {
                    "ip": new_stand_by_host.ip,
                    "port": old_stand_by_obj.port,
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": cluster.major_version,
                },
            ]

            # 保存新实例的信息
            new_objs = api.storage_instance.create(instances=storages, creator=creator, time_zone=cluster.time_zone)
            for obj in new_objs:
                obj.db_module_id = cluster.db_module_id
                obj.machine.db_module_id = cluster.db_module_id
                obj.save()
                obj.machine.save()
                cluster.storageinstance_set.add(obj)

                # 切换域名信息
                if obj.instance_role == InstanceRole.BACKEND_MASTER:
                    # 修改db-meta主从的映射关系
                    StorageInstanceTuple.objects.filter(ejector=old_master_obj).update(ejector=obj)

                    entry_list = old_master_obj.bind_entry.filter(cluster_entry_type=ClusterEntryType.DNS.value).all()
                    for entry in entry_list:
                        entry.storageinstance_set.remove(old_master_obj)
                        entry.storageinstance_set.add(obj)
                        old_master_obj.phase = InstancePhase.OFFLINE
                        old_master_obj.save()
                else:
                    entry_list = old_stand_by_obj.bind_entry.filter(
                        cluster_entry_type=ClusterEntryType.DNS.value
                    ).all()
                    for entry in entry_list:
                        entry.storageinstance_set.remove(old_stand_by_obj)
                        entry.storageinstance_set.add(obj)
                        old_stand_by_obj.phase = InstancePhase.OFFLINE
                        old_stand_by_obj.save()

            # 移除旧机器跟集群的关系
            cluster.storageinstance_set.remove(old_master_obj)
            cluster.storageinstance_set.remove(old_stand_by_obj)

            storage_objs.extend(new_objs)
            clusters.append(cluster)

        # 添加对应cmdb服务实例信息
        SqlserverCCTopoOperator(clusters).transfer_instances_to_cluster_module(storage_objs, is_increment=False)
