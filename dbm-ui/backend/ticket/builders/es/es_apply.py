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
from collections import defaultdict

from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import DBPrivSecurityType
from backend.configuration.handlers.password import DBPasswordHandler
from backend.db_meta.enums import ClusterType
from backend.db_services.dbbase.constants import ES_DEFAULT_PORT, IpSource
from backend.db_services.dbresource.apply_protocol import RANDOM_REGION
from backend.flow.engine.controller.es import EsController
from backend.ticket import builders
from backend.ticket.builders.common import constants
from backend.ticket.builders.common.base import DeployClusterTagsField, set_cloud_zone_list
from backend.ticket.builders.common.bigdata import BaseEsTicketFlowBuilder, BigDataApplyDetailsSerializer
from backend.ticket.builders.common.constants import BigDataRole
from backend.ticket.constants import TicketType

logger = logging.getLogger("root")


class EsApplyLocationMixin:
    def to_internal_value(self, data):
        attrs = super().to_internal_value(data)
        for field in ("region", "city_code"):
            if data.get(field) not in (None, "", RANDOM_REGION):
                raise serializers.ValidationError({field: _("已废弃，请改用 bk_cloud_region")})

        if attrs.get("ip_source", IpSource.RESOURCE_POOL) == IpSource.RESOURCE_POOL and "resource_spec" in attrs:
            self._sync_cloud_region(attrs)
        return attrs

    @staticmethod
    def _sync_cloud_region(attrs):
        """顶层和参与选机的角色共用一个地域；显式 default 不等同于遗漏。"""
        specs = attrs["resource_spec"]
        if not isinstance(specs, dict):
            raise serializers.ValidationError({"resource_spec": _("资源池规格必须是字典")})

        region = attrs.get("bk_cloud_region")
        normalized_specs = specs.copy()
        locations = {}
        for role, spec in specs.items():
            if not spec:
                continue
            if not isinstance(spec, dict):
                raise serializers.ValidationError({"resource_spec": _("角色 {} 的规格必须是字典").format(role)})
            if not spec.get("count"):
                continue
            location = spec.get("location_spec")
            if location is not None and not isinstance(location, dict):
                raise serializers.ValidationError({"resource_spec": _("角色 {} 的 location_spec 必须是字典").format(role)})
            location = dict(location or {})
            if location.pop("city", None) not in (None, "", RANDOM_REGION):
                raise serializers.ValidationError(
                    {"resource_spec": _("角色 {} 的 city 已废弃，请改用 bk_cloud_region").format(role)}
                )
            role_region = location.get("bk_cloud_region")
            if role_region is not None and not isinstance(role_region, str):
                raise serializers.ValidationError({"resource_spec": _("角色 {} 的云地域必须是字符串").format(role)})
            role_region = (role_region or "").strip()
            if region and role_region and role_region != region:
                raise serializers.ValidationError(
                    {"resource_spec": _("角色 {} 的云地域 {} 与 {} 冲突").format(role, role_region, region)}
                )
            region = region or role_region
            locations[role] = location

        for role, location in locations.items():
            if region:
                location["bk_cloud_region"] = region
            normalized_specs[role] = {**specs[role], "location_spec": location}
        attrs["resource_spec"] = normalized_specs
        if region:
            attrs["bk_cloud_region"] = region


class EsApplyDetailSerializer(EsApplyLocationMixin, BigDataApplyDetailsSerializer):
    city_code = None
    tags = DeployClusterTagsField()
    http_port = serializers.IntegerField(help_text=_("端口"), default=ES_DEFAULT_PORT)
    apply_clb = serializers.BooleanField(help_text=_("集群部署成功后是否创建CLB"), required=False, default=False)
    apply_polaris = serializers.BooleanField(help_text=_("集群部署成功后是否创建北极星"), required=False, default=False)

    def get_city_name(self, obj):
        if obj.get("city_code"):
            return super().get_city_name(obj)
        return obj.get("bk_cloud_region") or ""

    def validate(self, attrs):
        """
        es上架限制:
        1. 主机角色互斥
        2. master数量为>=3的奇数台，通常配置为三台
        3. hot/clod 至少存在一台
        """

        # 判断主机角色是否互斥
        super().validate(attrs)

        # 判断域名
        super().validate_domain(ClusterType.Es, attrs["cluster_name"], attrs["db_app_abbr"])

        # 判断master节点是否为3台
        master_node_count = self.get_node_count(attrs, BigDataRole.Es.MASTER.value)
        if not (master_node_count >= constants.ES_MASTER_NEED and (master_node_count & 1)):
            raise serializers.ValidationError(_("请保证master的部署节点至少为3，且为奇数"))

        # 保证在client存在情况下，存在hot/cold节点
        hot_node_count = self.get_node_count(attrs, BigDataRole.Es.HOT.value)
        cold_node_count = self.get_node_count(attrs, BigDataRole.Es.COLD.value)
        if not (hot_node_count + cold_node_count):
            raise serializers.ValidationError(_("请保证部署至少一台hot/cold节点"))

        return attrs


class EsApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller = EsController.es_apply_scene

    def format_ticket_data(self):
        """
        {
            "db_app_abbr": "blueking",
            "bk_biz_id": 2005000002,
            "bk_cloud_region": "default",
            "cluster_name": "cluster",
            "created_by": "admin",
            "db_version": "7.10.2",
            "http_port": 9200,
            "ip_source": "manual_input",
            "domain": "es.cluster_name.blueking.db",
            "nodes": {
                "client": [
                    {
                        "bk_cloud_id": 0,
                        "bk_host_id": 0,
                        "ip": "127.0.0.7"
                    }
                ],
                "cold": [
                    {
                        "bk_cloud_id": 0,
                        "bk_host_id": 0,
                        "instance_num": 1,
                        "ip": "127.0.0.2"
                    }
                ],
                "hot": [
                    {
                        "bk_cloud_id": 0,
                        "bk_host_id": 0,
                        "instance_num": 1,
                        "ip": "127.0.0.1"
                    }
                ],
                "master": [
                    {
                        "bk_cloud_id": 0,
                        "bk_host_id": 0,
                        "ip": "127.0.0.7"
                    }
                ]
            },
            "ticket_type": "ES_APPLY",
            "uid": 346
        }
        """
        set_cloud_zone_list(self.ticket_data, role=BigDataRole.Es.MASTER.value, ticket_type=self.ticket.ticket_type)
        self.ticket_data.update(
            {
                "username": get_random_string(8),
                "password": DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.ES_PASSWORD),
                "domain": f"es.{self.ticket_data['cluster_name']}.{self.ticket_data['db_app_abbr']}.db",
            }
        )


class EsApplyResourceParamBuilder(builders.ResourceApplyParamBuilder):
    @classmethod
    def fill_instance_num(cls, next_flow_data, ticket_data, nodes_key):
        """对es的hot和cold角色填充实例数"""
        for role in ["hot", "cold"]:
            if role not in next_flow_data[nodes_key]:
                continue

            resource_spec = ticket_data["resource_spec"][role]
            # 手动选择资源池主机，实例数已经填充
            instance_num_map = defaultdict(int)
            for host in resource_spec.get("hosts", []):
                instance_num_map[host["bk_host_id"]] = host["instance_num"]

            for node in next_flow_data["nodes"][role]:
                # 手动选择资源池主机，实例数已经填充
                node["instance_num"] = instance_num_map[node["bk_host_id"]] or resource_spec["instance_num"]

    def post_callback(self):
        next_flow = self.ticket.next_flow()
        self.fill_instance_num(next_flow.details["ticket_data"], self.ticket.details, nodes_key="nodes")
        next_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(
    TicketType.ES_APPLY, is_apply=True, cluster_type=ClusterType.Es, resource_apply_v2=True
)
class EsApplyFlowBuilder(BaseEsTicketFlowBuilder):
    serializer = EsApplyDetailSerializer
    inner_flow_builder = EsApplyFlowParamBuilder
    inner_flow_name = _("ES集群部署")
    resource_apply_builder = EsApplyResourceParamBuilder
