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
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import HCM_DISK_CLASS_MAP
from backend.db_meta.models import Spec
from backend.db_services.dbresource.serializers import ResourceHcmReplenishSerializer
from backend.db_services.ipchooser.constants import BkOsType


class DiskCapacitySerializer(serializers.Serializer):
    mount_point = serializers.CharField(help_text=_("挂载点，如 /data"))
    size = serializers.IntegerField(min_value=1, help_text=_("指定容量，单位与规格一致"))


class HcmResourceReplenishItemSerializer(ResourceHcmReplenishSerializer):
    """MCP 资源补货明细：在现有补货参数上增加选填的指定机型、指定磁盘容量"""

    device_class = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_null=True,
        help_text=_("指定机型列表，取值须为规格绑定的机型；不传时沿用原机型选择规则"),
    )
    disk_capacities = DiskCapacitySerializer(
        many=True,
        required=False,
        allow_null=True,
        help_text=_("指定磁盘容量列表，每项按规格挂载点指定一个容量值；不传或未填写的挂载点沿用原规格"),
    )
    count = serializers.IntegerField(min_value=1, max_value=100, help_text=_("申请数量"))

    def to_internal_value(self, data):
        # 走标准字段校验，确保基础字段和新增字段的类型正确
        validated = serializers.Serializer.to_internal_value(self, data)
        try:
            spec = Spec.objects.get(spec_id=validated["spec_id"])
        except Spec.DoesNotExist:
            raise serializers.ValidationError({"spec_id": [_("规格{}不存在").format(validated["spec_id"])]})
        if not spec.enable:
            raise serializers.ValidationError({"spec_id": [_("规格{}已停用").format(validated["spec_id"])]})
        if spec.spec_cluster_type != validated["db_type"]:
            raise serializers.ValidationError(
                {"spec_id": [_("规格{}与数据库类型{}不匹配").format(validated["spec_id"], validated["db_type"])]}
            )

        errors = {}
        device_class = validated.get("device_class")
        if device_class is not None:
            if not device_class:
                errors["device_class"] = [_("指定机型不能传入空列表")]
            elif any(device not in (spec.device_class or []) for device in device_class):
                errors["device_class"] = [_("指定机型必须为规格绑定的机型：{}").format(spec.device_class)]
            else:
                validated["device_class"] = list(dict.fromkeys(device_class))

        disk_capacities = validated.get("disk_capacities")
        if disk_capacities is not None:
            storage_spec = {storage.get("mount_point"): storage for storage in (spec.storage_spec or [])}
            seen_mount_points = set()
            if not disk_capacities:
                errors["disk_capacities"] = [_("指定磁盘容量不能传入空列表")]
            for item in disk_capacities:
                mount_point, size = item["mount_point"], item["size"]
                storage = storage_spec.get(mount_point)
                if mount_point in seen_mount_points:
                    msg = _("挂载点{}重复填写").format(mount_point)
                elif not storage:
                    msg = _("挂载点{}未配置在所选规格上").format(mount_point)
                elif storage.get("min") is None or storage.get("max") is None:
                    msg = _("挂载点{}规格未配置容量范围").format(mount_point)
                elif storage.get("type") not in HCM_DISK_CLASS_MAP:
                    msg = _("挂载点{}磁盘类型{}不支持通过海磊指定容量").format(mount_point, storage.get("type"))
                elif not storage["min"] <= size <= storage["max"]:
                    msg = _("挂载点{}容量{}不在规格范围{}-{}内").format(mount_point, size, storage["min"], storage["max"])
                else:
                    seen_mount_points.add(mount_point)
                    continue
                errors.setdefault("disk_capacities", []).append(msg)
                seen_mount_points.add(mount_point)

        if errors:
            raise serializers.ValidationError(errors)

        for field in ("device_class", "disk_capacities"):
            if validated.get(field) is None:
                validated.pop(field, None)

        validated["os_type"] = BkOsType.db_type_to_os_type(validated["db_type"])
        validated["spec"] = spec.to_dict()
        # 资源申请到公共池对应组件
        validated["resource_type"] = validated["db_type"]
        if self.context.get("request"):
            validated["operator"] = self.context["request"].user.username
        return validated


class HcmResourceReplenishInputSerializer(serializers.Serializer):

    infos = serializers.ListSerializer(
        help_text=_("资源补货信息"), child=HcmResourceReplenishItemSerializer(), allow_empty=False
    )

    def to_internal_value(self, data):
        validated = super().to_internal_value(data)
        # MCP 补货统一入公共资源池，不允许通过入参指定专属业务
        for info in validated["infos"]:
            info["for_biz"] = 0
        return validated


class HcmResourceReplenishOutputSerializer(serializers.Serializer):
    record_id = serializers.IntegerField(help_text=_("补货记录ID"))
