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

from backend.db_meta.enums.comm import RedisVerUpdateNodeType
from backend.flow.engine.controller.redis import RedisController
from backend.flow.utils.redis.redis_package_resolver import (
    RedisUpgradeTargetError,
    compare_db_version,
    is_compatible_upgrade_engine,
    resolve_ticket_upgrade_targets,
)
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import ParamValidateSerializerMixin, TicketBaseValidateSerializerMixin
from backend.ticket.builders.redis.base import BaseRedisTicketFlowBuilder
from backend.ticket.constants import TicketType


class RedisVersionUpdateDetailSerializer(
    TicketBaseValidateSerializerMixin, ParamValidateSerializerMixin, serializers.Serializer
):
    class UpdateInfoSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        slave_current_versions = serializers.ListField(
            help_text=_("当前从节点版本信息"), child=serializers.CharField(), required=False
        )
        node_type = serializers.ChoiceField(help_text=_("节点类型"), choices=RedisVerUpdateNodeType.get_choices())
        current_versions = serializers.ListField(help_text=_("当前版本列表"), child=serializers.CharField())
        target_versions = serializers.ListField(
            help_text=_("目标版本信息: [{ip, db_version_id}], version_name 由后台按 db_version_id 写回"),
            child=serializers.JSONField(),
        )

    infos = serializers.ListField(help_text=_("版本升级信息"), child=UpdateInfoSerializer())
    update_type = serializers.CharField(help_text=_("更新类型"), required=False)

    def to_representation(self, details):
        return details

    def validate_version_update(self, attrs):
        for info in attrs["infos"]:
            # 校验当前版本不能和目标版本一致
            if info["target_version"] in info["current_versions"]:
                raise serializers.ValidationError(_("当前版本不能和目标版本{}一致").format(info["current_versions"]))

    @staticmethod
    def validate_backend_targets(attrs, db_versions):
        """
        Backend 目标版本与 current_versions 同引擎, 且不能低于全部当前版本;
        按 IP 的不降级校验在 Flow 预检中做(混合版本集群里部分 IP 可能本就落后)
        """
        for info in attrs["infos"]:
            if info["node_type"] != RedisVerUpdateNodeType.Backend.value:
                continue
            current_versions = info["current_versions"]
            if not current_versions:
                raise serializers.ValidationError(_("当前版本列表不能为空"))
            for db_version_id in {t["db_version_id"] for t in info["target_versions"]}:
                db_version = db_versions[db_version_id]
                if any(not is_compatible_upgrade_engine(db_version, v) for v in current_versions):
                    raise serializers.ValidationError(
                        _(
                            "当前版本 {} 与目标版本 {} 不支持在线跨引擎升级"
                            "(仅 Redis 7.4 以下可升级到 Valkey, Redis 7.4 及以上与 Valkey 回退 Redis 请使用 DTS 数据迁移)"
                        ).format(sorted(current_versions), db_version.name)
                    )
                if all(compare_db_version(db_version, v) == -1 for v in current_versions):
                    raise serializers.ValidationError(
                        _("目标版本 {} 低于当前版本 {}, 不支持降级").format(db_version.name, sorted(current_versions))
                    )

    def validate(self, attrs):
        # 暂时去掉对版本校验，允许同版本升级
        # self.validate_version_update(attrs)
        try:
            db_versions = resolve_ticket_upgrade_targets(attrs["infos"], require_enabled=True)
        except RedisUpgradeTargetError as e:
            raise serializers.ValidationError(str(e))
        self.validate_backend_targets(attrs, db_versions)
        attrs = super().validate(attrs)
        attrs = super().validated_params(attrs=attrs)
        return attrs


class RedisVersionUpdateFlowParamBuilder(builders.FlowParamBuilder):
    controller = RedisController.redis_cluster_version_update_online

    def format_ticket_data(self):
        pass


@builders.BuilderFactory.register(TicketType.REDIS_VERSION_UPDATE_ONLINE, iam=ActionEnum.REDIS_MANAGE)
class RedisVersionUpdateFlowBuilder(BaseRedisTicketFlowBuilder):
    serializer = RedisVersionUpdateDetailSerializer
    inner_flow_builder = RedisVersionUpdateFlowParamBuilder
    inner_flow_name = _("redis 集群版本升级")
