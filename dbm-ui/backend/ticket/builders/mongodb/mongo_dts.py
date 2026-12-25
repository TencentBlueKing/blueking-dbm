# -*- coding: utf-8 -*-
"""MongoDB DTS（MongoShake）同步单据。执行机从长期复用池占槽，结束后只释放槽位。"""

import re

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.exec_host.allocator import ExecHostAllocator
from backend.exec_host.models import ExecHost, ExecHostStatus
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.flow.utils.mongodb.mongoshake_conf import (
    SOURCE_CONNECT_MODES,
    STOP_MODES,
    namespace_list,
    normalize_source_connect_mode,
    normalize_stop_mode,
)
from backend.flow.utils.mongodb.version_utils import compare_mongodb_versions
from backend.ticket import builders
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateDetailSerializer,
    BaseMongoDBTicketFlowBuilder,
    BaseMongoOperateFlowParamBuilder,
)
from backend.ticket.constants import TicketType

_DTS_CLUSTER_TYPES = (
    ClusterType.MongoReplicaSet.value,
    ClusterType.MongoShardedCluster.value,
)
_SOURCE_ROOT_ID_RE = re.compile(r"^[0-9a-f]{14}$")
_ACTIVE_EXEC_HOST = (ExecHostStatus.DEPLOYING.value, ExecHostStatus.RUNNING.value)


class _ExecHostSerializer(serializers.Serializer):
    ip = serializers.CharField(help_text=_("执行机 IP"), required=False, allow_blank=True, default="")


class MongoDBDtsDetailSerializer(BaseMongoDBOperateDetailSerializer):
    class DtsInfoSerializer(serializers.Serializer):
        source_cluster_id = serializers.IntegerField(help_text=_("源集群ID"))
        target_cluster_id = serializers.IntegerField(help_text=_("目标集群ID"))
        namespaces = serializers.ListField(
            help_text=_("同步命名空间（库或库.表，无通配）"),
            child=serializers.CharField(),
            required=False,
            default=list,
        )
        transform_namespace = serializers.CharField(
            help_text=_("命名空间映射"), required=False, allow_blank=True, default=""
        )
        source_connect_mode = serializers.ChoiceField(
            help_text=_("副本集源端连接模式；分片源固定直连各 shard backup"),
            choices=list(SOURCE_CONNECT_MODES),
            required=False,
            default="secondaryPreferred",
        )
        stop_mode = serializers.ChoiceField(
            help_text=_("auto 追平后自动停；manual 追平后人工确认再停"),
            choices=list(STOP_MODES),
            required=False,
            default="auto",
        )
        exec_host_id = serializers.IntegerField(help_text=_("指定执行机池中的机器，留空则按源集群自动分配"), required=False, allow_null=True)
        require_target_sharded = serializers.BooleanField(
            help_text=_("目标为分片时是否强制检查已 shardCollection，默认否"),
            required=False,
            default=False,
        )

        def validate(self, attrs):
            if attrs["source_cluster_id"] == attrs["target_cluster_id"]:
                raise serializers.ValidationError(_("源集群和目标集群不能相同"))
            try:
                namespace_list(attrs.get("namespaces") or [])
                normalize_source_connect_mode(attrs.get("source_connect_mode"))
                normalize_stop_mode(attrs.get("stop_mode"))
            except ValueError as err:
                raise serializers.ValidationError(str(err))
            return attrs

    infos = serializers.ListSerializer(help_text=_("DTS 同步信息"), child=DtsInfoSerializer(), allow_empty=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if len(attrs["infos"]) != 1:
            raise serializers.ValidationError(_("当前仅支持单条 DTS 任务"))
        info = attrs["infos"][0]
        cluster_ids = {info["source_cluster_id"], info["target_cluster_id"]}
        clusters = {c.id: c for c in Cluster.objects.filter(id__in=cluster_ids)}
        missing = cluster_ids - set(clusters)
        if missing:
            raise serializers.ValidationError(_("集群不存在: {}").format(",".join(map(str, missing))))
        src = clusters[info["source_cluster_id"]]
        dst = clusters[info["target_cluster_id"]]
        if src.cluster_type not in _DTS_CLUSTER_TYPES or dst.cluster_type not in _DTS_CLUSTER_TYPES:
            raise serializers.ValidationError(_("仅支持副本集与分片集群: {} -> {}").format(src.cluster_type, dst.cluster_type))
        try:
            if compare_mongodb_versions(dst.major_version, src.major_version) < 0:
                raise serializers.ValidationError(_("目标版本 {} 低于源版本 {}").format(dst.major_version, src.major_version))
        except ValueError as err:
            raise serializers.ValidationError(_("major_version 无效: {}").format(err))
        if src.bk_cloud_id != dst.bk_cloud_id:
            raise serializers.ValidationError(_("源与目标云区域不一致: {} vs {}").format(src.bk_cloud_id, dst.bk_cloud_id))
        exec_host_id = info.get("exec_host_id")
        if exec_host_id:
            job = ExecHost.objects.filter(id=exec_host_id, status__in=_ACTIVE_EXEC_HOST).first()
            if not job:
                raise serializers.ValidationError(_("执行机 id={} 不存在或未处于可用状态").format(exec_host_id))
            if job.bk_cloud_id != src.bk_cloud_id:
                raise serializers.ValidationError(_("执行机云区域与源集群不一致"))
        return attrs


class MongoDBDtsFlowParamBuilder(BaseMongoOperateFlowParamBuilder):
    controller = MongoDBController.mongo_dts


@builders.BuilderFactory.register(TicketType.MONGODB_DTS)
class MongoDBDtsFlowBuilder(BaseMongoDBTicketFlowBuilder):
    serializer = MongoDBDtsDetailSerializer
    inner_flow_builder = MongoDBDtsFlowParamBuilder
    inner_flow_name = _("MongoDB DTS 同步执行")

    @property
    def need_resource_pool(self):
        # 业务提单只从现有 ExecHost 池占槽，不走资源池申领。
        return False

    def post_callback(self):
        flow = self.ticket.current_flow()
        if flow:
            ExecHostAllocator.release_by_root_id(flow.flow_obj_id)


class MongoDBDtsCleanupDetailSerializer(BaseMongoDBOperateDetailSerializer):
    class CleanupInfoSerializer(serializers.Serializer):
        source_root_id = serializers.CharField(
            help_text=_("已结束的 DTS 流程 root_id（失败、撤销或完成）"), required=False, allow_blank=True
        )
        source_cluster_id = serializers.IntegerField(help_text=_("源集群ID"))
        target_cluster_id = serializers.IntegerField(help_text=_("目标集群ID"))
        exec_host_id = serializers.IntegerField(help_text=_("执行机 ID"), required=False, allow_null=True)
        exec_host = _ExecHostSerializer(help_text=_("执行机 IP（无 id 时）"), required=False)

    source_root_id = serializers.CharField(
        help_text=_("已结束的 DTS 流程 root_id（失败、撤销或完成）"), required=False, allow_blank=True
    )
    infos = serializers.ListSerializer(help_text=_("DTS 清理信息"), child=CleanupInfoSerializer(), allow_empty=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if len(attrs["infos"]) != 1:
            raise serializers.ValidationError(_("当前仅支持单条 DTS 清理任务"))
        root_id = (attrs.get("source_root_id") or "").strip()
        if not root_id:
            root_id = (attrs["infos"][0].get("source_root_id") or "").strip()
        if not root_id:
            raise serializers.ValidationError(_("source_root_id 必填"))
        if not _SOURCE_ROOT_ID_RE.match(root_id):
            raise serializers.ValidationError(_("source_root_id 格式无效，期望 ^[0-9a-f]{14}$"))
        attrs["source_root_id"] = root_id
        attrs["infos"][0]["source_root_id"] = root_id
        cluster_ids = {attrs["infos"][0]["source_cluster_id"], attrs["infos"][0]["target_cluster_id"]}
        found = set(Cluster.objects.filter(id__in=cluster_ids).values_list("id", flat=True))
        missing = cluster_ids - found
        if missing:
            raise serializers.ValidationError(_("集群不存在: {}").format(",".join(map(str, missing))))
        return attrs


class MongoDBDtsCleanupFlowParamBuilder(BaseMongoOperateFlowParamBuilder):
    controller = MongoDBController.mongo_dts_cleanup


@builders.BuilderFactory.register(TicketType.MONGODB_DTS_CLEANUP)
class MongoDBDtsCleanupFlowBuilder(BaseMongoDBTicketFlowBuilder):
    serializer = MongoDBDtsCleanupDetailSerializer
    inner_flow_builder = MongoDBDtsCleanupFlowParamBuilder
    inner_flow_name = _("MongoDB DTS 清理执行")
