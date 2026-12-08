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
from collections import Counter
from datetime import datetime

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from backend.bk_web.swagger import common_swagger_auto_schema
from backend.bk_web.viewsets import SystemViewSet
from backend.db_services.taskflow.stuck_doctor import StuckFlowDoctor
from backend.db_services.taskflow.stuck_doctor_types import SAFE_RECOVERY_KINDS

logger = logging.getLogger("root")


class SuperuserPermission(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_superuser)


class OptionsSerializer(serializers.Serializer):
    stuck_seconds = serializers.IntegerField(default=600, min_value=600, max_value=604800)


class NodeSerializer(OptionsSerializer):
    any_id = serializers.CharField(max_length=64)


class RecoverySerializer(NodeSerializer):
    dry_run = serializers.BooleanField(default=True)
    kinds = serializers.ListField(
        child=serializers.ChoiceField(choices=SAFE_RECOVERY_KINDS),
        default=list(SAFE_RECOVERY_KINDS),
        allow_empty=False,
    )


class ScanSerializer(OptionsSerializer):
    start = serializers.CharField()
    end = serializers.CharField()

    def validate(self, attrs):
        try:
            start = datetime.strptime(attrs["start"], "%Y-%m-%d %H:%M")
            end = datetime.strptime(attrs["end"], "%Y-%m-%d %H:%M")
        except ValueError:
            raise serializers.ValidationError(_("时间格式应为北京时间 YYYY-MM-DD HH:MM"))
        if start > end:
            raise serializers.ValidationError(_("开始时间不能晚于结束时间"))
        return attrs


class BatchSerializer(OptionsSerializer):
    root_ids = serializers.ListField(child=serializers.CharField(max_length=64), min_length=1, max_length=100)
    dry_run = serializers.BooleanField(default=True)


class StuckDoctorViewSet(SystemViewSet):
    default_permission_class = [SuperuserPermission()]
    serializer_class = NodeSerializer

    def _params(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    @common_swagger_auto_schema(operation_summary=_("流程卡住诊断"), tags=["taskflow"])
    @action(methods=["POST"], detail=False)
    def diagnose(self, request):
        params = self._params(request)
        return Response(StuckFlowDoctor(params["stuck_seconds"]).diagnose(params["any_id"]))

    @common_swagger_auto_schema(operation_summary=_("流程诊断汇总"), tags=["taskflow"])
    @action(methods=["POST"], detail=False)
    def summary(self, request):
        params = self._params(request)
        rows = StuckFlowDoctor(params["stuck_seconds"]).summary(params["any_id"])
        counts = Counter((row["action"][0] if row["action"] else None, row["verdict"].split("，")[0]) for row in rows)
        return Response(
            dict(
                rows=rows,
                groups=[
                    dict(action=kind, verdict=verdict, count=count) for (kind, verdict), count in counts.most_common()
                ],
            )
        )

    @common_swagger_auto_schema(operation_summary=_("预览或恢复卡住流程"), tags=["taskflow"])
    @action(methods=["POST"], detail=False, serializer_class=RecoverySerializer)
    def recover(self, request):
        params = self._params(request)
        logger.info(_("流程恢复接口 operator=%s params=%s"), request.user.username, params)
        report = StuckFlowDoctor(params["stuck_seconds"]).recover(
            params["any_id"], params["dry_run"], tuple(params["kinds"])
        )
        return Response(report.to_dict())

    @common_swagger_auto_schema(operation_summary=_("按心跳时间窗口扫描流程"), tags=["taskflow"])
    @action(methods=["POST"], detail=False, serializer_class=ScanSerializer)
    def scan(self, request):
        params = self._params(request)
        messages = []
        # 同时返回人工核查说明，避免仅返回自动恢复计划遗漏人工处理项。
        service = StuckFlowDoctor(
            params["stuck_seconds"], output=lambda *args: messages.append(" ".join(map(str, args)))
        )
        plan = service.scan(params["start"], params["end"])
        return Response(dict(plan=plan, messages=messages))

    @common_swagger_auto_schema(operation_summary=_("预览或批量恢复流程"), tags=["taskflow"])
    @action(methods=["POST"], detail=False, serializer_class=BatchSerializer)
    def recover_all(self, request):
        params = self._params(request)
        logger.info(_("批量流程恢复接口 operator=%s params=%s"), request.user.username, params)
        service = StuckFlowDoctor(params["stuck_seconds"])
        # 只接收 ID，服务端重新生成计划；不信任客户端提交的恢复动作和类型计数。
        plan = {
            root: Counter(row["action"][0] for row in service.diagnose(root) if row["action"])
            for root in dict.fromkeys(params["root_ids"])
        }
        results = service.recover_all(plan, params["dry_run"])
        return Response({root: report.to_dict() for root, report in results.items()})

    @common_swagger_auto_schema(operation_summary=_("流程重复执行核查"), tags=["taskflow"])
    @action(methods=["POST"], detail=False)
    def check_dup(self, request):
        params = self._params(request)
        return Response(StuckFlowDoctor(params["stuck_seconds"]).check_dup(params["any_id"]).to_dict())
