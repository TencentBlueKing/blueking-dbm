# -*- coding: utf-8 -*-
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from backend.bk_web.swagger import common_swagger_auto_schema
from backend.bk_web.viewsets import AuditedModelViewSet, SystemViewSet
from backend.exec_host.meta import resolve_host_meta
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostRegionGroup, ExecHostStatus
from backend.exec_host.serializers import (
    ExecHostBatchRegisterSerializer,
    ExecHostLeaseSerializer,
    ExecHostRegionGroupSerializer,
    ExecHostSerializer,
    ExecHostUpdateSerializer,
)
from backend.iam_app.dataclass import ActionEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission

SWAGGER_TAG = _("执行机池")


class ExecHostViewSet(AuditedModelViewSet):
    queryset = ExecHost.objects.all().order_by("bk_cloud_id", "region", "ip")
    serializer_class = ExecHostSerializer
    default_permission_class = [ResourceActionPermission([ActionEnum.PLATFORM_MANAGE])]
    pagination_class = None
    filter_fields = {
        "bk_cloud_id": ["exact"],
        "region": ["exact", "icontains"],
        "status": ["exact"],
        "ip": ["exact", "icontains"],
    }

    def get_serializer_class(self):
        if self.action == "batch_register":
            return ExecHostBatchRegisterSerializer
        if self.action == "partial_update":
            return ExecHostUpdateSerializer
        return super().get_serializer_class()

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return Response(ExecHostSerializer(queryset, many=True).data)

    @common_swagger_auto_schema(operation_summary=_("批量注册执行机"), tags=[SWAGGER_TAG])
    @action(methods=["POST"], detail=False, serializer_class=ExecHostBatchRegisterSerializer)
    def batch_register(self, request, *args, **kwargs):
        username = request.user.username
        created = []
        hosts = self.params_validate(ExecHostBatchRegisterSerializer)["hosts"]
        with transaction.atomic():
            for item in hosts:
                meta = resolve_host_meta(
                    bk_host_id=item.get("bk_host_id"),
                    ip=item.get("ip"),
                    bk_cloud_id=item.get("bk_cloud_id"),
                )
                region = item.get("region") or meta["region"]
                host = (
                    ExecHost.objects.select_for_update()
                    .filter(bk_host_id=meta["bk_host_id"])
                    .exclude(status=ExecHostStatus.DESTROYED.value)
                    .first()
                )
                if not host:
                    host = (
                        ExecHost.objects.select_for_update()
                        .filter(ip=meta["ip"], bk_cloud_id=meta["bk_cloud_id"])
                        .exclude(status=ExecHostStatus.DESTROYED.value)
                        .first()
                    )
                if host:
                    if "max_slots" in item and item["max_slots"] < host.used_slots:
                        raise serializers.ValidationError(_("max_slots 不能小于当前已占用槽位"))
                    host.bk_host_id = meta["bk_host_id"]
                    host.bk_cloud_id = meta["bk_cloud_id"]
                    host.ip = meta["ip"]
                    host.region = region or ""
                    host.bk_sub_zone = meta["bk_sub_zone"]
                    host.bk_sub_zone_id = meta["bk_sub_zone_id"]
                    host.updater = username
                    if "max_slots" in item:
                        host.max_slots = item["max_slots"]
                    if "remark" in item:
                        host.remark = item["remark"]
                    if not host.name:
                        host.name = meta["ip"]
                    host.save()
                else:
                    host = ExecHost.objects.create(
                        name=meta["ip"],
                        creator=username,
                        bk_host_id=meta["bk_host_id"],
                        bk_cloud_id=meta["bk_cloud_id"],
                        ip=meta["ip"],
                        region=region or "",
                        bk_sub_zone=meta["bk_sub_zone"],
                        bk_sub_zone_id=meta["bk_sub_zone_id"],
                        status=ExecHostStatus.RUNNING.value,
                        max_slots=item.get("max_slots") or 4,
                        remark=item.get("remark") or "",
                        updater=username,
                    )
                created.append(ExecHostSerializer(host).data)
        return Response(created)

    @common_swagger_auto_schema(operation_summary=_("更新执行机"), tags=[SWAGGER_TAG])
    def partial_update(self, request, *args, **kwargs):
        host = self.get_object()
        serializer = ExecHostUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "max_slots" in data and data["max_slots"] < host.used_slots:
            return Response({"detail": _("max_slots 不能小于当前已占用槽位")}, status=400)
        for field in ("status", "max_slots", "region", "remark"):
            if field in data:
                setattr(host, field, data[field])
        host.updater = request.user.username
        host.save()
        return Response(ExecHostSerializer(host).data)

    @common_swagger_auto_schema(operation_summary=_("查询槽位占用"), tags=[SWAGGER_TAG])
    @action(methods=["GET"], detail=True)
    def leases(self, request, *args, **kwargs):
        host = self.get_object()
        leases = ExecHostLease.objects.filter(exec_host=host).order_by("-id")
        return Response(ExecHostLeaseSerializer(leases, many=True).data)

    @common_swagger_auto_schema(operation_summary=_("从存量中心机导入"), tags=[SWAGGER_TAG])
    @action(methods=["POST"], detail=False)
    def import_from_extension(self, request, *args, **kwargs):
        from backend.exec_host.register import import_centers_from_db_extension

        result = import_centers_from_db_extension(username=request.user.username)
        return Response(result)


class ExecHostRegionGroupViewSet(AuditedModelViewSet):
    queryset = ExecHostRegionGroup.objects.all().order_by("id")
    serializer_class = ExecHostRegionGroupSerializer
    default_permission_class = [ResourceActionPermission([ActionEnum.PLATFORM_MANAGE])]
    pagination_class = None

    def list(self, request, *args, **kwargs):
        return Response(ExecHostRegionGroupSerializer(self.get_queryset(), many=True).data)

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user.username, updater=self.request.user.username)

    def perform_update(self, serializer):
        serializer.save(updater=self.request.user.username)


class ExecHostLeaseViewSet(SystemViewSet):
    queryset = ExecHostLease.objects.select_related("exec_host").all().order_by("-id")
    serializer_class = ExecHostLeaseSerializer
    default_permission_class = [ResourceActionPermission([ActionEnum.PLATFORM_MANAGE])]
    pagination_class = None

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        status = request.query_params.get("status")
        root_id = request.query_params.get("root_id")
        if status:
            queryset = queryset.filter(status=status)
        else:
            queryset = queryset.filter(status=ExecHostLeaseStatus.ACQUIRED.value)
        if root_id:
            queryset = queryset.filter(root_id=root_id)
        return Response(ExecHostLeaseSerializer(queryset, many=True).data)
