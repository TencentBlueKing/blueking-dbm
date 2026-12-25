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
import itertools

from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend import env
from backend.components.hcm.client import HCMApi
from backend.components.xwork.client import XworkApi
from backend.configuration.constants import DBType, SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.constants import INT_MAX
from backend.db_dirty.constants import MachineEventType
from backend.db_meta.enums import InstanceRole
from backend.db_meta.enums.spec import SpecClusterType, SpecMachineType
from backend.db_meta.models import Spec
from backend.db_meta.models.machine import DeviceClass, Machine
from backend.db_meta.models.tag import Tag
from backend.db_services.dbresource import mock
from backend.db_services.dbresource.constants import ResourceGroupByEnum, ResourceOperation
from backend.db_services.dbresource.mock import (
    RECOMMEND_SPEC_DATA,
    RESOURCE_LIST_DATA,
    RESOURCE_UPDATE_PARAMS,
    SPEC_DATA,
)
from backend.db_services.dbresource.models import ResourceReplenishRecord
from backend.db_services.ipchooser.constants import BkOsType, BkOsTypeCode
from backend.db_services.ipchooser.serializers.base import PaginationSer
from backend.exceptions import HostImportValidationError
from backend.ticket.builders.common.base import HostInfoSerializer
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.constants import (
    TICKET_FINISHED_STATUS_SET,
    TICKET_RUNNING_STATUS_SET,
    ReplenishTypeEnum,
    TicketStatus,
    TicketType,
)
from backend.ticket.models import Ticket


class ResourceImportSerializer(serializers.Serializer):
    class ResourceHostSerializer(serializers.Serializer):
        ip = serializers.CharField()
        host_id = serializers.IntegerField()
        bk_cloud_id = serializers.IntegerField()
        # 前端展示字段
        status = serializers.CharField(help_text=_("Agent状态"), required=False, default="")
        city_name = serializers.CharField(help_text=_("城市"), required=False, default="")
        sub_zone = serializers.CharField(help_text=_("园区"), required=False, default="")
        rack_id = serializers.CharField(help_text=_("机架"), required=False, default="")
        bk_os_name = serializers.CharField(help_text=_("操作系统"), required=False, default="")
        svr_device_class = serializers.CharField(help_text=_("机型"), required=False, default="")
        bk_cloud_name = serializers.CharField(help_text=_("云区域"), required=False, default="")

    for_biz = serializers.IntegerField(help_text=_("专属业务"))
    resource_type = serializers.CharField(help_text=_("专属DB"), allow_blank=True, allow_null=True)
    bk_biz_id = serializers.IntegerField(help_text=_("机器当前所属的业务id	"), default=env.DBA_APP_BK_BIZ_ID)
    hosts = serializers.ListSerializer(help_text=_("资源主机"), child=ResourceHostSerializer())
    labels = serializers.ListField(help_text=_("标签"), child=serializers.CharField(), required=False)
    return_resource = serializers.BooleanField(help_text=_("是否为退回资源"), required=False)
    os_type = serializers.CharField(required=False, default=BkOsTypeCode.LINUX)
    # 前端展示参数
    label_names = serializers.ListField(help_text=_("标签"), child=serializers.CharField(), required=False)

    def validate(self, attrs):
        error_groups = {}
        error_extra = {}
        # 如果主机存在元数据，则拒绝导入
        host_ids = [host["host_id"] for host in attrs["hosts"]]
        # 主机占用不区分业务和 DB 类型；失败单据可重试，仍占用主机。
        importing_host_ids = {
            host["host_id"]
            for hosts in Ticket.objects.filter(ticket_type=TicketType.RESOURCE_IMPORT)
            .exclude(status__in=TICKET_FINISHED_STATUS_SET)
            .values_list("details__hosts", flat=True)
            for host in (hosts or [])
        }
        importing_ips = [host["ip"] for host in attrs["hosts"] if host["host_id"] in importing_host_ids]
        if importing_ips:
            error_groups["importing_ticket"] = importing_ips

        exist_hosts = list(Machine.objects.filter(bk_host_id__in=host_ids).values_list("ip", flat=True))
        if exist_hosts:
            error_groups.setdefault("machine_exists", []).extend(exist_hosts)

        # 如果主机存在同云区域的重复IP，则拒绝导入
        ip_cloud_tuples = [(host["ip"], host["bk_cloud_id"]) for host in attrs["hosts"]]
        ips = [ip for ip, bk_cloud_id in ip_cloud_tuples]
        exist_hosts = list(Machine.objects.filter(ip__in=ips).values("ip", "bk_cloud_id"))
        for host in exist_hosts:
            if (host["ip"], host["bk_cloud_id"]) in ip_cloud_tuples:
                error_groups.setdefault("machine_exists", []).append(host["ip"])

        dissolved_switch = SystemSettings.get_setting_value(
            key=SystemSettingsEnum.HOST_DISSOLVED_SWITCH, default=False
        )
        host_to_fault_switch = SystemSettings.get_setting_value(
            key=SystemSettingsEnum.HOST_TO_FAULT_SWITCH, default=False
        )

        # 直连区域主机才进行uwork/xwork检查
        host_id__ip_map = {host["host_id"]: host["ip"] for host in attrs["hosts"] if host["bk_cloud_id"] == 0}
        host_ip__host_id_map = {host["ip"]: host["host_id"] for host in attrs["hosts"] if host["bk_cloud_id"] == 0}
        direct_host_ids = list(host_id__ip_map.keys())
        # 存在uwork或者是待裁撤主机，则不允许导入
        check_uwork = {} if not host_to_fault_switch else HCMApi.check_host_has_uwork(direct_host_ids)
        if check_uwork:
            ips = [host_id__ip_map[host_id] for host_id in check_uwork.keys()]
            error_groups.setdefault("uwork_xwork", []).extend(ips)

        check_xwork = {} if not host_to_fault_switch else XworkApi.check_xwork_list(host_ip__host_id_map)
        if check_xwork:
            ips = [host_id__ip_map[host_id] for host_id in check_xwork.keys()]
            error_groups.setdefault("uwork_xwork", []).extend(ips)

        check_dissolved = [] if not dissolved_switch else HCMApi.check_host_is_dissolved(direct_host_ids)
        if check_dissolved:
            ips = [host_id__ip_map[host_id] for host_id in check_dissolved]
            error_groups.setdefault("dissolved", []).extend(ips)

        # 存在正在运行的已下架主机处理单据，则不允许导入
        recycling_tickets = Ticket.objects.filter(
            ticket_type__in=[TicketType.RECYCLE_OLD_HOST, TicketType.RECYCLE_APPLY_HOST],
            status__in=TICKET_RUNNING_STATUS_SET,
        )
        recycling_map = {host["bk_host_id"]: t for t in recycling_tickets for host in t.details["recycle_hosts"]}
        conflict_hosts = set(host_ids) & recycling_map.keys()
        if conflict_hosts:
            host_id_ip_map = {host["host_id"]: host["ip"] for host in attrs["hosts"]}
            sorted_conflict_hosts = sorted(conflict_hosts, key=lambda host_id: host_id_ip_map[host_id])
            conflict_ips = [host_id_ip_map[host_id] for host_id in sorted_conflict_hosts]
            error_groups.setdefault("recycling_ticket", []).extend(conflict_ips)
            error_extra["recycling_ticket"] = {
                "tickets": [
                    {"id": recycling_map[host_id].id, "bk_biz_id": recycling_map[host_id].bk_biz_id}
                    for host_id in sorted_conflict_hosts
                ],
            }

        error_map = {
            "importing_ticket": _("主机正在导入中"),
            "machine_exists": _("主机已被 DBM 管理，无法重复导入"),
            "uwork_xwork": _("主机存在关联的 uwork/xwork 单据"),
            "dissolved": _("主机处于待裁撤状态"),
            "recycling_ticket": _("主机存在进行中的「已下架主机处理」单据"),
        }
        non_field_errors = []

        for error_type, ips in error_groups.items():
            error_info = {
                "message": error_map.get(error_type, error_type),
                "ips": ips if error_type == "recycling_ticket" else sorted(set(ips)),
            }
            error_info.update(error_extra.get(error_type, {}))
            non_field_errors.append(error_info)

        # 验证完统一抛出异常
        if error_groups:
            raise HostImportValidationError(non_field_errors)

        return attrs


class ResourceApplySerializer(serializers.Serializer):
    class HostDetailSerializer(serializers.Serializer):
        group_mark = serializers.CharField(help_text=_("分组类型"))
        device_class = serializers.ListField(help_text=_("机型"), child=serializers.CharField(), required=False)
        spec = serializers.DictField(help_text=_("cpu&mem参数"), required=False)
        storage_spec = serializers.ListField(help_text=_("磁盘参数"), child=serializers.DictField(), required=False)
        location_spec = serializers.DictField(help_text=_("位置匹配参数"), required=False)
        labels = serializers.ListField(help_text=_("标签"), required=False, child=serializers.CharField())
        affinity = serializers.CharField(help_text=_("亲和性"), required=False)
        count = serializers.IntegerField(help_text=_("数量"))

    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    resource_type = serializers.CharField(help_text=_("专属DB"), required=False, allow_null=True, allow_blank=True)
    for_biz_id = serializers.IntegerField(help_text=_("业务专属ID"), required=False)
    details = serializers.ListSerializer(help_text=_("资源申请参数"), child=HostDetailSerializer())
    event = serializers.CharField(help_text=_("资源池事件名，为空则不记录进出统计"), required=False, allow_blank=True)


class ResourceImportResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": ""}


class ResourceListSerializer(serializers.Serializer):
    for_biz = serializers.IntegerField(help_text=_("专属业务"), required=False)
    for_bizs = serializers.ListField(help_text=_("专属业务列表"), child=serializers.IntegerField(), required=False)
    resource_type = serializers.CharField(help_text=_("专属DB"), required=False, allow_null=True, allow_blank=True)
    resource_types = serializers.ListField(help_text=_("专属DB列表"), child=serializers.CharField(), required=False)
    device_class = serializers.CharField(help_text=_("机型"), required=False)
    hosts = serializers.CharField(help_text=_("主机IP列表"), required=False)
    bk_cloud_ids = serializers.CharField(help_text=_("云区域ID列表"), required=False)
    city = serializers.CharField(help_text=_("城市"), required=False)
    subzones = serializers.CharField(help_text=_("园区"), required=False)
    subzone_ids = serializers.CharField(help_text=_("园区ID"), required=False)

    os_type = serializers.CharField(help_text=_("操作系统类型"), required=False)
    os_names = serializers.CharField(help_text=_("操作系统版本"), required=False)
    cpu = serializers.CharField(help_text=_("cpu资源限制"), required=False)
    mem = serializers.CharField(help_text=_("内存资源限制"), required=False)
    disk = serializers.CharField(help_text=_("磁盘资源限制"), required=False)
    disk_type = serializers.CharField(help_text=_("磁盘类型"), required=False, allow_null=True, allow_blank=True)
    mount_point = serializers.CharField(help_text=_("磁盘挂载点"), required=False, allow_null=True, allow_blank=True)
    spec_id = serializers.IntegerField(help_text=_("过滤的规格ID"), required=False)

    agent_status = serializers.BooleanField(help_text=_("agent状态"), required=False)
    labels = serializers.CharField(help_text=_("标签列表id"), required=False)
    label_names = serializers.CharField(help_text=_("标签名称"), required=False)
    # 资源状态：Unused/FaultHazard/Dissolved 等，逗号分隔；不传则 db-resource 默认按 Unused 过滤
    status = serializers.CharField(help_text=_("资源状态"), required=False)

    limit = serializers.IntegerField(help_text=_("单页数量"))
    offset = serializers.IntegerField(help_text=_("偏移量"))
    ordering = serializers.CharField(help_text=_("排序字段，前缀 - 表示倒序"), required=False)
    headers = serializers.ListField(help_text=_("导出表头顺序"), child=serializers.DictField(), required=False)

    idle_days = serializers.IntegerField(help_text=_("闲置时长"), required=False)

    @staticmethod
    def format_fields(attrs, fields):
        # 用逗号方便前端URL渲染，这里统一转换为数组 or obj
        for field in fields:
            divider = "-" if field in ["cpu", "mem", "disk"] else ","

            if attrs.get(field):
                attrs[field] = attrs[field].split(divider)
                # bk_cloud_ids 要转换为int
                if field in ["bk_cloud_ids"]:
                    attrs[field] = list(map(int, attrs[field]))
                # cpu, mem, disk 需要转换为结构体
                elif field in ["mem"]:
                    attrs[field] = {
                        "min": int(attrs[field][0] or 0) * 1024,
                        "max": int(attrs[field][1] or INT_MAX) * 1024,
                    }
                elif field in ["cpu", "disk"]:
                    attrs[field] = {"min": int(attrs[field][0] or 0), "max": int(attrs[field][1] or INT_MAX)}

        # 根据标签名称拿到标签id去查询资源
        if attrs.get("label_names"):
            tag_ids = Tag.objects.filter(value__in=attrs["label_names"]).values_list("id", flat=True)
            tag_str_ids = [str(tag_id) for tag_id in tag_ids]
            attrs["labels"] = tag_str_ids

        # 城市如果是default, 则不需要传default
        if "default" in attrs.get("city", []):
            attrs["city"].remove("default")
            if not attrs["city"]:
                attrs.pop("city")

        spec_offset = SystemSettings.get_setting_value(SystemSettingsEnum.SPEC_OFFSET)
        # 转换规格查询参数
        if attrs.get("spec_id"):
            spec = Spec.objects.get(spec_id=attrs["spec_id"])
            attrs["storage_spec"] = [
                {
                    "mount_point": storage_spec["mount_point"],
                    "disk_type": "" if storage_spec["type"] == "ALL" else storage_spec["type"],
                    "min": storage_spec["min"] - spec_offset["disk"],
                    "max": storage_spec["max"],
                }
                for storage_spec in spec.storage_spec
            ]
            # 规格存在机型的时候，如果还选了机型搜索那就是取交集
            if spec.device_class:
                attrs["device_class"] = (
                    list(set(spec.device_class) & set(attrs.get("device_class", [])))
                    if attrs.get("device_class")
                    else spec.device_class
                )
            else:
                attrs["cpu"] = spec.cpu
                attrs["mem"] = {
                    "min": max(int(spec.mem["min"] * 1024 - spec_offset["mem"]), 0),
                    "max": int(spec.mem["max"] * 1024),
                }

        def replace_empty_value(value):
            if value == "__empty__":
                return ""
            elif isinstance(value, dict):
                for k in list(value.keys()):
                    value[k] = replace_empty_value(value[k])
                return value
            elif isinstance(value, list):
                return [replace_empty_value(item) for item in value]
            return value

        attrs = replace_empty_value(attrs)

        # 格式化agent参数
        attrs["gse_agent_alive"] = str(attrs.get("agent_status", "")).lower()

    @staticmethod
    def format_ordering(attrs):
        ordering = attrs.get("ordering", "").strip()
        if not ordering:
            return

        is_desc = ordering.startswith("-")
        order_by = ordering[1:] if is_desc else ordering
        if not order_by:
            raise serializers.ValidationError({"ordering": _("排序字段不能为空")})

        attrs["order_by"] = order_by
        attrs["order"] = "desc" if is_desc else "asc"

    def validate(self, attrs):
        self.format_fields(
            attrs,
            fields=[
                "device_class",
                "os_names",
                "hosts",
                "city",
                "subzones",
                "subzone_ids",
                "cpu",
                "mem",
                "disk",
                "bk_cloud_ids",
                "labels",
                "label_names",
                "status",
            ],
        )
        self.format_ordering(attrs)
        return attrs


class ResourceListResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": RESOURCE_LIST_DATA}


class SameSvrOwnerIpsSerializer(serializers.Serializer):
    bk_host_id = serializers.IntegerField(help_text=_("主机 ID"))


class ListDBAHostsSerializer(PaginationSer):
    search_content = serializers.CharField(
        label=_("模糊搜索内容（支持同时对`主机IP`/`主机名`/`操作系统`进行模糊搜索"), required=False, allow_blank=True
    )
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), required=False, default=env.DBA_APP_BK_BIZ_ID)
    operator = serializers.CharField(help_text=_("主要负责人"), required=False, allow_blank=True, allow_null=True)
    bk_svr_device_class_name = serializers.CharField(
        help_text=_("机型"), required=False, allow_blank=True, allow_null=True
    )
    bk_idc_city_name = serializers.CharField(help_text=_("地域"), required=False, allow_blank=True, allow_null=True)
    bk_sub_zone = serializers.CharField(
        help_text=_("园区"), required=False, allow_blank=True, max_length=64, allow_null=True
    )
    os_name = serializers.CharField(
        help_text=_("操作系统名称"), required=False, allow_blank=True, max_length=64, allow_null=True
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self.format_data(attrs)

        return attrs

    def format_data(self, data):
        data["page"] = {"start": data.pop("start", 0), "page_size": data.pop("page_size", 100)}

        # 构建 IP 过滤规则
        ip_rules = self._build_ip_rules(data.pop("search_content", ""))
        filter_rules = [ip_rules] if ip_rules else []

        # 构建其他字段过滤规则
        filter_rules.extend(self._build_field_rules(data))

        data["conditions"] = [{"all_rules": filter_rules}] if filter_rules else []

    @staticmethod
    def _build_ip_rules(ip_str):
        """构建 IP 的 OR 规则组

        Args:
           ip_str (str): 逗号分隔的 IP 地址字符串。

        """
        if not ip_str:
            return None

        ips = [ip.strip() for ip in ip_str.split(",") if ip.strip()]
        if not ips:
            return None

        return {
            "condition": "OR",
            "rules": [{"field": "bk_host_innerip", "operator": "equal", "value": ip} for ip in ips],
        }

    @staticmethod
    def _build_field_rules(data):
        """构建普通字段的筛选规则"""
        field_mapping = {
            "operator": "operator",
            "bk_svr_device_class_name": "bk_svr_device_cls_name",
            "bk_idc_city_name": "idc_city_name",
            "bk_sub_zone": "sub_zone",
            "os_name": "bk_os_name",
        }

        rules = []
        for src_field, dst_field in field_mapping.items():
            value = data.pop(src_field, "").strip()
            if value:
                rules.append({"field": dst_field, "operator": "equal", "value": value})
        return rules


class QueryDBAHostsSerializer(serializers.Serializer):
    bk_host_ids = serializers.CharField(help_text=_("主机ID列表(逗号分隔)"))


class ResourceConfirmSerializer(serializers.Serializer):
    request_id = serializers.CharField(help_text=_("资源申请的request_id"))
    host_ids = serializers.ListField(help_text=_("主机ID列表"), child=serializers.IntegerField())


class ResourceDeleteSerializer(serializers.Serializer):
    hosts = serializers.ListSerializer(help_text=_("主机列表"), child=HostInfoSerializer())
    event = serializers.ChoiceField(help_text=_("删除事件(移入故障池/撤销导入)"), choices=MachineEventType.get_choices())
    remark = serializers.CharField(help_text=_("备注"), required=False, default="")


class ResourceUpdateSerializer(serializers.Serializer):
    bk_host_ids = serializers.ListField(help_text=_("主机ID列表"), child=serializers.IntegerField())
    labels = serializers.ListField(help_text=_("标签"), required=False, child=serializers.CharField())
    for_biz = serializers.IntegerField(help_text=_("专用业务ID"), required=False)
    resource_type = serializers.CharField(help_text=_("专属DB"), allow_blank=True, allow_null=True, required=False)
    storage_device = serializers.JSONField(help_text=_("磁盘挂载点信息"), required=False)
    rack_id = serializers.CharField(help_text=_("机架ID"), required=False, allow_null=True, allow_blank=True)
    city_meta = serializers.JSONField(help_text=_("地域信息"), required=False)
    sub_zone_meta = serializers.JSONField(help_text=_("园区信息"), required=False)
    device_class = serializers.CharField(help_text=_("机型"), required=False)
    os_name = serializers.CharField(help_text=_("操作系统"), required=False)
    bk_biz_id = serializers.IntegerField(help_text=_("当前业务ID"), required=False)
    remark = serializers.ListField(help_text=_("备注"), required=False, child=serializers.DictField())
    update_type = serializers.CharField(help_text=_("更新类型"), required=False)
    host_id_ip_map = serializers.DictField(help_text=_("主机id,ip映射"), required=False)

    # def validate(self, attrs):
    #     machine_property = SystemSettings.get_setting_value(
    #         SystemSettingsEnum.MACHINE_PROPERTY.value, default=DEFAULT_MACHINE_PROPERTY
    #     )
    #     # 找出没有更新权限的字段
    #     unauthorized_fields = [
    #         self.fields[key].help_text for key in attrs.keys() if key in machine_property and not machine_property[key]
    #     ]
    #
    #     # 无权限字段抛出 ValidationError
    #     if unauthorized_fields:
    #         raise serializers.ValidationError(_("permission_error：没有更新属性：{}的权限").format(unauthorized_fields))
    #     return attrs

    class Meta:
        swagger_schema_fields = {"example": RESOURCE_UPDATE_PARAMS}


class QueryOperationListSerializer(serializers.Serializer):
    operation_type = serializers.ChoiceField(
        help_text=_("操作类型"), choices=ResourceOperation.get_choices(), required=False
    )

    ticket_ids = serializers.CharField(help_text=_("过滤的单据ID列表"), required=False)
    ticket_types = serializers.CharField(help_text=_("过滤的单据类型列表"), required=False)
    task_ids = serializers.CharField(help_text=_("过滤的任务ID列表"), required=False)
    ip_list = serializers.CharField(help_text=_("过滤IP列表"), required=False)
    ordering = serializers.CharField(max_length=255, help_text=_("排序字段"), default="-update_time")

    operator = serializers.CharField(help_text=_("操作者"), required=False)
    begin_time = DBTimezoneField(help_text=_("操作开始时间"), required=False)
    end_time = DBTimezoneField(help_text=_("操作结束时间"), required=False)
    status = serializers.ChoiceField(help_text=_("单据状态"), choices=TicketStatus.get_choices(), required=False)

    limit = serializers.IntegerField(help_text=_("分页大小"), required=False, default=10)
    offset = serializers.IntegerField(help_text=_("分页起始位置"), required=False, default=0)

    def validate_ordering(self, value):
        """验证排序字段是否合法。"""
        allowed_orderings = ["update_time", "-update_time", "total_count", "-total_count"]

        if value not in allowed_orderings:
            raise serializers.ValidationError(_("排序参数只能是 'update_time' 或 'total_count'。"))
        return value

    def validate(self, attrs):
        if attrs.get("ticket_ids"):
            attrs["bill_ids"] = attrs.pop("ticket_ids").split(",")

        if attrs.get("ticket_types"):
            attrs["bill_types"] = attrs.pop("ticket_types").split(",")

        if attrs.get("task_ids"):
            attrs["task_ids"] = attrs["task_ids"].split(",")

        if attrs.get("ip_list"):
            attrs["ip_list"] = attrs["ip_list"].split(",")

        if attrs.get("ordering"):
            attrs["orderby"] = attrs.pop("ordering")

        return attrs


class ResourceSummarySerializer(serializers.Serializer):
    # 聚合过滤字段
    db_type = serializers.CharField(help_text=_("db类型"))
    machine_type = serializers.ChoiceField(
        help_text=_("机器类型"), choices=SpecMachineType.get_choices(), required=False, default=""
    )
    cluster_type = serializers.ChoiceField(
        help_text=_("集群类型"), choices=SpecClusterType.get_choices(), required=False, default=""
    )
    spec_id_list = serializers.CharField(help_text=_("规格ID"), required=False, default="")
    enable_spec = serializers.BooleanField(help_text=_("仅聚合启用规格"), required=False, default=False)

    for_biz = serializers.IntegerField(help_text=_("专用业务ID"), required=False, default=0)
    city = serializers.CharField(help_text=_("城市名"), required=False, allow_blank=True)
    group_by = serializers.ChoiceField(help_text=_("聚合类型"), choices=ResourceGroupByEnum.get_choices())
    subzone_ids = serializers.CharField(help_text=_("园区"), required=False, default="")

    def validate(self, attrs):
        # 平铺列表字段
        attrs["subzone_ids"] = attrs["subzone_ids"].split(",") if attrs["subzone_ids"] else []
        attrs["spec_id_list"] = attrs["spec_id_list"].split(",") if attrs["spec_id_list"] else []
        attrs["spec_id_list"] = list(map(int, attrs["spec_id_list"]))
        # 把聚合过滤字段放在spec_param
        spec_param_fields = ["db_type", "machine_type", "cluster_type", "spec_id_list"]
        attrs["spec_param"] = {field: attrs.pop(field) for field in spec_param_fields}
        return attrs


class ResourceSummaryResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock.RESOURCE_SUMMARY_DATA}


class SpecSerializer(serializers.ModelSerializer):
    spec_db_type = serializers.SerializerMethodField(help_text=_("规格组件类型"))
    capacity = serializers.SerializerMethodField(help_text=_("规格容量"))
    tags = serializers.SerializerMethodField(help_text=_("规格标签"))

    class Meta:
        model = Spec
        fields = "__all__"
        read_only_fields = ("spec_id",) + model.AUDITED_FIELDS
        swagger_schema_fields = {"example": SPEC_DATA}

    def get_spec_db_type(self, obj):
        db_type = obj.spec_cluster_type
        return db_type

    def get_capacity(self, obj):
        return obj.capacity

    def get_tags(self, obj):
        return [tag.desc for tag in obj.tags.all()]

    def validate_valid_cpu_mem_disk(self, attrs):
        # 校验cpu,mem的值是int
        try:
            attrs["cpu"]["min"], attrs["cpu"]["max"] = int(attrs["cpu"]["min"]), int(attrs["cpu"]["max"])
            attrs["mem"]["min"], attrs["mem"]["max"] = float(attrs["mem"]["min"]), float(attrs["mem"]["max"])
            for storage in attrs["storage_spec"]:
                storage["max"], storage["min"] = int(storage["max"]), int(storage["min"])
                if storage["min"] > storage["max"]:
                    raise serializers.ValidationError(_("请保证磁盘的最小最大范围合理"))
        except ValueError:
            raise serializers.ValidationError(_("请保证CPU/MEM的取值为数字"))
        # 校验cpu, mem是正确的范围
        if attrs["cpu"]["min"] > attrs["cpu"]["max"] or attrs["mem"]["min"] > attrs["mem"]["max"]:
            raise serializers.ValidationError(_("请保证CPU/MEM的最小最大范围合理"))

    def validate_only_spec(self, attrs):
        # 校验规格的集群-角色-名字必须唯一
        unique_filter = (
            Q(spec_cluster_type=attrs["spec_cluster_type"])
            & Q(spec_machine_type=attrs["spec_machine_type"])
            & Q(spec_name=attrs["spec_name"])
        )
        specs = Spec.objects.filter(unique_filter)
        # 排除掉更新的情况
        if specs.count() and getattr(self.instance, "spec_id", 0) != specs.first().spec_id:
            raise serializers.ValidationError(_("已存在同名规格，请保证集群类型-规格类型-规格名称必须唯一"))

        unique_filter = (
            Q(spec_cluster_type=attrs["spec_cluster_type"])
            & Q(spec_machine_type=attrs["spec_machine_type"])
            & Q(cpu=attrs["cpu"])
            & Q(mem=attrs["mem"])
            & Q(device_class=attrs["device_class"])
            & Q(storage_spec=attrs["storage_spec"])
            & Q(instance_num=attrs.get("instance_num", 1))
        )
        specs = Spec.objects.filter(unique_filter)
        if specs.count() and getattr(self.instance, "spec_id", 0) != specs.first().spec_id:
            raise serializers.ValidationError(_("已存在同种规格配置，请不要在相同规格类型下重复录入"))

    def validate_data_points(self, attrs):
        """校验磁盘的录入"""
        standard_mount_points = ["/data", "/data1"]
        mount_points = [storage["mount_point"] for storage in attrs["storage_spec"]]
        # TenDBCluster 磁盘录入只能是/data or /data和/data1
        if (
            attrs["spec_cluster_type"] == SpecClusterType.TenDBCluster
            and attrs["spec_machine_type"] == SpecMachineType.BACKEND
        ):
            if not ("/data" in mount_points and set(mount_points).issubset(standard_mount_points)):
                raise serializers.ValidationError(
                    _("【{}】后端磁盘挂载点必须包含/data，可选/data1").format(attrs["spec_cluster_type"])
                )
        # TendisPlus/TendisSSD 磁盘必须包含/data，/data1可选
        if attrs["spec_machine_type"] in [
            SpecMachineType.TwemproxyTendisSSDInstance,
            SpecMachineType.TendisPredixyTendisplusCluster,
        ] and "/data" not in set(mount_points):
            raise serializers.ValidationError(_("【{}】后端磁盘挂载点必须包含/data").format(attrs["spec_machine_type"]))

    def validate(self, attrs):
        self.validate_valid_cpu_mem_disk(attrs)
        self.validate_only_spec(attrs)
        self.validate_data_points(attrs)
        return attrs


class DeleteSpecSerializer(serializers.Serializer):
    spec_ids = serializers.ListField(help_text=_("规格id列表"), child=serializers.IntegerField())

    class Meta:
        swagger_schema_fields = {"example": {"spec_ids": [1, 2, 3]}}


class SpecBatchUpdateSerializer(serializers.Serializer):
    spec_ids = serializers.ListField(help_text=_("规格id列表"), child=serializers.IntegerField())
    biz_scope = serializers.ListField(help_text=_("业务id列表"), child=serializers.IntegerField(), required=False)
    enable = serializers.BooleanField(help_text=_("是否启用"), required=False)

    def validate(self, attrs):
        if not any([key in attrs for key in ("biz_scope", "enable")]):
            raise serializers.ValidationError(_("至少需要提供一个可更新字段"))
        return attrs


class SpecNeedReplenishSerializer(serializers.Serializer):
    spec_ids = serializers.ListField(help_text=_("规格id列表"), child=serializers.IntegerField())
    need_replenish = serializers.BooleanField(help_text=_("是否需要补货"))


class VerifyDuplicatedSpecNameSerializer(serializers.Serializer):
    spec_cluster_type = serializers.ChoiceField(help_text=_("集群类型"), choices=SpecClusterType.get_choices())
    spec_machine_type = serializers.ChoiceField(help_text=_("机器类型"), choices=SpecMachineType.get_choices())
    spec_name = serializers.CharField(help_text=_("规格名称"))
    spec_id = serializers.IntegerField(help_text=_("规格ID(更新时传递)"), required=False)


class ListSubzonesSerializer(serializers.Serializer):
    citys = serializers.ListField(help_text=_("逻辑城市"), child=serializers.CharField())


class RecommendSpecSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=False)
    instance_id = serializers.IntegerField(help_text=_("实例ID"), required=False)
    role = serializers.ChoiceField(help_text=_("实例类型"), choices=InstanceRole.get_choices())


class RecommendResponseSpecSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": RECOMMEND_SPEC_DATA}


class QueryQPSRangeSerializer(serializers.Serializer):
    spec_cluster_type = serializers.ChoiceField(help_text=_("集群类型"), choices=SpecClusterType.get_choices())
    spec_machine_type = serializers.ChoiceField(help_text=_("角色类型"), choices=SpecMachineType.get_choices())
    capacity = serializers.FloatField(help_text=_("当前容量需求"))
    future_capacity = serializers.IntegerField(help_text=_("未来容量需求"), required=False)
    shard_num = serializers.IntegerField(help_text=_("所需分片数"), required=False, default=0)


class QueryQPSRangeResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": {"min": 100, "max": 10000}}


class FilterClusterSpecSerializer(QueryQPSRangeSerializer):
    qps = serializers.JSONField(help_text=_("qps范围"), required=False)


class FilterClusterSpecResponseSerializer(QueryQPSRangeSerializer):
    class Meta:
        swagger_schema_fields = {"example": ""}


class GetMountPointResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": ["/data", "/data1"]}


class GetDiskTypeResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": ["HDD", "SSD"]}


class SpecCountResourceSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    sub_zone_ids = serializers.ListField(
        help_text=_("云区域ID列表"), child=serializers.CharField(), required=False, default=[]
    )
    spec_ids = serializers.ListField(help_text=_("规格ID列表"), child=serializers.IntegerField())
    city = serializers.CharField(help_text=_("城市"), default="default", required=False)


class SpecCostEstimateSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(help_text=_("组件类型"), choices=DBType.get_choices())
    resource_spec = serializers.JSONField(help_text=_("部署规格"))


class SpecCountResourceResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": {"spec1": 10, "spec2": 10}}


class ListCvmDeviceClassSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceClass
        fields = "__all__"
        swagger_schema_fields = {"example": mock.DEVICE_CLASS_DATA}


class AppendHostLabelSerializer(serializers.Serializer):
    bk_host_ids = serializers.ListField(help_text=_("主机ID列表"), child=serializers.IntegerField())
    labels = serializers.ListField(help_text=_("追加标签列表"), child=serializers.CharField())
    bk_biz_id = serializers.IntegerField(help_text=_("当前业务ID"), required=False)
    remark = serializers.ListField(help_text=_("备注"), required=False, child=serializers.DictField())
    host_id_ip_map = serializers.DictField(help_text=_("主机id,ip映射"), required=False)


class CheckFaultHostsSerializer(serializers.Serializer):
    class CheckHostSerializer(serializers.Serializer):
        ip = serializers.CharField(help_text=_("ip"))
        bk_host_id = serializers.IntegerField(help_text=_("主机ID"))

    hosts = serializers.ListField(help_text=_("主机信息"), child=CheckHostSerializer())


class CalcResourceWaterLevelSerializer(serializers.Serializer):
    cache = serializers.BooleanField(help_text=_("是否获取缓存"), required=True)


class ResourceHcmReplenishSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(help_text=_("数据库类型"), choices=DBType.get_choices())
    spec_id = serializers.IntegerField(help_text=_("规格ID"))
    city = serializers.CharField(help_text=_("城市"))
    subzone = serializers.CharField(help_text=_("园区名称；传 'all' 表示海磊侧选择「可用区：全部，资源分布式方式：分 Campus（Camplus）生产」"))
    os_name = serializers.CharField(help_text=_("操作系统名称"))
    count = serializers.IntegerField(help_text=_("申请数量"))
    os_type = serializers.CharField(help_text=_("操作系统类型"), required=False)
    operator = serializers.CharField(help_text=_("操作人"), required=False)
    spec = serializers.JSONField(help_text=_("规格展示信息"), required=False)
    for_biz = serializers.IntegerField(help_text=_("业务ID"), required=False, default=0)
    resource_type = serializers.CharField(help_text=_("专属DB"), allow_blank=True, allow_null=True, required=False)

    def to_internal_value(self, data):
        data = super().to_representation(data)
        spec = Spec.objects.get(spec_id=data["spec_id"])
        data["os_type"] = BkOsType.db_type_to_os_type(data["db_type"])
        data["spec"] = spec.to_dict()
        # 资源申请到公共池对应组件
        data["resource_type"] = data["db_type"]
        if self.context.get("request"):
            data["operator"] = self.context["request"].user.username
        return data

    def validate(self, attrs):
        if not env.HCM_APIGW_DOMAIN:
            raise serializers.ValidationError(_("没有合法海磊域名，不支持主机资源补货"))
        return attrs


class CreateResourceReplenishSerializer(serializers.Serializer):
    infos = serializers.ListSerializer(help_text=_("资源补货信息"), child=ResourceHcmReplenishSerializer())
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    replenish_type = serializers.ChoiceField(help_text=_("补货类型"), choices=ReplenishTypeEnum.get_choices())
    remark = serializers.CharField(help_text=_("备注"), required=False, default="")


class ReplenishRecordSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField(help_text=_("状态"))

    class Meta:
        model = ResourceReplenishRecord
        fields = "__all__"

    @property
    def ticket_status_map(self):
        if hasattr(self, "_ticket_status_map"):
            return self._ticket_status_map

        ticket_ids = itertools.chain(*[r.ticket_ids for r in self.instance])
        status_list = Ticket.objects.filter(ticket_type=TicketType.RESOURCE_HCM_REPLENISH, id__in=ticket_ids).values(
            "id", "status"
        )
        self._ticket_status_map = {status["id"]: status["status"] for status in status_list}
        return self._ticket_status_map

    def get_status(self, obj):
        status_list = [self.ticket_status_map[ticket_id] for ticket_id in obj.ticket_ids]
        return status_list


class ListTicketApplyCountSerializer(serializers.Serializer):
    ticket_ids = serializers.CharField(help_text=_("单据ID(逗号分割)"))


class ExportReplenishTicketSerializer(serializers.Serializer):
    ticket_ids = serializers.ListField(help_text=_("单据ID列表"), child=serializers.IntegerField(), required=False)
    replenish_record_ids = serializers.ListField(
        help_text=_("补货记录ID列表"), child=serializers.IntegerField(), required=False
    )


class SetSpecReplenishRatioSerializer(serializers.Serializer):
    ratio_map = serializers.JSONField(help_text=_("补货比例映射"))

    class Meta:
        swagger_schema_fields = {"ratio_map": {1: 0.05, 2: 0.1}}


class BatchRetryReplenishTicketsSerializer(serializers.Serializer):
    replenish_record_id = serializers.IntegerField(help_text=_("补货记录ID"))
    ticket_ids = serializers.ListField(help_text=_("单据ID列表"), child=serializers.IntegerField(), required=False)


class InventoryFilterSerializer(serializers.Serializer):
    """库存统计公共筛选参数，字段与资源池 statistic/inventory 接口对齐，全部可选。"""

    hosts = serializers.ListField(help_text=_("主机IP列表"), child=serializers.CharField(), required=False)
    for_biz = serializers.IntegerField(help_text=_("专属业务"), required=False)
    resource_type = serializers.ListField(help_text=_("所属DB类型"), child=serializers.CharField(), required=False)
    city = serializers.ListField(help_text=_("地域"), child=serializers.CharField(), required=False)
    subzone_ids = serializers.ListField(help_text=_("园区ID"), child=serializers.CharField(), required=False)
    subzones = serializers.ListField(help_text=_("园区"), child=serializers.CharField(), required=False)
    bk_cloud_region = serializers.ListField(help_text=_("云地域"), child=serializers.CharField(), required=False)
    bk_cloud_zone_list = serializers.ListField(help_text=_("云可用区"), child=serializers.CharField(), required=False)
    spec_id = serializers.IntegerField(help_text=_("规格ID"), required=False)
    device_class = serializers.ListField(help_text=_("机型"), child=serializers.CharField(), required=False)
    labels = serializers.ListField(help_text=_("标签ID"), child=serializers.CharField(), required=False)
    cpu = serializers.JSONField(help_text=_("CPU 区间，如 4-16 或 {min,max}"), required=False)
    mem = serializers.JSONField(help_text=_("内存区间，如 8-64 或 {min,max}"), required=False)
    disk = serializers.JSONField(help_text=_("磁盘区间，如 100-500 或 {min,max}"), required=False)
    disk_type = serializers.CharField(help_text=_("磁盘类型"), required=False, allow_blank=True)
    mount_point = serializers.CharField(help_text=_("磁盘挂载点"), required=False, allow_blank=True)
    os_type = serializers.CharField(help_text=_("操作系统类型"), required=False, allow_blank=True)
    os_names = serializers.ListField(help_text=_("操作系统名称"), child=serializers.CharField(), required=False)
    bk_cloud_ids = serializers.ListField(help_text=_("云区域ID"), child=serializers.IntegerField(), required=False)
    agent_status = serializers.BooleanField(help_text=_("Agent状态"), required=False)

    def validate(self, attrs):
        # 未传字段不转发，避免把空值打到资源池接口
        return {key: value for key, value in attrs.items() if value is not None}


class InventoryOverviewSerializer(InventoryFilterSerializer):
    pass


class InventoryGroupsSerializer(InventoryFilterSerializer):
    group_by = serializers.ChoiceField(
        help_text=_("分组维度"),
        choices=[
            ("resource_type", _("所属DB类型")),
            ("city", _("地域")),
            ("sub_zone", _("可用区")),
            ("device_class", _("机型")),
            ("bk_cloud_region", _("云地域")),
            ("bk_cloud_zone", _("云可用区")),
        ],
    )
    # stat_time = serializers.CharField(
    #     help_text=_("进出统计起点，支持 RFC3339 / YYYY-MM-DD HH:MM:SS / YYYY-MM-DD / YYYY.MM.DD"),
    #     required=False,
    #     allow_blank=True,
    # )
    time_range = serializers.IntegerField(help_text=_("进出统计时间范围（天）"), required=False, default=30)


class InventoryOverviewResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock.INVENTORY_OVERVIEW_DATA}


class InventoryGroupsResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock.INVENTORY_GROUPS_DATA}
