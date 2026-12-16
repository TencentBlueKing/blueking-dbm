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
from dataclasses import asdict
from typing import Optional

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType
from backend.db_meta.exceptions import ClusterNotExistException
from backend.db_meta.models import Cluster, ClusterEntry
from backend.flow.consts import DnsOpType
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.plugins.components.collections.common.mysql_clb_manage import MySQLClbManageComponent
from backend.flow.plugins.components.collections.mysql.dns_manage import MySQLDnsManageComponent
from backend.flow.plugins.components.collections.mysql.mysql_db_meta import MySQLDBMetaComponent
from backend.flow.utils.dns_manage import get_clb_dns_target
from backend.flow.utils.mysql.mysql_act_dataclass import ClbKwargs, CreateDnsKwargs, DBMetaOPKwargs
from backend.flow.utils.mysql.mysql_db_meta import MySQLDBMeta


class SpiderClusterEnableFlow(object):
    def __init__(self, root_id: str, data: Optional[dict]):
        self.root_id = root_id
        self.data = data

    @staticmethod
    def __build_dns_entry_info(entry: ClusterEntry) -> Optional[dict]:
        """
        根据 ClusterEntry 构造需要恢复的 DNS 解析目标：
        - 若 forward_to 指向 CLB（含 CLBDNS 和绑定了 CLB 的主/从域名），解析到 clb_ip#clb_port
        - 否则解析到该入口绑定的 spider 实例列表
        """
        if entry.forward_to and entry.forward_to.cluster_entry_type == ClusterEntryType.CLB.value:
            return get_clb_dns_target(entry)

        instance_list = list(entry.proxyinstance_set.all())
        if not instance_list:
            return None
        return {
            "domain": entry.entry,
            "port": instance_list[0].port,
            "ips": [instance.machine.ip for instance in instance_list],
        }

    def __get_tendb_cluster_info(self, cluster_id: int, is_only_add_slave_domain: bool):
        """
        获取集群信息，主要获取需要恢复的域名解析目标（DNS / CLBDNS）
        """
        try:
            cluster = Cluster.objects.get(id=cluster_id, bk_biz_id=int(self.data["bk_biz_id"]))
        except Cluster.DoesNotExist:
            raise ClusterNotExistException(
                cluster_id=cluster_id, bk_biz_id=int(self.data["bk_biz_id"]), message=_("集群不存在")
            )

        dns_entry_types = [ClusterEntryType.DNS.value, ClusterEntryType.CLBDNS.value]
        master_dns_entries = []
        if not is_only_add_slave_domain:
            entry_list = ClusterEntry.objects.filter(
                cluster=cluster,
                cluster_entry_type__in=dns_entry_types,
                role=ClusterEntryRole.MASTER_ENTRY.value,
            ).select_related("forward_to")
            for entry in entry_list:
                entry_info = self.__build_dns_entry_info(entry)
                if entry_info:
                    master_dns_entries.append(entry_info)

        slave_dns_entries = []
        slave_entry_list = ClusterEntry.objects.filter(
            cluster=cluster,
            cluster_entry_type__in=dns_entry_types,
            role=ClusterEntryRole.SLAVE_ENTRY.value,
        ).select_related("forward_to")
        for entry in slave_entry_list:
            entry_info = self.__build_dns_entry_info(entry)
            if entry_info:
                slave_dns_entries.append(entry_info)

        return {
            "id": cluster_id,
            "bk_cloud_id": cluster.bk_cloud_id,
            "name": cluster.name,
            "master_dns_entries": master_dns_entries,
            "slave_dns_entries": slave_dns_entries,
        }

    def enable_spider_cluster_flow(self):
        """
        定义spider集群启用流程
        """
        spider_cluster_enable_pipeline = Builder(root_id=self.root_id, data=self.data)
        sub_pipelines = []

        # 多集群禁用时，循环加入禁用子流程
        for cluster_id in self.data["cluster_ids"]:
            cluster_info = self.__get_tendb_cluster_info(cluster_id, self.data["is_only_add_slave_domain"])
            sub_flow_context = copy.deepcopy(self.data)
            sub_flow_context.pop("cluster_ids")
            sub_flow_context.update(cluster_info)

            sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(sub_flow_context))

            if not self.data["is_only_add_slave_domain"]:
                acts_list = []
                for master_dns in cluster_info["master_dns_entries"]:
                    acts_list.append(
                        {
                            "act_name": _("添加集群域名"),
                            "act_component_code": MySQLDnsManageComponent.code,
                            "kwargs": asdict(
                                CreateDnsKwargs(
                                    bk_cloud_id=cluster_info["bk_cloud_id"],
                                    add_domain_name=master_dns["domain"],
                                    dns_op_exec_port=master_dns["port"],
                                    exec_ip=master_dns["ips"],
                                )
                            ),
                        }
                    )
                if acts_list:
                    sub_pipeline.add_parallel_acts(acts_list=acts_list)

            acts_list = []
            for slave_dns in cluster_info.get("slave_dns_entries", []):
                acts_list.append(
                    {
                        "act_name": _("添加从集群域名"),
                        "act_component_code": MySQLDnsManageComponent.code,
                        "kwargs": asdict(
                            CreateDnsKwargs(
                                bk_cloud_id=cluster_info["bk_cloud_id"],
                                add_domain_name=slave_dns["domain"],
                                dns_op_exec_port=slave_dns["port"],
                                exec_ip=slave_dns["ips"],
                            )
                        ),
                    }
                )
            # enable clb
            if self.data["is_only_add_slave_domain"]:
                cluster_enterys = ClusterEntry.objects.filter(
                    cluster__id=cluster_id,
                    cluster_entry_type=ClusterEntryType.CLB,
                    role=ClusterEntryRole.SLAVE_ENTRY.value,
                ).all()
            else:
                cluster_enterys = ClusterEntry.objects.filter(
                    cluster__id=cluster_id,
                    cluster_entry_type=ClusterEntryType.CLB,
                ).all()
            for ce in cluster_enterys:
                instance_list = list(ce.proxyinstance_set.all())
                if not instance_list:
                    continue
                acts_list.append(
                    {
                        "act_name": _("enable clb rs weight -> 10"),
                        "act_component_code": MySQLClbManageComponent.code,
                        "kwargs": asdict(
                            ClbKwargs(
                                clb_op_type=DnsOpType.CLB_ENABLE_RS.value,
                                clb_ip=ce.entry,
                                clb_op_exec_port=instance_list[0].port,
                                exec_ip=[instance.machine.ip for instance in instance_list],
                            )
                        ),
                    }
                )
            if acts_list:
                sub_pipeline.add_parallel_acts(acts_list=acts_list)

            sub_pipeline.add_act(
                act_name=_("集群变更ONLINE状态"),
                act_component_code=MySQLDBMetaComponent.code,
                kwargs=asdict(
                    DBMetaOPKwargs(
                        db_meta_class_func=MySQLDBMeta.mysql_cluster_online.__name__,
                        cluster=cluster_info,
                    )
                ),
            )

            sub_pipelines.append(
                sub_pipeline.build_sub_process(sub_name=_("启用spider集群[{}]").format(cluster_info["name"]))
            )

        spider_cluster_enable_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        spider_cluster_enable_pipeline.run_pipeline()
