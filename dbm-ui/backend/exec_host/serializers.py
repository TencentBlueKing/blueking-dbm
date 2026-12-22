# -*- coding: utf-8 -*-
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostRegionGroup, ExecHostStatus


class ExecHostSerializer(serializers.ModelSerializer):
    free_slots = serializers.IntegerField(read_only=True)

    class Meta:
        model = ExecHost
        fields = (
            "id",
            "name",
            "bk_biz_id",
            "bk_cloud_id",
            "bk_host_id",
            "ip",
            "region",
            "bk_sub_zone",
            "bk_sub_zone_id",
            "status",
            "max_slots",
            "used_slots",
            "free_slots",
            "purpose",
            "remark",
            "creator",
            "create_at",
            "updater",
            "update_at",
        )


class ExecHostRegisterItemSerializer(serializers.Serializer):
    bk_host_id = serializers.IntegerField(help_text=_("主机 ID"), required=False)
    ip = serializers.IPAddressField(help_text=_("IP"), required=False)
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域 ID"), required=False)
    region = serializers.CharField(help_text=_("地域"), required=False, allow_blank=True)
    max_slots = serializers.IntegerField(help_text=_("最大并发槽位"), required=False, min_value=1)
    remark = serializers.CharField(help_text=_("备注"), required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs.get("bk_host_id") and not (attrs.get("ip") and attrs.get("bk_cloud_id") is not None):
            raise serializers.ValidationError(_("请提供 bk_host_id，或同时提供 ip 与 bk_cloud_id"))
        return attrs


class ExecHostBatchRegisterSerializer(serializers.Serializer):
    hosts = serializers.ListField(child=ExecHostRegisterItemSerializer(), allow_empty=False)


class ExecHostUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=ExecHostStatus.get_choices(), required=False)
    max_slots = serializers.IntegerField(required=False, min_value=1)
    region = serializers.CharField(required=False, allow_blank=True)
    remark = serializers.CharField(required=False, allow_blank=True)


class ExecHostRegionGroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExecHostRegionGroup
        fields = ("id", "name", "regions", "is_enabled", "creator", "create_at", "updater", "update_at")


class ExecHostLeaseSerializer(serializers.ModelSerializer):
    exec_ip = serializers.CharField(source="exec_host.ip", read_only=True)
    bk_cloud_id = serializers.IntegerField(source="exec_host.bk_cloud_id", read_only=True)

    class Meta:
        model = ExecHostLease
        fields = (
            "id",
            "exec_host",
            "exec_ip",
            "bk_cloud_id",
            "root_id",
            "ticket_id",
            "scene",
            "cluster_id",
            "status",
            "released_at",
            "create_at",
        )
