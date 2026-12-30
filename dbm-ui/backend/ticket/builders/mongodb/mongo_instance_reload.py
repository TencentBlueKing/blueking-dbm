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

import operator
from functools import reduce

from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.db_meta.models import ProxyInstance, StorageInstance
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.flow.utils.mongodb.restart_target_resolver import mongo_cluster_queryset, mongo_instance_querysets
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.constants import OperaObjType
from backend.ticket.builders.mongodb.base import BaseMongoDBOperateDetailSerializer, BaseMongoDBTicketFlowBuilder
from backend.ticket.constants import TicketType


def _instance_key(bk_host_id, port):
    return f"{bk_host_id}:{port}"


def _get_instance_cluster(instance, cluster_id=None):
    """Return the instance's prefetched MongoDB cluster, matching cluster_id when given."""
    for cluster in instance.cluster.all():
        if cluster_id is None or cluster.id == cluster_id:
            return cluster
    return None


def _instances_by_host(bk_host_ids, bk_biz_id):
    """Collect MongoDB storages and mongos proxies keyed by bk_host_id."""
    host_instances = {}
    for queryset in mongo_instance_querysets(bk_biz_id):
        instances = queryset.filter(machine__bk_host_id__in=bk_host_ids).order_by("machine__bk_host_id", "port")
        for instance in instances:
            host_instances.setdefault(instance.machine.bk_host_id, []).append(instance)
    return host_instances


def _instances_by_host_port(infos, bk_biz_id):
    """Collect MongoDB storages and mongos proxies keyed by bk_host_id:port."""
    instances_map = {}
    if not infos:
        return instances_map
    instance_filters = reduce(
        operator.or_, [Q(machine__bk_host_id=info["bk_host_id"], port=info["port"]) for info in infos]
    )
    for queryset in mongo_instance_querysets(bk_biz_id):
        for instance in queryset.filter(instance_filters):
            instances_map.setdefault(_instance_key(instance.machine.bk_host_id, instance.port), instance)
    return instances_map


def _clusters_with_instances(cluster_ids, bk_biz_id):
    """Return MongoDB clusters that have at least one instance, annotated with a sample instance role."""
    storages = StorageInstance.objects.filter(cluster=OuterRef("pk"))
    proxies = ProxyInstance.objects.filter(cluster=OuterRef("pk"))
    clusters = mongo_cluster_queryset(bk_biz_id, cluster_ids=cluster_ids).filter(Exists(storages) | Exists(proxies))
    return clusters.annotate(
        instance_role=Coalesce(
            Subquery(storages.order_by("machine__bk_host_id", "port").values("machine_type")[:1]),
            Subquery(proxies.order_by("machine__bk_host_id", "port").values("machine_type")[:1]),
        )
    )


def _validate_same_cloud(clusters):
    cloud_ids = {cluster.bk_cloud_id for cluster in clusters}
    if len(cloud_ids) > 1:
        raise serializers.ValidationError({"infos": _("同一张重启单据的目标必须位于同一云区域")})


def _fill_restart_info(info, instance, cluster):
    machine = instance.machine
    info.update(
        ip=machine.ip,
        role=instance.machine_type or machine.machine_type,
        bk_cloud_id=cluster.bk_cloud_id,
        db_version=cluster.major_version,
    )


def _match_instance_target(info, instances_map):
    instance = instances_map.get(_instance_key(info["bk_host_id"], info["port"]))
    if instance is None or instance.id != info.get("instance_id"):
        return None, None
    cluster = _get_instance_cluster(instance, info.get("cluster_id"))
    if cluster is None:
        return None, None
    return instance, cluster


class MongoDBInstanceReloadDetailSerializer(BaseMongoDBOperateDetailSerializer):
    class InstanceReloadDetailSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=False)
        bk_host_id = serializers.IntegerField(help_text=_("实例主机ID"), required=False)
        ip = serializers.CharField(help_text=_("IP地址"), required=False)
        instance_id = serializers.IntegerField(help_text=_("实例ID"), required=False)
        port = serializers.IntegerField(help_text=_("实例Port"), required=False)
        role = serializers.CharField(help_text=_("角色"), required=False)
        related_clusters = serializers.ListField(
            help_text=_("关联集群域名列表"),
            child=serializers.CharField(),
            required=False,
            default=list,
        )

    infos = serializers.ListSerializer(help_text=_("重启信息"), child=InstanceReloadDetailSerializer(), allow_empty=False)
    force = serializers.BooleanField(help_text=_("重启策略开关"), required=False, default=False)
    mongos_restart_concurrency = serializers.IntegerField(
        help_text=_("同一集群 mongos 重启并发数，默认 ceil(mongos 数量 / 3)"), required=False, min_value=1
    )
    serial_restart_mongos = serializers.BooleanField(help_text=_("串行重启同一集群的 mongos"), required=False)
    update_mongos_conf = serializers.BooleanField(help_text=_("重启时更新 mongos 配置"), required=False, default=True)
    target_select_mode = serializers.ChoiceField(
        help_text=_("目标选择模式"),
        choices=OperaObjType.get_choices(),
        default=OperaObjType.INSTANCE,
    )

    def validate(self, attrs):
        target_select_mode = attrs["target_select_mode"]
        required_fields_map = {
            OperaObjType.CLUSTER: ["cluster_id"],
            OperaObjType.MACHINE: ["bk_host_id", "ip"],
            OperaObjType.INSTANCE: ["cluster_id", "bk_host_id", "instance_id", "port"],
        }
        required_fields = required_fields_map[target_select_mode]

        for index, info in enumerate(attrs["infos"]):
            missing_fields = [field for field in required_fields if field not in info]
            if missing_fields:
                raise serializers.ValidationError(
                    {"infos": _("第{}项缺少必填字段: {}").format(index + 1, ", ".join(missing_fields))}
                )

        bk_biz_id = self.context.get("bk_biz_id")
        if not bk_biz_id:
            raise serializers.ValidationError({"infos": _("缺少业务 ID，无法校验重启目标")})
        bk_biz_id = int(bk_biz_id)
        if target_select_mode == OperaObjType.MACHINE:
            clusters = self._validate_machine_targets(attrs["infos"], bk_biz_id)
        elif target_select_mode == OperaObjType.INSTANCE:
            clusters = self._validate_instance_targets(attrs["infos"], bk_biz_id)
        else:
            clusters = self._validate_cluster_targets(attrs["infos"], bk_biz_id)
        _validate_same_cloud(clusters)

        return attrs

    @staticmethod
    def _validate_machine_targets(infos, bk_biz_id):
        bk_host_ids = [info["bk_host_id"] for info in infos]
        host_instances = _instances_by_host(bk_host_ids, bk_biz_id)
        missing_host_ids = [bk_host_id for bk_host_id in bk_host_ids if not host_instances.get(bk_host_id)]
        if missing_host_ids:
            raise serializers.ValidationError(
                {"infos": _("以下主机未找到 MongoDB 实例: {}").format(", ".join(map(str, missing_host_ids)))}
            )
        return [cluster for nodes in host_instances.values() for node in nodes for cluster in node.cluster.all()]

    @staticmethod
    def _validate_instance_targets(infos, bk_biz_id):
        instances_map = _instances_by_host_port(infos, bk_biz_id)
        clusters = []
        missing_instances = []
        for info in infos:
            instance, cluster = _match_instance_target(info, instances_map)
            if instance is None:
                missing_instances.append(_instance_key(info["bk_host_id"], info["port"]))
            else:
                clusters.append(cluster)
        if missing_instances:
            raise serializers.ValidationError(
                {"infos": _("以下实例未找到匹配的 MongoDB 实例: {}").format(", ".join(missing_instances))}
            )
        return clusters

    @staticmethod
    def _validate_cluster_targets(infos, bk_biz_id):
        cluster_ids = {info["cluster_id"] for info in infos}
        clusters = list(_clusters_with_instances(cluster_ids, bk_biz_id))
        missing_cluster_ids = sorted(cluster_ids - {cluster.id for cluster in clusters})
        if missing_cluster_ids:
            raise serializers.ValidationError(
                {"infos": _("以下集群未找到 MongoDB 实例: {}").format(", ".join(map(str, missing_cluster_ids)))}
            )
        return clusters


class MongoDBInstanceReloadFlowParamBuilder(builders.FlowParamBuilder):
    controller = MongoDBController.instance_restart

    def format_ticket_data(self):
        target_select_mode = self.ticket_data["target_select_mode"]
        if target_select_mode == OperaObjType.CLUSTER:
            self.format_cluster_ticket_data()
        elif target_select_mode == OperaObjType.MACHINE:
            self.format_machine_ticket_data()
        else:
            self.format_instance_ticket_data()

    def format_instance_ticket_data(self):
        instances_map = _instances_by_host_port(self.ticket_data["infos"], self.ticket.bk_biz_id)
        for info in self.ticket_data["infos"]:
            instance, cluster = _match_instance_target(info, instances_map)
            if instance is None:
                raise serializers.ValidationError(
                    _("实例 {}:{} 未找到 MongoDB 实例").format(info["bk_host_id"], info["port"])
                )
            _fill_restart_info(info, instance, cluster)

    def format_cluster_ticket_data(self):
        cluster_ids = {info["cluster_id"] for info in self.ticket_data["infos"]}
        clusters = {cluster.id: cluster for cluster in _clusters_with_instances(cluster_ids, self.ticket.bk_biz_id)}
        for info in self.ticket_data["infos"]:
            cluster = clusters.get(info["cluster_id"])
            if cluster is None:
                raise serializers.ValidationError(_("集群 {} 未找到 MongoDB 实例").format(info["cluster_id"]))
            info.update(role=cluster.instance_role, bk_cloud_id=cluster.bk_cloud_id, db_version=cluster.major_version)
            info.pop("port", None)

    def format_machine_ticket_data(self):
        bk_host_ids = [info["bk_host_id"] for info in self.ticket_data["infos"]]
        host_instances = _instances_by_host(bk_host_ids, self.ticket.bk_biz_id)

        missing_host_ids = []
        for info in self.ticket_data["infos"]:
            host_nodes = host_instances.get(info["bk_host_id"], [])
            if not host_nodes:
                missing_host_ids.append(info["bk_host_id"])
                info.pop("cluster_id", None)
                info.pop("port", None)
                continue

            _fill_restart_info(info, host_nodes[0], _get_instance_cluster(host_nodes[0]))
            info.pop("cluster_id", None)
            info.pop("port", None)

        if missing_host_ids:
            raise serializers.ValidationError(
                _("以下主机未找到 MongoDB 实例: {}").format(", ".join(map(str, missing_host_ids)))
            )


@builders.BuilderFactory.register(TicketType.MONGODB_INSTANCE_RELOAD, iam=ActionEnum.MONGODB_MANAGE)
class MongoDBInstanceReloadApplyFlowBuilder(BaseMongoDBTicketFlowBuilder):
    serializer = MongoDBInstanceReloadDetailSerializer
    inner_flow_builder = MongoDBInstanceReloadFlowParamBuilder
    inner_flow_name = _("MongoDB重启")
    need_patch_instance_details = True

    def patch_instance_details(self):
        """补充实例信息，包含 mongos 等 ProxyInstance。

        基类只查询 StorageInstance，而 mongos 保存在 ProxyInstance 中，并且两张表的实例 ID 可能相同。
        因此不能调用 super().patch_instance_details()，需要按主机和端口同时查询两类实例。
        """
        infos = [
            info
            for info in self.ticket.details.get("infos") or []
            if info.get("instance_id") and info.get("bk_host_id") and info.get("port") is not None
        ]
        if not infos:
            return
        instances_map = _instances_by_host_port(infos, self.ticket.bk_biz_id)
        instances = {}
        instances_by_host_port = {}
        for info in infos:
            key = _instance_key(info["bk_host_id"], info["port"])
            instance = instances_map.get(key)
            if instance is not None and instance.id == info["instance_id"]:
                desc = instance.simple_desc
                instances[instance.id] = desc
                instances_by_host_port[key] = desc
        self.ticket.details["instances"] = instances
        # StorageInstance 与 ProxyInstance 的 ID 可能重复，展示时优先按 主机:端口 取值
        self.ticket.details["instances_by_host_port"] = instances_by_host_port

    @property
    def need_itsm(self):
        # 自愈等自动链路可在 details 显式关闭审批；未设置时走单据流程配置
        if "need_itsm" in self.ticket.details:
            return bool(self.ticket.details["need_itsm"])
        return super().need_itsm

    @property
    def need_manual_confirm(self):
        if "need_manual_confirm" in self.ticket.details:
            return bool(self.ticket.details["need_manual_confirm"])
        return super().need_manual_confirm
