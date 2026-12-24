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
import logging

from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _
from rest_framework import serializers

from backend.configuration.constants import DBPrivSecurityType
from backend.configuration.handlers.password import DBPasswordHandler
from backend.db_meta.enums import ClusterType
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.pulsar import PulsarController
from backend.ticket import builders
from backend.ticket.builders.common import constants
from backend.ticket.builders.common.base import DeployClusterTagsField, set_cloud_zone_list
from backend.ticket.builders.common.bigdata import BasePulsarTicketFlowBuilder, BigDataApplyDetailsSerializer
from backend.ticket.builders.common.constants import BigDataRole
from backend.ticket.constants import TicketType

logger = logging.getLogger("root")


def normalize_cloud_region(val) -> str:
    """将云地域规范化为真实地域标识，'default' 或空白统一视作未指定（随机）"""
    region = str(val or "").strip()
    return "" if region == "default" else region


def _parse_str_zone_list(raw_zones, role: str, field: str) -> list:
    if raw_zones is None:
        return []
    if not isinstance(raw_zones, list) or any(not isinstance(z, str) for z in raw_zones):
        raise serializers.ValidationError(_("角色{}的location_spec.{}必须是字符串列表").format(role, field))
    return list(dict.fromkeys(z.strip() for z in raw_zones if z.strip()))


def normalize_apply_role_location_spec(role: str, role_spec):
    """校验并规范化 Pulsar 部署单据单个角色的 location_spec，供普通提单与 MCP 共用"""
    if not isinstance(role_spec, dict):
        raise serializers.ValidationError(_("resource_spec[{}]必须是一个字典").format(role))

    raw_loc = role_spec.get("location_spec")
    if raw_loc is None:
        location_spec = {}
    elif isinstance(raw_loc, dict):
        location_spec = dict(raw_loc)
    else:
        raise serializers.ValidationError(_("角色{}的location_spec必须是一个字典").format(role))

    # 校验并清理已下线的园区口径字段，防止 city="default" 在下游 spec.py 中清空云地域约束
    raw_city = location_spec.get("city")
    if raw_city is not None and not isinstance(raw_city, str):
        raise serializers.ValidationError(_("角色{}的location_spec.city必须是字符串").format(role))
    legacy_city = (raw_city or "").strip()
    if (
        (legacy_city and legacy_city != "default")
        or location_spec.get("sub_zone_ids")
        or location_spec.get("include_or_exclue") is False
    ):
        raise serializers.ValidationError(
            _("角色{}的location_spec包含已下线的园区口径字段，请改用bk_cloud_region和bk_cloud_zone_list").format(role)
        )
    for legacy_field in ("city", "sub_zone_ids", "include_or_exclue"):
        location_spec.pop(legacy_field, None)

    raw_role_region = location_spec.get("bk_cloud_region")
    if raw_role_region is not None and not isinstance(raw_role_region, str):
        raise serializers.ValidationError(_("角色{}的location_spec.bk_cloud_region必须是字符串").format(role))
    raw_role_region = (raw_role_region or "").strip()

    role_zones = _parse_str_zone_list(location_spec.get("bk_cloud_zone_list"), role, "bk_cloud_zone_list")
    if role_zones:
        location_spec["bk_cloud_zone_list"] = role_zones
    else:
        location_spec.pop("bk_cloud_zone_list", None)

    # 新集群部署不支持排除可用区，与 MCP 口径保持一致；空列表按无约束清理
    exclude_zones = _parse_str_zone_list(
        location_spec.get("exclude_bk_cloud_zone_list"), role, "exclude_bk_cloud_zone_list"
    )
    if exclude_zones:
        raise serializers.ValidationError(
            _("角色{}的location_spec不支持指定exclude_bk_cloud_zone_list，请改用bk_cloud_region和bk_cloud_zone_list").format(role)
        )
    location_spec.pop("exclude_bk_cloud_zone_list", None)

    return location_spec, raw_role_region, role_zones


class PulsarApplyDetailSerializer(BigDataApplyDetailsSerializer):
    tags = DeployClusterTagsField()
    replication_num = serializers.IntegerField(help_text=_("副本数量"))
    partition_num = serializers.IntegerField(help_text=_("分区数量"))
    retention_hours = serializers.IntegerField(help_text=_("保留时长（小时）"))
    ack_quorum = serializers.IntegerField(help_text=_("至少写入成功副本数"))
    port = serializers.IntegerField(help_text=_("端口"))

    def validate(self, attrs):
        """
        pulsar上架限制:
        1. 主机角色互斥
        2. bookkeeper节点至少两台
        3. zookeeper节点需要三台
        4. broker节点至少1台
        5. 副本数量至少为2，且不超过bookkeeper数量
        6. 最小成功写入副本数量<=副本数量
        """

        # 前置校验 resource_spec 及各角色为字典，避免父类 format_bigdata_resource_spec 报 AttributeError
        if attrs.get("ip_source") == IpSource.RESOURCE_POOL and "resource_spec" in attrs:
            self._validate_resource_spec_structure(attrs["resource_spec"])

        # 判断主机角色是否互斥
        super().validate(attrs)
        replication_num = attrs["replication_num"]
        ack_quorum = attrs["replication_num"]

        # 判断域名
        super().validate_domain(ClusterType.Pulsar, attrs["cluster_name"], attrs["db_app_abbr"])

        # 判断bookkeeper节点是否至少为2台
        bookkeeper_node_count = self.get_node_count(attrs, BigDataRole.Pulsar.BOOKKEEPER.value)
        if bookkeeper_node_count < constants.PULSAR_BOOKKEEPER_MIN:
            raise serializers.ValidationError(_("bookkeeper节点数小于2台! 请保证bookkeeper的部署节点数至少为2"))

        # 判断zookeeper节点是3台
        zookeeper_node_count = self.get_node_count(attrs, BigDataRole.Pulsar.ZOOKEEPER.value)
        if zookeeper_node_count != constants.PULSAR_ZOOKEEPER_NEED:
            raise serializers.ValidationError(_("zookeeper节点数不为3台! 请保证zookeeper的部署节点数等于为3"))

        # 判断broker节点是1台
        broker_node_count = self.get_node_count(attrs, BigDataRole.Pulsar.BROKER.value)
        if broker_node_count < constants.PULSAR_BROKER_MIN:
            raise serializers.ValidationError(_("broker节点数小于1台! 请保证broker的部署节点数至少为1"))

        # 副本数量至少为2，且不超过bookkeeper数量
        if replication_num < constants.PULSAR_REPLICATION_NUM_MIN or replication_num > bookkeeper_node_count:
            raise serializers.ValidationError(_("请保证副本数量至少为2，且不超过bookkeeper数量"))

        if ack_quorum > replication_num:
            raise serializers.ValidationError(_("最小成功写入副本数量不得大于副本数量"))

        # 拦截顶层已废弃的 city_code，与 MCP 口径一致，避免旧调用方静默降级为随机地域部署
        city_code = str(attrs.get("city_code") or "").strip()
        if city_code and city_code != "default":
            raise serializers.ValidationError(_("city_code参数已废弃，请改用bk_cloud_region和bk_cloud_zone_list指定云地域与云可用区"))

        if attrs.get("ip_source") == IpSource.RESOURCE_POOL and isinstance(attrs.get("resource_spec"), dict):
            self._validate_and_sync_location_spec(attrs)
        elif attrs.get("ip_source") == IpSource.MANUAL_INPUT and normalize_cloud_region(attrs.get("bk_cloud_region")):
            raise serializers.ValidationError(_("手工录入主机模式不支持指定云地域"))

        return attrs

    @staticmethod
    def _validate_resource_spec_structure(resource_spec):
        if not isinstance(resource_spec, dict):
            raise serializers.ValidationError(_("resource_spec必须是一个字典"))
        for role, role_spec in resource_spec.items():
            if not isinstance(role_spec, dict):
                raise serializers.ValidationError(_("resource_spec[{}]必须是一个字典").format(role))

    @classmethod
    def _validate_and_sync_location_spec(cls, attrs):
        """校验并统一顶层 bk_cloud_region 与各角色 location_spec，避免选机约束与集群元数据不一致"""
        raw_top_region = str(attrs.get("bk_cloud_region") or "").strip()
        top_region = normalize_cloud_region(raw_top_region)

        parsed_roles = []
        has_any_manual_hosts = False
        for role, role_spec in attrs["resource_spec"].items():
            location_spec, raw_role_region, role_zones = normalize_apply_role_location_spec(role, role_spec)
            if role_spec.get("hosts"):
                has_any_manual_hosts = True
                if normalize_cloud_region(raw_role_region) or role_zones:
                    raise serializers.ValidationError(_("角色{}已手工指定hosts，不支持同时指定云地域或云可用区").format(role))
                role_spec["location_spec"] = location_spec
                continue
            parsed_roles.append((role, role_spec, location_spec, raw_role_region, role_zones))

        # 顶层未传 bk_cloud_region 时，若各角色给出了一致的非随机云地域，反推补齐顶层；若彼此冲突则拒绝
        if not raw_top_region:
            explicit_regions = {
                normalize_cloud_region(raw_role_region)
                for _role, _role_spec, _location_spec, raw_role_region, _role_zones in parsed_roles
                if raw_role_region
            }
            if len(explicit_regions) > 1:
                raise serializers.ValidationError(_("各角色的云地域配置不一致，请保持一致"))
            if len(explicit_regions) == 1:
                inferred = next(iter(explicit_regions))
                if inferred:
                    attrs["bk_cloud_region"] = inferred
                    raw_top_region = inferred
                    top_region = inferred

        if has_any_manual_hosts and top_region:
            raise serializers.ValidationError(_("存在手工指定hosts的角色时，不支持指定云地域或云可用区"))

        zone_sets = set()
        for role, role_spec, location_spec, raw_role_region, role_zones in parsed_roles:
            role_region = normalize_cloud_region(raw_role_region)
            if not raw_role_region:
                if top_region:
                    location_spec["bk_cloud_region"] = raw_top_region
            elif role_region != top_region:
                raise serializers.ValidationError(
                    _("角色{}的云地域({})与单据顶层云地域({})不一致").format(role, raw_role_region, raw_top_region or "default")
                )

            if role_zones and not top_region:
                raise serializers.ValidationError(_("指定云可用区时必须同时指定非default的云地域"))

            if has_any_manual_hosts and role_zones:
                raise serializers.ValidationError(_("存在手工指定hosts的角色时，不支持指定云可用区"))

            role_spec["location_spec"] = location_spec
            zone_sets.add(tuple(sorted(role_zones)))

        if len(zone_sets) > 1:
            raise serializers.ValidationError(_("各角色的云可用区配置不一致，请保持一致"))


class PulsarApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller = PulsarController.pulsar_apply_scene

    def format_ticket_data(self):
        # 补充云可用区数据
        set_cloud_zone_list(
            self.ticket_data, role=BigDataRole.Pulsar.BROKER.value, ticket_type=self.ticket.ticket_type
        )
        # TODO: 暂时先生成随机的账号密码
        self.ticket_data.update(
            {
                "username": get_random_string(8),
                "password": DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.PULSAR_PASSWORD),
                "domain": f"pulsar.{self.ticket_data['cluster_name']}.{self.ticket_data['db_app_abbr']}.db",
            }
        )


class PulsarApplyResourceParamBuilder(builders.ResourceApplyParamBuilder):
    pass


@builders.BuilderFactory.register(
    TicketType.PULSAR_APPLY, is_apply=True, cluster_type=ClusterType.Pulsar, resource_apply_v2=True
)
class PulsarApplyFlowBuilder(BasePulsarTicketFlowBuilder):
    serializer = PulsarApplyDetailSerializer
    inner_flow_builder = PulsarApplyFlowParamBuilder
    inner_flow_name = _("Pulsar 集群部署")
    resource_apply_builder = PulsarApplyResourceParamBuilder
