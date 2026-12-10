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

from datetime import datetime
from typing import Any, Dict, List

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_meta.enums import InstanceInnerRole
from backend.db_meta.models import Cluster, StorageInstance, StorageInstanceTuple, TenDBClusterStorageSet
from backend.flow.engine.controller.mysql import MySQLController
from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.constants import (
    MySQLChecksumTicketMode,
    MySQLDataRepairTriggerMode,
    TendbChecksumScope,
)
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.builders.mysql.base import BaseMySQLTicketFlowBuilder, DBTableField
from backend.ticket.builders.mysql.mysql_checksum import (
    MySQLChecksumFlowBuilder,
    MySQLChecksumFlowParamBuilder,
    MySQLDataRepairFlowParamBuilder,
)
from backend.ticket.builders.tendbcluster.base import TendbBaseOperateDetailSerializer
from backend.ticket.constants import TicketType
from backend.ticket.models import Flow
from backend.utils.time import str2datetime


class TendbChecksumDetailSerializer(TendbBaseOperateDetailSerializer):
    class DataRepairSerializer(serializers.Serializer):
        is_repair = serializers.BooleanField(help_text=_("是否修复"))
        mode = serializers.ChoiceField(help_text=_("数据校验后修复执行类型"), choices=MySQLChecksumTicketMode.get_choices())

    class ChecksumDataInfoSerializer(serializers.Serializer):
        class BackupInfoSerializer(serializers.Serializer):
            master = serializers.CharField(help_text=_("主库实例"), required=False, allow_null=True, allow_blank=True)
            slave = serializers.CharField(help_text=_("从库实例"), required=False, allow_null=True, allow_blank=True)
            db_patterns = serializers.ListField(help_text=_("匹配DB列表"), child=DBTableField(db_field=True))
            ignore_dbs = serializers.ListField(help_text=_("忽略DB列表"), child=DBTableField(db_field=True))
            table_patterns = serializers.ListField(help_text=_("匹配Table列表"), child=DBTableField())
            ignore_tables = serializers.ListField(help_text=_("忽略Table列表"), child=DBTableField())

        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        checksum_scope = serializers.ChoiceField(help_text=_("校验范围"), choices=TendbChecksumScope.get_choices())
        backup_infos = serializers.ListSerializer(help_text=_("备份信息"), child=BackupInfoSerializer())
        repl_table = serializers.CharField(help_text=_("校验结果表名"), default=None, required=False, allow_blank=True)

    data_repair = DataRepairSerializer(help_text=_("数据修复信息"))
    runtime_hour = serializers.IntegerField(help_text=_("超时时间"))
    timing = DBTimezoneField(help_text=_("定时触发时间"))
    infos = serializers.ListField(help_text=_("全备信息列表"), child=ChecksumDataInfoSerializer())
    is_sync_non_innodb = serializers.BooleanField(help_text=_("非innodb表是否修复"), required=False, default=False)
    need_manual_confirm = serializers.BooleanField(help_text=_("是否需要人工确认"), default=False)

    def validate(self, attrs):
        attrs = super(TendbBaseOperateDetailSerializer, self).validate(attrs)
        # 库表选择校验
        super().validate_checksum_database_selector(attrs)

        # 校验定时时间不能早于当前时间
        if attrs.get("need_manual_confirm") is False:
            if str2datetime(attrs["timing"]) < datetime.now(timezone.utc):
                raise serializers.ValidationError(_("定时时间必须晚于当前时间"))

        return attrs


class TendbChecksumParamBuilder(MySQLChecksumFlowParamBuilder):
    controller = SpiderController.spider_checksum

    def _get_backup_table_info(self, backup_info):
        return {
            "db_patterns": backup_info["db_patterns"],
            "ignore_dbs": backup_info["ignore_dbs"],
            "table_patterns": backup_info["table_patterns"],
            "ignore_tables": backup_info["ignore_tables"],
        }

    def _get_instance_related_info(self, inst):
        return {
            "id": inst.id,
            "ip": inst.machine.ip,
            "port": inst.port,
            "instance_inner_role": inst.instance_inner_role,
        }

    def fetch_cluster_shard_infos(self, cluster, backup_table_info):
        storage_set = TenDBClusterStorageSet.objects.select_related("storage_instance_tuple").filter(cluster=cluster)
        # 获取所有从节点信息
        ejector_ids = [shard.storage_instance_tuple.ejector for shard in storage_set]
        all_slaves = StorageInstanceTuple.objects.filter(ejector__in=ejector_ids)

        # 构建 master 到 slave list 的字典映射
        master_to_slaves_map = {}
        for slave in all_slaves:
            ejector = slave.ejector
            if ejector not in master_to_slaves_map:
                master_to_slaves_map[ejector] = []
            master_to_slaves_map[ejector].append(slave.receiver)

        shard_infos = []
        for shard in storage_set:
            # 获取主节点相关信息
            ejector = shard.storage_instance_tuple.ejector
            master = self._get_instance_related_info(ejector)

            # 使用映射获取从节点相关信息
            slaves = master_to_slaves_map.get(ejector, [])
            slave_info = [self._get_instance_related_info(slave) for slave in slaves]

            shard_info = {"shard_id": shard.shard_id, "master": master, "slaves": slave_info, **backup_table_info}
            shard_infos.append(shard_info)

        return shard_infos

    def fetch_instance_shard_infos(self, cluster, master, slave, backup_table_info):
        master_inst = (
            StorageInstance.find_insts_by_addresses([master]).prefetch_related("as_receiver__ejector").first()
        )
        slave_insts = StorageInstance.find_insts_by_addresses(slave.split(",")).prefetch_related(
            "as_receiver__ejector"
        )
        inst_tuple = master_inst.as_ejector.first()
        master_info = self._get_instance_related_info(master_inst)
        slave_info = [self._get_instance_related_info(slave) for slave in slave_insts]
        # 如果master是repeater角色，需获取旧主机的分片信息
        if master_inst.instance_inner_role == InstanceInnerRole.REPEATER.value:
            shard_id = master_inst.as_receiver.get().ejector.as_ejector.first().tendbclusterstorageset.shard_id
        else:
            shard_id = inst_tuple.tendbclusterstorageset.shard_id
        shard_info = {
            "shard_id": shard_id,
            "master": master_info,
            "slaves": slave_info,
            **backup_table_info,
        }

        return shard_info

    def format_ticket_data(self):
        cluster_ids = [info["cluster_id"] for info in self.ticket_data["infos"]]
        cluster_id__cluster_map = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}
        for info in self.ticket_data["infos"]:
            cluster = cluster_id__cluster_map[info["cluster_id"]]

            # 如果校验范围为全库，则查询所有的分片信息。 否则根据实例查询对应分片信息
            if info["checksum_scope"] == TendbChecksumScope.ALL:
                backup_table_info = self._get_backup_table_info(info["backup_infos"][0])
                shard_infos = self.fetch_cluster_shard_infos(cluster, backup_table_info)
            else:
                shard_infos: List[Dict[str, Any]] = []
                for backup_info in info["backup_infos"]:
                    backup_table_info = self._get_backup_table_info(backup_info)
                    sub_shard_info = self.fetch_instance_shard_infos(
                        cluster, backup_info["master"], backup_info["slave"], backup_table_info
                    )
                    shard_infos.append(sub_shard_info)

            # 填充校验的分片信息，填充时区，域名和云区域
            info["shards"] = shard_infos
            info["time_zone"] = cluster.time_zone
            info["immute_domain"] = cluster.immute_domain
            info["bk_cloud_id"] = cluster.bk_cloud_id

    def make_repair_data(self, data_repair_name):
        """构造数据修复的数据"""

        # 获取每个实例的数据校验结果
        consistent_list = self.ticket_data["is_consistent_list"]
        slave_address_list = list(consistent_list.keys())
        slaves = StorageInstance.find_insts_by_addresses(addresses=slave_address_list)
        data_repair_infos = [
            {
                "cluster_id": slave.cluster.first().id,
                "master": self._get_instance_related_info(slave.as_receiver.first().ejector),
                "slaves": [
                    {**self._get_instance_related_info(slave), "is_consistent": consistent_list[slave.ip_port]}
                ],
            }
            for slave in slaves
        ]

        # 获取数据修复的flow
        table_sync_flow = Flow.objects.get(ticket=self.ticket, details__controller_info__func_name=data_repair_name)

        # 更新校验表和触发类型
        table_sync_flow.details["ticket_data"].update(
            checksum_table=self.ticket_data["checksum_table"],
            trigger_type=MySQLDataRepairTriggerMode.MANUAL.value,
            infos=data_repair_infos,
        )
        table_sync_flow.save(update_fields=["details"])

    def post_callback(self):
        """根据数据校验的结果，填充上下文信息给数据修复"""
        if self.skip_data_repair(MySQLController.mysql_pt_table_sync_scene.__name__, TicketType.TENDBCLUSTER_CHECKSUM):
            return

        self.make_repair_data(MySQLController.mysql_pt_table_sync_scene.__name__)


class TendbChecksumPauseParamBuilder(builders.PauseParamBuilder):
    """TendbCluster 数据修复人工确认执行的单据参数"""

    def format(self):
        self.params["pause_type"] = TicketType.TENDBCLUSTER_CHECKSUM


class TendbDataRepairFlowParamBuilder(MySQLDataRepairFlowParamBuilder):
    """TendbCluster 数据修复执行的单据参数"""

    pass


@builders.BuilderFactory.register(TicketType.TENDBCLUSTER_CHECKSUM, iam=ActionEnum.TENDBCLUSTER_MANAGE)
class TendbChecksumFlowBuilder(MySQLChecksumFlowBuilder):
    group = DBType.TenDBCluster.value
    serializer = TendbChecksumDetailSerializer
    # 流程构造类
    checksum_flow_builder = TendbChecksumParamBuilder
    pause_flow_builder = TendbChecksumPauseParamBuilder
    data_repair_flow_builder = TendbDataRepairFlowParamBuilder
    editable_need_itsm = False
    editable_need_manual_confirm = False
    conditional_need_manual_confirm = True

    def patch_ticket_detail(self):
        BaseMySQLTicketFlowBuilder.patch_ticket_detail(self)
        self.ticket.details["trigger_time"] = self.ticket.details["timing"]
        self.ticket.save(update_fields=["details"])

    @property
    def need_manual_confirm(self):
        """是否需要人工确认节点。后续默认从单据配置表获取。子类可覆写，覆写以后editable为False"""
        return self.ticket.details.get("need_manual_confirm")

    @property
    def need_timer(self):
        return not self.ticket.details.get("need_manual_confirm")

    @property
    def need_itsm(self):
        return True

    def custom_ticket_flows(self):
        return super().custom_ticket_flows()

    @classmethod
    def describe_ticket_flows(cls, flow_config_map):
        return super().describe_ticket_flows(flow_config_map)
