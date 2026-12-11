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
from collections import defaultdict
from typing import List, Optional

from django.db import transaction
from django.db.models import F
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta import api
from backend.db_meta.api.cluster.base.handler import ClusterHandler
from backend.db_meta.api.db_module.version import get_layer_package_or_latest
from backend.db_meta.enums import (
    AccessLayer,
    ClusterEntryRole,
    ClusterEntryType,
    ClusterType,
    InstanceInnerRole,
    InstanceRole,
    InstanceStatus,
    MachineType,
    TenDBClusterSpiderRole,
)
from backend.db_meta.exceptions import DBMetaException, InstanceNotExistException
from backend.db_meta.models import Cluster, ClusterEntry, ProxyInstance, StorageInstance, StorageInstanceTuple
from backend.db_package.models import Package
from backend.db_services.dbbase.cluster.tags import add_cluster_tag_keys
from backend.flow.consts import MediumEnum, TenDBBackUpLocation
from backend.flow.engine.bamboo.scene.common.get_real_version import get_mysql_real_version, get_spider_real_version
from backend.flow.utils.cc_manage import CcManage
from backend.flow.utils.mysql.mysql_module_operate import MysqlCCTopoOperator
from backend.flow.utils.spider.spider_act_dataclass import ShardInfo

logger = logging.getLogger("root")


class TenDBClusterClusterHandler(ClusterHandler):
    # 「必须」 集群类型
    cluster_type = ClusterType.TenDBCluster

    @classmethod
    @transaction.atomic
    def create(
        cls,
        bk_biz_id: int,
        db_module_id: int,
        cluster_name: str,
        immutable_domain: str,
        mysql_version: str,
        spider_version: str,
        mysql_ip_list: list,
        spider_ip_list: list,
        spider_port: int,
        ctl_port: int,
        creator: str,
        time_zone: str,
        bk_cloud_id: int,
        shard_infos: Optional[List[ShardInfo]],
        resource_spec: dict,
        disaster_tolerance_level: str,
        cluster_tags: list,
        bk_cloud_region: str = "",
        cloud_zone_list: list = None,
    ):
        """「必须」创建spider集群"""

        # 录入机器
        machines = []
        for ip_info in mysql_ip_list:
            machines.append(
                {
                    "ip": ip_info["ip"],
                    "bk_biz_id": int(bk_biz_id),
                    "machine_type": MachineType.REMOTE.value,
                    "spec_id": resource_spec[MachineType.REMOTE.value]["id"],
                    "spec_config": resource_spec[MachineType.REMOTE.value],
                },
            )
        for ip_info in spider_ip_list:
            machines.append(
                {
                    "ip": ip_info["ip"],
                    "bk_biz_id": int(bk_biz_id),
                    "machine_type": MachineType.SPIDER.value,
                    "spec_id": resource_spec[MachineType.SPIDER.value]["id"],
                    "spec_config": resource_spec[MachineType.SPIDER.value],
                },
            )

        api.machine.create(machines=machines, creator=creator, bk_cloud_id=bk_cloud_id)

        # 录入机器对应的实例信息
        storages = []
        spiders = []
        mysql_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.STORAGE,
            version=mysql_version,
            pkg_type=MediumEnum.MySQL,
            db_type=DBType.MySQL,
        )
        spider_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.PROXY,
            version=spider_version,
            pkg_type=MediumEnum.Spider,
            db_type=DBType.MySQL,
        )
        for info in shard_infos:
            storages.append(
                {
                    "ip": info.instance_tuple.master_ip,
                    "port": info.instance_tuple.mysql_port,
                    "instance_role": InstanceRole.REMOTE_MASTER.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                },
            )
            if info.instance_tuple.slave_ip:
                storages.append(
                    {
                        "ip": info.instance_tuple.slave_ip,
                        "port": info.instance_tuple.mysql_port,
                        "instance_role": InstanceRole.REMOTE_SLAVE.value,
                        "is_stand_by": True,  # 标记实例属于切换组实例
                        "db_version": get_mysql_real_version(mysql_pkg.name),  # 存储真正的版本号信息
                    },
                )

        for ip_info in spider_ip_list:
            spiders.append(
                {
                    "ip": ip_info["ip"],
                    "port": spider_port,
                    "admin_port": ctl_port,
                    "version": get_spider_real_version(spider_pkg.name),
                }
            )
        storage_objs = api.storage_instance.create(instances=storages, creator=creator, time_zone=time_zone)
        proxy_objs = api.proxy_instance.create(proxies=spiders, creator=creator, time_zone=time_zone)

        # 录入集群的相关云信息
        api.cluster.tendbcluster.create_pre_check(
            bk_biz_id=bk_biz_id, name=cluster_name, immutable_domain=immutable_domain, db_module_id=db_module_id
        )
        cluster = api.cluster.tendbcluster.create(
            bk_biz_id=bk_biz_id,
            name=cluster_name,
            immutable_domain=immutable_domain,
            major_version=mysql_version,
            db_module_id=db_module_id,
            bk_cloud_id=bk_cloud_id,
            shard_infos=shard_infos,
            time_zone=time_zone,
            spiders=spiders,
            storages=storages,
            creator=creator,
            disaster_tolerance_level=disaster_tolerance_level,
            bk_cloud_region=bk_cloud_region,
            cloud_zone_list=cloud_zone_list,
        )

        # 增加集群标签的录取
        add_cluster_tag_keys(
            bk_biz_id=bk_biz_id,
            cluster_ids=[cluster.id],
            tags=cluster_tags,
        )

        cc_topo_operator = MysqlCCTopoOperator(cluster)
        # mysql主机转移模块、添加对应的服务实例
        cc_topo_operator.transfer_instances_to_cluster_module(storage_objs)
        # spider主机转移模块、添加对应的服务实例
        cc_topo_operator.transfer_instances_to_cluster_module(proxy_objs)

    @transaction.atomic
    def decommission(self):
        """「必须」下架集群"""
        api.cluster.tendbcluster.decommission_precheck(self.cluster)
        api.cluster.tendbcluster.decommission(self.cluster)

    def topo_graph(self):
        """「必须」提供集群关系拓扑图"""
        pass

    @classmethod
    @transaction.atomic
    def add_spiders(
        cls,
        cluster_id: int,
        creator: str,
        add_spiders: list,
        spider_role: Optional[TenDBClusterSpiderRole],
        is_slave_cluster_create: bool,
        new_slave_domain: str = None,
        global_pkg_id: int = 0,
    ):
        """
        对已有的集群添加spider的元信息
        因为从集群添加的行为spider-slave扩容行为基本类似，所以这里作为一个公共方法，对域名处理根据不同单据类型做不同的处理
        @param cluster_id: 待关联的集群id
        @param creator: 提单的用户名称
        @param add_spiders: 待加入的spider机器信息
        @param spider_role: 待加入spider的角色
        @param is_slave_cluster_create: 代表这次是否是添加从集群
        @param new_slave_domain: 如果是添加从集群场景，这里代表新的从域名信息
        @param new_db_module_id: new_db_module_id代表新的模块ID，默认为0，代表延用cluster信息的模块ID做依据
        @param global_pkg_id: global_pkg_id 全局安装包的package ID, 默认为0
        """
        cluster = Cluster.objects.get(id=cluster_id)

        # 录入机器
        machines = []
        for ip_info in add_spiders:
            machines.append(
                {
                    "ip": ip_info["ip"],
                    "bk_biz_id": cluster.bk_biz_id,
                    "machine_type": MachineType.SPIDER.value,
                    "spec_id": ip_info["spec"]["id"],
                    "spec_config": ip_info["spec"],
                },
            )
        # 录入机器信息
        api.machine.create(machines=machines, creator=creator, bk_cloud_id=cluster.bk_cloud_id)

        # 录入机器对应的实例信息
        spiders = []
        for ip_info in add_spiders:
            pkg_id = global_pkg_id if global_pkg_id else ip_info["pkg_id"]
            spider_pkg = Package.objects.get(id=pkg_id)
            spiders.append(
                {
                    "ip": ip_info["ip"],
                    "port": cluster.proxyinstance_set.first().port,
                    "admin_port": cluster.proxyinstance_set.first().admin_port,
                    "version": get_spider_real_version(spider_pkg.name),
                }
            )
        # 新增的实例继承cluster集群的时区设置
        spider_objs = api.proxy_instance.create(proxies=spiders, creator=creator, time_zone=cluster.time_zone)

        cluster_entry_list = []
        # 判断is_slave_cluster_create参数，如果是True则代表做从集群添加，需要添加从域名元信息；如果False则代表spider扩容
        if is_slave_cluster_create:
            api.cluster.tendbcluster.slave_cluster_create_pre_check(slave_domain=new_slave_domain)
            cluster_entry_list = [
                ClusterEntry.objects.create(
                    cluster=cluster,
                    cluster_entry_type=ClusterEntryType.DNS,
                    entry=new_slave_domain,
                    creator=creator,
                    role=ClusterEntryRole.SLAVE_ENTRY.value,
                )
            ]
        else:
            # 扩容spider的节点处理
            if spider_role == TenDBClusterSpiderRole.SPIDER_MASTER:
                cluster_entry_list = list(
                    cluster.clusterentry_set.filter(
                        role=ClusterEntryRole.MASTER_ENTRY,
                        forward_to_id__isnull=True,
                    )
                )
            elif spider_role == TenDBClusterSpiderRole.SPIDER_SLAVE:
                cluster_entry_list = list(
                    cluster.clusterentry_set.filter(
                        role=ClusterEntryRole.SLAVE_ENTRY,
                        forward_to_id__isnull=True,
                    )
                )

        # 录入集群相关信息
        api.cluster.tendbcluster.add_spiders(
            cluster=cluster, spiders=spiders, domain_entry_list=cluster_entry_list, spider_role=spider_role
        )

        # spider主机转移模块、添加对应的服务实例
        MysqlCCTopoOperator(cluster).transfer_instances_to_cluster_module(spider_objs)

    @classmethod
    @transaction.atomic
    def reduce_spider(
        cls,
        cluster_id: int,
        spiders: list,
    ):
        """
        对已有的集群删除待卸载的spider节点
        """
        cluster = Cluster.objects.get(id=cluster_id)
        cc_manage = CcManage(cluster.bk_biz_id, cluster.cluster_type)
        for info in spiders:
            # 同一台spider机器专属于一个集群
            spider = cluster.proxyinstance_set.get(machine__ip=info["ip"])
            # 先删除额外的spider关联信息，否则直接删除实例，会报ProtectedError 异常
            spider.tendbclusterspiderext.delete()
            spider.delete(keep_parents=True)
            if not spider.machine.proxyinstance_set.exists():
                # 这个 api 不需要检查返回值, 转移主机到空闲模块，转移模块这里会把服务实例删除
                cc_manage.recycle_host([spider.machine.bk_host_id])
                spider.machine.delete(keep_parents=True)

    @classmethod
    @transaction.atomic
    def modify_spider_status(
        cls,
        cluster_id: int,
        replace_spiders: list,
        op_status: InstanceStatus,
    ):
        """
        修改指定spider节点的instance_status状态
        @param cluster_id: 集群id
        @param replace_spiders: 需要修改状态的spider列表，每个元素需包含 "ip" 字段
        @param op_status: 需要修改的目标状态
        """
        cluster = Cluster.objects.get(id=cluster_id)
        ips = [info["ip"] for info in replace_spiders]
        cluster.proxyinstance_set.filter(machine__ip__in=ips).update(status=op_status)

    @classmethod
    @transaction.atomic
    def remote_switch(cls, cluster_id: int, switch_tuples: list, force: bool):
        """
        对已有集群的remote存储对进行切换记录
        @param cluster_id:集群id
        @param switch_tuples: 待替换的主从对list
        @param force: 表示这次是互切还是强切
        """
        cluster = Cluster.objects.get(id=cluster_id)
        for switch_tuple in switch_tuples:
            # 理论上remote机器专属一套TenDB-Cluster集群

            # 机器所有的实例更改角色
            slave_objs = cluster.storageinstance_set.filter(machine__ip=switch_tuple["slave"]["ip"])
            master_objs = cluster.storageinstance_set.filter(machine__ip=switch_tuple["master"]["ip"])
            slave_objs.update(instance_role=InstanceRole.REMOTE_MASTER, instance_inner_role=InstanceInnerRole.MASTER)
            master_objs.update(instance_role=InstanceRole.REMOTE_SLAVE, instance_inner_role=InstanceInnerRole.SLAVE)

            # 如果是主故障切换(强切)，旧master的状态主动设置为UNAVAILABLE
            if force:
                master_objs.update(status=InstanceStatus.UNAVAILABLE)

            # 修改主从的映射关系
            for obj in master_objs:
                StorageInstanceTuple.objects.filter(ejector=obj).update(ejector=F("receiver"), receiver=obj)

            # 更改所有spider和remote节点的映射关系
            for spider in cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role__in=[
                    TenDBClusterSpiderRole.SPIDER_MASTER,
                    TenDBClusterSpiderRole.SPIDER_MNT,
                ]
            ):
                # proxy 和 storage 在model设计是many_to_many模型，所以数据不存在或者重复都会静默忽略，不需要做防御性编程
                spider.storageinstance.remove(*master_objs)
                spider.storageinstance.add(*slave_objs)

            for spider in cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE
            ):
                # proxy 和 storage 在model设计是many_to_many模型，所以数据不存在或者重复都会静默忽略，不需要做防御性编程
                spider.storageinstance.remove(*slave_objs)
                spider.storageinstance.add(*master_objs)

            cc_topo_operator = MysqlCCTopoOperator(cluster)
            cc_topo_operator.is_bk_module_created = True
            cc_topo_operator.transfer_instances_to_cluster_module(
                instances=list(master_objs) + list(slave_objs),
                is_increment=True,
            )

    @classmethod
    def get_instance_switch_pairs(cls, cluster: Cluster, switch_tuples: list) -> list:
        """
        以 StorageInstanceTuple 为唯一依据, 解析实例级故障切换的 remote 主从实例对
        同一主机上可能有多个实例, 且部分实例可能已被 DBHA 切换, 必须按 ip:port 精确定位
        @param cluster: 集群对象
        @param switch_tuples: 单据切换组, 元素格式 {"master": {"ip", "port"}, "slave": {"ip"}}
        @return: [{"shard_id", "master": {"id", "ip", "port"}, "slave": {"id", "ip", "port"}}]
        """
        switch_pairs, seen_master_ids = [], set()
        for switch_tuple in switch_tuples:
            master_ip = switch_tuple["master"]["ip"]
            master_port = switch_tuple["master"].get("port")
            slave_ip = switch_tuple["slave"]["ip"]
            if not master_port:
                raise DBMetaException(message=_("实例级切换缺少主库端口: {}").format(master_ip))

            inst_tuple = (
                StorageInstanceTuple.objects.select_related(
                    "ejector__machine", "receiver__machine", "tendbclusterstorageset"
                )
                .filter(ejector__cluster=cluster, ejector__machine__ip=master_ip, ejector__port=master_port)
                .first()
            )
            if not inst_tuple:
                cls._raise_instance_not_master(cluster, master_ip, master_port)

            ejector, receiver = inst_tuple.ejector, inst_tuple.receiver
            if ejector.id in seen_master_ids:
                continue
            # 从库必须在单据指定的从库主机上, 否则说明单据与元数据不一致, 不能继续切换
            if receiver.machine.ip != slave_ip:
                raise DBMetaException(
                    message=_("主库 {} 的从库 {} 不在单据指定的从库主机 {} 上").format(ejector.ip_port, receiver.ip_port, slave_ip)
                )
            seen_master_ids.add(ejector.id)
            storage_set = getattr(inst_tuple, "tendbclusterstorageset", None)
            switch_pairs.append(
                {
                    "shard_id": storage_set.shard_id if storage_set else -1,
                    "master": {"id": ejector.id, "ip": master_ip, "port": master_port},
                    "slave": {"id": receiver.id, "ip": receiver.machine.ip, "port": receiver.port},
                }
            )
        return switch_pairs

    @classmethod
    def _raise_instance_not_master(cls, cluster: Cluster, ip: str, port: int):
        """
        实例级切换时, 单据指定的主库实例在元数据中不是任何复制关系的主库, 一律报错不跳过
        已是从库通常说明已被 DBHA 切换, 但仅凭元数据无法确认中控路由同样已切, 交由用户核对单据
        """
        if StorageInstanceTuple.objects.filter(
            receiver__cluster=cluster, receiver__machine__ip=ip, receiver__port=port
        ).exists():
            raise DBMetaException(
                message=_("单据指定的主库实例 {}:{} 在集群 {} 中当前已是从库, 可能已被切换, 请核对单据").format(ip, port, cluster.immute_domain)
            )
        raise DBMetaException(message=_("实例 {}:{} 在集群 {} 中不存在主从关系").format(ip, port, cluster.immute_domain))

    @classmethod
    @transaction.atomic
    def remote_instance_switch(cls, cluster_id: int, switch_pairs: list):
        """
        实例级故障切换的元数据变更, 只修改切换对内的实例
        故障切换场景旧主库已不可用, 状态置为 UNAVAILABLE
        已经变更过的实例对直接跳过, 节点重试可安全重入
        @param cluster_id: 集群id
        @param switch_pairs: get_instance_switch_pairs 的返回值
        """
        cluster = Cluster.objects.get(id=cluster_id)
        spider_masters = list(
            cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role__in=[
                    TenDBClusterSpiderRole.SPIDER_MASTER,
                    TenDBClusterSpiderRole.SPIDER_MNT,
                ]
            )
        )
        spider_slaves = list(
            cluster.proxyinstance_set.filter(tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE)
        )

        changed_instances = []
        for pair in switch_pairs:
            old_master = StorageInstance.objects.get(id=pair["master"]["id"])
            new_master = StorageInstance.objects.get(id=pair["slave"]["id"])
            inst_tuple = StorageInstanceTuple.objects.filter(ejector=old_master, receiver=new_master).first()
            if not inst_tuple:
                if StorageInstanceTuple.objects.filter(ejector=new_master, receiver=old_master).exists():
                    logger.info(_("{} -> {} 元数据已切换, 跳过").format(old_master.ip_port, new_master.ip_port))
                    continue
                raise DBMetaException(message=_("{} 与 {} 之间不存在主从关系").format(old_master.ip_port, new_master.ip_port))

            # 翻转复制关系, 分片记录引用的是同一条 tuple, 无需修改
            inst_tuple.ejector, inst_tuple.receiver = new_master, old_master
            inst_tuple.save(update_fields=["ejector", "receiver"])

            new_master.instance_role = InstanceRole.REMOTE_MASTER
            new_master.instance_inner_role = InstanceInnerRole.MASTER
            new_master.save(update_fields=["instance_role", "instance_inner_role"])

            old_master.instance_role = InstanceRole.REMOTE_SLAVE
            old_master.instance_inner_role = InstanceInnerRole.SLAVE
            old_master.status = InstanceStatus.UNAVAILABLE
            old_master.save(update_fields=["instance_role", "instance_inner_role", "status"])

            # proxy 和 storage 是 many_to_many 关系, 重复添加或删除不存在的关联会被静默忽略
            for spider in spider_masters:
                spider.storageinstance.remove(old_master)
                spider.storageinstance.add(new_master)
            for spider in spider_slaves:
                spider.storageinstance.remove(new_master)
                spider.storageinstance.add(old_master)

            changed_instances.extend([old_master, new_master])

        if changed_instances:
            cc_topo_operator = MysqlCCTopoOperator(cluster)
            cc_topo_operator.is_bk_module_created = True
            cc_topo_operator.transfer_instances_to_cluster_module(instances=changed_instances, is_increment=True)

    def get_remote_address(self, role=TenDBBackUpLocation.REMOTE) -> str:
        """
        查询DRS访问远程数据库的地址，你默认查询remote的db
        """
        if role == TenDBBackUpLocation.REMOTE:
            role = TenDBClusterSpiderRole.SPIDER_MASTER

        inst = ProxyInstance.objects.filter(
            cluster=self.cluster, tendbclusterspiderext__spider_role=role, status=InstanceStatus.RUNNING
        )
        if not inst:
            raise InstanceNotExistException(_("集群{}不具有该角色「{}」的正常实例").format(self.cluster.name, role))
        if (
            role == TenDBClusterSpiderRole.SPIDER_SLAVE.value
            and inst.filter(storageinstance__is_stand_by=True).exists()
        ):
            return inst.filter(storageinstance__is_stand_by=True).first().ip_port
        return inst.first().ip_port

    @classmethod
    @transaction.atomic
    def clear_clusterentry(cls, cluster_id: int):
        cluster = Cluster.objects.get(id=cluster_id)
        clusterentry = cluster.clusterentry_set.filter(
            cluster_entry_type__in=[ClusterEntryType.DNS, ClusterEntryType.CLB],
            role=ClusterEntryRole.SLAVE_ENTRY.value,
        ).all()
        for ce in clusterentry:
            ce.delete(keep_parents=True)

    @staticmethod
    def get_remote_infos(insts: List[StorageInstance]):
        """获取remote信息，并补充分片信息"""
        remote_infos = defaultdict(list)
        for inst in insts:
            try:
                related = "as_ejector" if inst.instance_inner_role == InstanceInnerRole.MASTER else "as_receiver"
                shard_id = getattr(inst, related).all()[0].tendbclusterstorageset.shard_id
            except Exception:
                # 如果无法找到shard_id，则默认为-1。有可能实例处于restoring状态(比如集群容量变更时)
                shard_id = -1

            setattr(inst, "shard_id", shard_id)
            remote_infos[inst.instance_role].append(inst)
            # 如果实例是repeater 把对应的实例添加到new_remote_slave中
            if inst.instance_inner_role == InstanceInnerRole.REPEATER:
                # 在迁移的时候，repeater可能还没有和new slave建立联系，此时忽略
                if not hasattr(inst, "as_ejector") or not inst.as_ejector.first():
                    continue
                new_slave = getattr(inst, "as_ejector").first().receiver
                setattr(new_slave, "shard_id", shard_id)
                remote_infos["new_remote_slave"].append(new_slave)

        # 即存在new_remote_slave 需移除原remote_slave的实例
        for new_slave in remote_infos.get("new_remote_slave", []):
            if new_slave in remote_infos[InstanceRole.REMOTE_SLAVE.value]:
                remote_infos[InstanceRole.REMOTE_SLAVE.value].remove(new_slave)

        # 将-1分片放在最后，优先展示合法分片
        sort_func = lambda x: x.shard_id if x.shard_id >= 0 else float("inf")  # noqa: E731
        master_infos = sorted(remote_infos[InstanceRole.REMOTE_MASTER.value], key=sort_func)
        slave_infos = sorted(remote_infos[InstanceRole.REMOTE_SLAVE.value], key=sort_func)
        repeater_infos = []
        new_slave_infos = []
        if InstanceRole.REMOTE_REPEATER.value in remote_infos:
            repeater_infos = sorted(remote_infos[InstanceRole.REMOTE_REPEATER.value], key=sort_func)
        if "new_remote_slave" in remote_infos:
            new_slave_infos = sorted(remote_infos["new_remote_slave"], key=sort_func)
        return master_infos, slave_infos, repeater_infos, new_slave_infos
