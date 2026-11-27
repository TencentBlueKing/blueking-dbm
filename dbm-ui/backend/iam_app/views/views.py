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
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.iam_app.dataclass import assign_auth_to_dba, flush_groups_auth
from backend.iam_app.handlers.drf_perm.base import RejectPermission
from backend.iam_app.handlers.permission import Permission
from backend.iam_app.serializers import (
    AssignAuthToDBASerializer,
    CheckAllowedResSerializer,
    GetApplyDataResSerializer,
    IamActionResourceRequestSerializer,
    SimpleIamActionResourceRequestSerializer,
)

SWAGGER_TAG = "iam"


class IAMViewSet(viewsets.SystemViewSet):
    permission_classes = ()

    default_permission_class = []

    def _get_custom_permissions(self):
        if self.action in ["flush_groups_auth", "assign_auth_to_dba"]:
            return [RejectPermission()]
        return super()._get_custom_permissions()

    @common_swagger_auto_schema(operation_summary=_("获取系统权限中心信息"), tags=[SWAGGER_TAG])
    @action(methods=["GET"], detail=False)
    def get_system_info(self, request, *args, **kwargs):
        result = Permission(username=request.user.username).get_system_info()
        return Response(result)

    @common_swagger_auto_schema(
        methods=["GET", "POST"],
        operation_summary=_("检查当前用户对该动作是否有权限"),
        responses={status.HTTP_200_OK: CheckAllowedResSerializer()},
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["GET", "POST"], serializer_class=IamActionResourceRequestSerializer)
    def check_allowed(self, request, *args, **kwargs):
        action_ids = self.validated_data.get("action_ids", [])
        resources = self.validated_data.get("resources", [])

        result = []
        client = Permission(username=request.user.username)
        resources = client.batch_make_resource_instance(resources)
        for action_id in action_ids:
            is_allowed = client.is_allowed(action_id, resources)
            result.append({"action_id": action_id, "is_allowed": is_allowed})

        return Response(result)

    @common_swagger_auto_schema(
        methods=["GET", "POST"],
        operation_summary=_("检查当前用户对该动作是否有权限(仅适用于鉴权业务下一个动作对应一种资源类型，如果是多种动作对应多种资源类型，请切换为check_allowed接口)"),
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["GET", "POST"], serializer_class=SimpleIamActionResourceRequestSerializer)
    def simple_check_allowed(self, request, *args, **kwargs):
        data = self.params_validate(SimpleIamActionResourceRequestSerializer, representation=True)
        client = Permission(username=request.user.username)
        resources = client.batch_make_resource_instance(data["resources"])
        return Response(client.is_allowed(data["action_id"], resources, data["is_raise_exception"]))

    @common_swagger_auto_schema(
        operation_summary=_("获取权限申请数据"),
        request_body=IamActionResourceRequestSerializer(),
        responses={status.HTTP_200_OK: GetApplyDataResSerializer()},
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"], serializer_class=IamActionResourceRequestSerializer)
    def get_apply_data(self, request, *args, **kwargs):
        action_ids = self.validated_data.get("action_ids", [])
        resources = self.validated_data.get("resources", [])
        client = Permission(username=request.user.username)
        resources = client.batch_make_resource_instance(resources)
        apply_data, apply_url = client.get_apply_data(action_ids, [resources])
        return Response({"permission": apply_data, "apply_url": apply_url})

    @common_swagger_auto_schema(
        operation_summary=_("单个获取权限申请数据(仅适用于鉴权业务下一个动作对应一种资源类型，如果是多种动作对应多种资源类型，请切换为get_apply_data接口)"),
        request_body=SimpleIamActionResourceRequestSerializer(),
        responses={status.HTTP_200_OK: GetApplyDataResSerializer()},
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"], serializer_class=SimpleIamActionResourceRequestSerializer)
    def simple_get_apply_data(self, request, *args, **kwargs):
        data = self.params_validate(SimpleIamActionResourceRequestSerializer, representation=True)
        client = Permission(username=request.user.username)
        resources = client.batch_make_resource_instance(data["resources"])
        apply_data, apply_url = client.get_apply_data([data["action_id"]], [resources])
        return Response({"permission": apply_data, "apply_url": apply_url})

    @common_swagger_auto_schema(
        operation_summary=_("自动分配权限给DBA"),
        request_body=AssignAuthToDBASerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"], serializer_class=AssignAuthToDBASerializer)
    def assign_auth_to_dba(self, request, *args, **kwargs):
        data = self.validated_data
        assign_auth_to_dba(bk_biz_id=data["bk_biz_id"], group_name=data["group_name"], members=data["members"])
        return Response(_("权限分配成功!"))

    @common_swagger_auto_schema(
        operation_summary=_("存量用户组刷新权限"),
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"])
    def flush_groups_auth(self, request, *args, **kwargs):
        flush_groups_auth()
        return Response(_("存量用户组权限刷新成功!"))
