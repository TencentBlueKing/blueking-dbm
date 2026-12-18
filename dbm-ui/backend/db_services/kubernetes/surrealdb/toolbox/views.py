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
from functools import cached_property

from django.utils.translation import gettext_lazy as _
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.components.kubernetes.client import KubernetesApi
from backend.db_services.kubernetes.permissions import (
    K8sOperatePermission,
    K8sRegionPermission,
    resolve_operate_cluster,
)
from backend.db_services.kubernetes.surrealdb.toolbox.serializers import (
    GetAddonSpecPlanSerializer,
    GetAddonVersionsSerializer,
    GetK8sClusterConfigSerializer,
    K8sOperateBaseSerializer,
    KubernetesComponentConfigPodSerializer,
    KubernetesDeletePodSerializer,
    KubernetesHscalingSerializer,
    KubernetesPodLogSerializer,
    KubernetesRestartSerializer,
    KubernetesVscalingSerializer,
)
from backend.db_services.kubernetes.utils import offset_to_page
from backend.db_services.kubernetes.victoriametrics.scaling import scale_out_vmstorage

logger = logging.getLogger("root")


SWAGGER_TAG = "db_services/surrealdb/toolbox"


class ToolboxViewSet(viewsets.SystemViewSet):
    """Kubernetes 工具箱。未显式配置的操作沿用基类默认拒绝策略。"""

    action_permission_map = {
        ("get_addon_versions", "get_addon_spec_plan"): [IsAuthenticated()],
        ("get_regions", "get_k8s_cluster_config"): [K8sRegionPermission()],
        (
            "restart_component",
            "hscaling_component",
            "vscaling_component",
            "vexpansion_component",
            "delete_component",
            "patch_component_config",
        ): [K8sOperatePermission("MANAGE")],
        ("component_config", "pod_log"): [K8sOperatePermission("VIEW")],
    }

    @cached_property
    def toolbox_params(self):
        # 鉴权和管理员接口调用共用当前请求的校验结果。
        serializer = self.get_serializer_class()
        params = self.params_validate(serializer)
        if issubclass(serializer, K8sOperateBaseSerializer):
            params["bk_username"] = self.request.user.username
        return params

    @cached_property
    def operate_cluster(self):
        return resolve_operate_cluster(self.toolbox_params)

    @common_swagger_auto_schema(
        operation_summary=_("获取存储版本信息"),
        query_serializer=GetAddonVersionsSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetAddonVersionsSerializer)
    def get_addon_versions(self, request, **kwargs):
        validated_data = self.toolbox_params
        return Response(KubernetesApi.addon_versions(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("查询BCS集群信息"),
        query_serializer=GetK8sClusterConfigSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetK8sClusterConfigSerializer)
    def get_k8s_cluster_config(self, request, **kwargs):
        validated_data = self.toolbox_params
        return Response(KubernetesApi.bcs_regions(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("查询集群部署套餐"),
        query_serializer=GetAddonSpecPlanSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetAddonSpecPlanSerializer)
    def get_addon_spec_plan(self, request, **kwargs):
        validated_data = self.toolbox_params
        return Response(KubernetesApi.addon_spec_plan(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("重启组件"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, url_path="restart_component", serializer_class=KubernetesRestartSerializer)
    def restart_component(self, request, *args, **kwargs):
        """重启组件"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.restart_component(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("组件水平扩缩容"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["POST"], detail=False, url_path="hscaling_component", serializer_class=KubernetesHscalingSerializer
    )
    def hscaling_component(self, request, *args, **kwargs):
        """组件水平扩容"""
        validated_data = dict(self.toolbox_params)
        ignore_duplication = validated_data.pop("ignoreDuplication")
        scaling = validated_data["horizontalScaling"]
        storage = [item for item in scaling if item.get("componentName") == "vmstorage"]
        if storage:
            return Response(
                scale_out_vmstorage(self.operate_cluster, validated_data, request.user.username, ignore_duplication)
            )
        return Response(KubernetesApi.hscaling_component(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("组件垂直扩容"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["POST"], detail=False, url_path="vscaling_component", serializer_class=KubernetesVscalingSerializer
    )
    def vscaling_component(self, request, *args, **kwargs):
        """组件垂直扩容"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.vscaling_component(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("磁盘扩容"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["POST"], detail=False, url_path="vexpansion_component", serializer_class=KubernetesVscalingSerializer
    )
    def vexpansion_component(self, request, *args, **kwargs):
        """磁盘扩容"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.vexpansion_component(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("组件pod删除"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["POST"], detail=False, url_path="delete_component", serializer_class=KubernetesDeletePodSerializer
    )
    def delete_component(self, request, *args, **kwargs):
        """组件pod删除"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.delete_component(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("获取组件配置"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        url_path="component_config",
        serializer_class=KubernetesComponentConfigPodSerializer,
    )
    def component_config(self, request, *args, **kwargs):
        """获取组件配置"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.component_config(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("修改组件配置"),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["POST"],
        detail=False,
        url_path="patch_component_config",
        serializer_class=KubernetesVscalingSerializer,
    )
    def patch_component_config(self, request, *args, **kwargs):
        """修改组件配置"""
        validated_data = self.toolbox_params
        return Response(KubernetesApi.patch_component_config(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("获取组件日志"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, url_path="pod_log", serializer_class=KubernetesPodLogSerializer)
    def pod_log(self, request, *args, **kwargs):
        """获取组件日志"""
        validated_data = offset_to_page(dict(self.toolbox_params))
        return Response(KubernetesApi.pod_log(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("获取区域列表"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, url_path="get_regions", serializer_class=GetK8sClusterConfigSerializer)
    def get_regions(self, request, *args, **kwargs):
        """获取区域列表

        调用 Kubernetes API 获取可用的区域列表
        isPublic=true(默认) 返回共享集群的可用区域；isPublic=false 时按 bkBizId 返回独占集群的可用区域
        """
        return Response(KubernetesApi.bcs_regions(params=self.toolbox_params, use_admin=True))
