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

from typing import Dict, List

from django.db import transaction
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.core.encrypt.constants import AsymmetricCipherConfigType
from backend.core.encrypt.handlers import AsymmetricHandler
from backend.db_meta import api
from backend.db_meta.api.cluster.base.handler import ClusterHandler
from backend.db_meta.api.db_module.version import get_layer_package_or_latest
from backend.db_meta.enums import (
    AccessLayer,
    ClusterType,
    InstanceInnerRole,
    InstancePhase,
    InstanceRole,
    InstanceStatus,
    MachineType,
)
from backend.db_meta.enums.extra_process_type import ExtraProcessType
from backend.db_meta.exceptions import InstanceNotExistException
from backend.db_meta.models import StorageInstance
from backend.db_meta.models.extra_process import ExtraProcessInstance
from backend.db_package.models import Package
from backend.db_services.dbbase.cluster.tags import add_cluster_tag_keys
from backend.flow.consts import MediumEnum
from backend.flow.engine.bamboo.scene.common.get_real_version import get_mysql_real_version, get_proxy_real_version
from backend.flow.utils.cc_manage import CcManage
from backend.flow.utils.mysql.mysql_module_operate import MysqlCCTopoOperator
from backend.flow.utils.tbinlogdumper.tbinlogdumper_module_operate import TBinlogDumperCCTopoOperator

from .others import add_slaves, delete_slaves


class TenDBHAClusterHandler(ClusterHandler):
    # 「必须」 集群类型
    cluster_type = ClusterType.TenDBHA

    @classmethod
    @transaction.atomic
    def create(
        cls,
        bk_biz_id: int,
        db_module_id: int,
        major_version: str,
        clusters: list,
        cluster_ip_dict: dict,
        creator: str,
        time_zone: str,
        bk_cloud_id: int,
        resource_spec: dict,
        disaster_tolerance_level: str,
        bk_cloud_region: str,
        cloud_zone_list: list,
    ):
        """「必须」创建集群,多实例录入方式"""

        # 录入机器
        machines = [
            {
                "ip": cluster_ip_dict["new_master_ip"],
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
                "spec_id": resource_spec[MachineType.BACKEND.value]["id"],
                "spec_config": resource_spec[MachineType.BACKEND.value],
            },
            {
                "ip": cluster_ip_dict["new_slave_ip"],
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.BACKEND.value,
                "spec_id": resource_spec[MachineType.BACKEND.value]["id"],
                "spec_config": resource_spec[MachineType.BACKEND.value],
            },
            {
                "ip": cluster_ip_dict["new_proxy_1_ip"],
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.PROXY.value,
                "spec_id": resource_spec[MachineType.PROXY.value]["id"],
                "spec_config": resource_spec[MachineType.PROXY.value],
            },
            {
                "ip": cluster_ip_dict["new_proxy_2_ip"],
                "bk_biz_id": int(bk_biz_id),
                "machine_type": MachineType.PROXY.value,
                "spec_id": resource_spec[MachineType.PROXY.value]["id"],
                "spec_config": resource_spec[MachineType.PROXY.value],
            },
        ]
        api.machine.create(machines=machines, creator=creator, bk_cloud_id=bk_cloud_id)

        # 录入机器对应的集群信息
        new_clusters = []
        mysql_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.STORAGE,
            version=major_version,
            pkg_type=MediumEnum.MySQL,
            db_type=DBType.MySQL,
        )
        proxy_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.PROXY,
            version=MediumEnum.Latest,
            pkg_type=MediumEnum.MySQLProxy,
            db_type=DBType.MySQL,
        )
        proxy_real_ver = get_proxy_real_version(proxy_pkg.name)
        mysql_real_ver = get_mysql_real_version(mysql_pkg.name)

        storage_objs = []
        proxy_objs = []
        for cluster in clusters:
            name = cluster["name"]
            immute_domain = cluster["master"]
            slave_domain = cluster["slave"]
            storages = [
                {
                    "ip": cluster_ip_dict["new_master_ip"],
                    "port": cluster["mysql_port"],
                    "instance_role": InstanceRole.BACKEND_MASTER.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": mysql_real_ver,  # 存储真正的版本号信息
                },
                {
                    "ip": cluster_ip_dict["new_slave_ip"],
                    "port": cluster["mysql_port"],
                    "instance_role": InstanceRole.BACKEND_SLAVE.value,
                    "is_stand_by": True,  # 标记实例属于切换组实例
                    "db_version": mysql_real_ver,  # 存储真正的版本号信息
                },
            ]
            proxies = [
                {
                    "ip": cluster_ip_dict["new_proxy_1_ip"],
                    "port": cluster["proxy_port"],
                    "version": proxy_real_ver,
                },
                {
                    "ip": cluster_ip_dict["new_proxy_2_ip"],
                    "port": cluster["proxy_port"],
                    "version": proxy_real_ver,
                },
            ]
            api.cluster.tendbha.create_precheck(bk_biz_id, name, immute_domain, db_module_id, slave_domain)
            storage_objs.extend(api.storage_instance.create(instances=storages, creator=creator, time_zone=time_zone))
            proxy_objs.extend(api.proxy_instance.create(proxies=proxies, creator=creator, time_zone=time_zone))
            c = api.cluster.tendbha.create(
                bk_biz_id=bk_biz_id,
                name=name,
                immute_domain=immute_domain,
                db_module_id=db_module_id,
                slave_domain=slave_domain,
                proxies=proxies,
                storages=storages,
                creator=creator,
                bk_cloud_id=bk_cloud_id,
                time_zone=time_zone,
                major_version=major_version,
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

        cc_topo_operator = MysqlCCTopoOperator(new_clusters)
        # mysql主机转移模块、添加对应的服务实例
        cc_topo_operator.transfer_instances_to_cluster_module(storage_objs)

        # proxy主机转移模块、添加对应的服务实例
        cc_topo_operator.transfer_instances_to_cluster_module(proxy_objs)

    @transaction.atomic
    def decommission(self):
        """「必须」下架集群"""
        api.cluster.tendbha.decommission_precheck(self.cluster)
        api.cluster.tendbha.decommission(self.cluster)

    def topo_graph(self):
        """「必须」提供集群关系拓扑图"""
        return api.cluster.tendbha.scan_cluster(self.cluster).to_dict()

    def add_slaves(self, slaves: List[Dict]):
        add_slaves(self.cluster, slaves)

    def delete_slaves(self, slaves: List[Dict]):
        delete_slaves(self.cluster, slaves)

    def get_remote_address(self, role=None) -> StorageInstance:
        """查询DRS访问远程数据库的地址"""
        if not role:
            return StorageInstance.objects.get(
                cluster=self.cluster, instance_inner_role=InstanceInnerRole.MASTER.value
            ).ip_port

        query_set = StorageInstance.objects.filter(
            cluster=self.cluster,
            instance_role=role,
            status=InstanceStatus.RUNNING.value,
            phase=InstancePhase.ONLINE.value,
        )
        if not query_set.exists():
            raise InstanceNotExistException(_("集群{}不具有该角色「{}」的正常实例").format(self.cluster.name, role))

        if role == InstanceRole.BACKEND_SLAVE.value and query_set.filter(is_stand_by=True).exists():
            return query_set.filter(is_stand_by=True).first().ip_port

        return query_set.first().ip_port

    @transaction.atomic
    def add_tbinlogdumper(self, add_confs: list):
        """
        添加TBinlogDumper实例的信息
        """
        master = self.cluster.storageinstance_set.get(instance_role=InstanceRole.BACKEND_MASTER)
        new_dumper_instance_ids = []
        new_tbinlogdumper = []
        for conf in add_confs:
            tbinlogdumper = ExtraProcessInstance(
                bk_biz_id=self.cluster.bk_biz_id,
                cluster_id=self.cluster.id,
                bk_cloud_id=self.cluster.bk_cloud_id,
                ip=conf.get("dumper_ip", master.machine.ip),
                proc_type=ExtraProcessType.TBINLOGDUMPER,
                version="",
                listen_port=conf["port"],
                extra_config={
                    "add_type": conf.get("add_type"),
                    "dumper_id": str(conf["dumper_id"]),
                    "area_name": str(conf["area_name"]),
                    "source_data_ip": conf.get("source_ip", master.machine.ip),
                    "source_data_port": conf.get("source_port", master.port),
                    "repl_tables": conf["repl_tables"],
                    "target_address": conf["target_address"],
                    "target_port": conf["target_port"],
                    "protocol_type": conf["protocol_type"],
                    "l5_modid": conf.get("l5_modid", 0),
                    "l5_cmdid": conf.get("l5_cmdid", 0),
                    "kafka_user": AsymmetricHandler.encrypt(
                        name=AsymmetricCipherConfigType.PASSWORD.value, content=conf.get("kafka_user", "")
                    ),
                    "kafka_pwd": AsymmetricHandler.encrypt(
                        name=AsymmetricCipherConfigType.PASSWORD.value, content=conf.get("kafka_pwd", "")
                    ),
                },
            )
            tbinlogdumper.save()
            new_dumper_instance_ids.append(tbinlogdumper.id)
            new_tbinlogdumper.append(tbinlogdumper)

        # 添加服务实例
        TBinlogDumperCCTopoOperator(cluster=self.cluster).create_tbinlogdumper_instances(new_tbinlogdumper)

        return new_dumper_instance_ids

    @transaction.atomic()
    def switch_tbinlogdumper_for_cluster(self, switch_ids: list):
        """
        切换TBinlogDumper实例的信息变更
        """
        master = self.cluster.storageinstance_set.get(instance_role=InstanceRole.BACKEND_MASTER)
        instances = ExtraProcessInstance.objects.filter(id__in=switch_ids)
        for inst in instances:
            # 删除旧的服务实例
            CcManage(bk_biz_id=inst.bk_biz_id, cluster_type=ClusterType.TenDBHA.value).delete_service_instance(
                bk_instance_ids=[inst.bk_instance_id]
            )

            inst.bk_cloud_id = master.machine.bk_cloud_id
            inst.ip = master.machine.ip
            inst.extra_config["source_data_ip"] = master.machine.ip
            inst.extra_config["source_data_port"] = master.port
            inst.save()

        # 创建新的服务实例
        TBinlogDumperCCTopoOperator(cluster=self.cluster).create_tbinlogdumper_instances(instances)

    @classmethod
    @transaction.atomic()
    def mysql_proxy_add(
        cls,
        bk_biz_id: int,
        bk_cloud_id: int,
        proxy: dict,
        proxy_ports: list,
        cluster_ids: list,
        created_by: str,
        target_proxy_pkg_id: int,
        template_proxy_ip: str = None,
    ):
        """
        添加proxy节点，添加相关元信息
        @param bk_biz_id: 业务id
        @param bk_cloud_id: 云区域id
        @param proxy: 新proxy
        @param proxy_ports: 待关联的proxy端口
        @param cluster_ids: 待关联的集群id列表
        @param created_by: 操作者
        @param target_proxy_pkg_id: 安装的proxy介质包ID
        @param template_proxy_ip: 模板proxy的ip
        """

        machines = [
            {
                "ip": proxy["ip"],
                "bk_biz_id": bk_biz_id,
                "machine_type": MachineType.PROXY.value,
                "spec_id": proxy["spec"]["id"],
                "spec_config": proxy["spec"],
            }
        ]

        proxy_pkg = Package.objects.get(id=target_proxy_pkg_id)
        proxy_real_ver = get_proxy_real_version(proxy_pkg.name)
        proxies = [{"ip": proxy["ip"], "port": proxy_port, "version": proxy_real_ver} for proxy_port in proxy_ports]

        # 初始化machine表
        api.machine.create(machines=machines, creator=created_by, bk_cloud_id=bk_cloud_id)

        # 初始化instance表
        api.proxy_instance.create(proxies=proxies, creator=created_by)

        # 关联相关信息
        api.cluster.tendbha.add_proxy(
            cluster_ids=cluster_ids, proxy_ip=proxy["ip"], template_proxy_ip=template_proxy_ip
        )

    @classmethod
    @transaction.atomic()
    def mysql_proxy_reduce(
        cls,
        cluster_ids: list,
        origin_proxy_ip: str,
    ):
        """
        回收proxy节点的相关元信息
        @param origin_proxy_ip: 新proxy机器ip
        @param cluster_ids: 待关联的集群id列表

        """

        # 删除相关信息
        api.cluster.tendbha.reduce_proxy(cluster_ids=cluster_ids, origin_proxy_ip=origin_proxy_ip)
