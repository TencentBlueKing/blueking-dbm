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

from django.utils.translation import gettext_lazy as _
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.surrealdb.toolbox.serializers import (
    GetAddonSpecPlanSerializer,
    GetAddonVersionsSerializer,
    GetK8sClusterConfigSerializer,
    KubernetesComponentConfigPodSerializer,
    KubernetesDeletePodSerializer,
    KubernetesHscalingSerializer,
    KubernetesPodLogSerializer,
    KubernetesRestartSerializer,
    KubernetesVscalingSerializer,
)
from backend.db_services.kubernetes.utils import get_deploy_params_from_request, offset_to_page
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.ticket.constants import TicketType
from backend.utils.basic import generate_root_id

logger = logging.getLogger("root")


SWAGGER_TAG = "db_services/surrealdb/toolbox"


class ToolboxViewSet(viewsets.SystemViewSet):
    """工具箱视图集

    Args:
        viewsets (_type_): _description_

    Returns:
        _type_: _description_
    """

    default_permission_class = [DBManagePermission()]

    @common_swagger_auto_schema(
        operation_summary=_("获取存储版本信息"),
        query_serializer=GetAddonVersionsSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetAddonVersionsSerializer)
    def get_addon_versions(self, request, **kwargs):
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(KubernetesApi.addon_versions(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("查询BCS集群信息"),
        query_serializer=GetK8sClusterConfigSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetK8sClusterConfigSerializer)
    def get_k8s_cluster_config(self, request, **kwargs):
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(KubernetesApi.bcs_regions(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("查询集群部署套餐"),
        query_serializer=GetAddonSpecPlanSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=GetAddonSpecPlanSerializer)
    def get_addon_spec_plan(self, request, **kwargs):
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(KubernetesApi.addon_spec_plan(params=validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("重启组件"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, url_path="restart_component", serializer_class=KubernetesRestartSerializer)
    def restart_component(self, request, *args, **kwargs):
        """重启组件"""
        validated_data = self.params_validate(self.get_serializer_class())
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
        validated_data = self.params_validate(self.get_serializer_class())
        if any(
            item.get("componentName") == "vmstorage" and item.get("scaleOut")
            for item in validated_data["horizontalScaling"]
        ):
            query = VictoriaMetricsClusterListRetrieveResource
            clusters = Cluster.objects.filter(
                name=validated_data["clusterName"], cluster_type=ClusterType.K8sVictoriametricsCluster.value
            )
            matches = []
            for cluster in clusters:
                context = query.get_cluster_context(cluster)
                if (
                    context["k8s_cluster_name"] == validated_data["k8sClusterName"]
                    and context["namespace"] == validated_data["namespace"]
                ):
                    matches.append((cluster, context))
            if len(matches) != 1:
                raise ValidationError(_("无法唯一定位 VM 存储集群"))
            cluster, context = matches[0]
            root_id = generate_root_id()
            K8sVmController(
                root_id=root_id,
                ticket_data={
                    "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_UP.value,
                    "cluster_id": cluster.id,
                    "bk_biz_id": cluster.bk_biz_id,
                    "bk_cloud_id": cluster.bk_cloud_id,
                    "created_by": request.user.username,
                    "cluster_name": context["cluster_name"],
                    "k8s_cluster_name": context["k8s_cluster_name"],
                    "clb_id": query.get_source_load_balancer(context),
                    "scaling_params": {**validated_data, "bk_username": request.user.username},
                },
            ).vmstorage_scale_up_scene()
            return Response({"root_id": root_id})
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
        validated_data = self.params_validate(self.get_serializer_class())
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
        validated_data = self.params_validate(self.get_serializer_class())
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
        validated_data = self.params_validate(self.get_serializer_class())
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
        validated_data = self.params_validate(self.get_serializer_class())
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
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(KubernetesApi.patch_component_config(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("获取组件日志"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, url_path="pod_log", serializer_class=KubernetesPodLogSerializer)
    def pod_log(self, request, *args, **kwargs):
        """获取组件日志"""
        validated_data = self.params_validate(self.get_serializer_class())
        validated_data = offset_to_page(validated_data)
        return Response(KubernetesApi.pod_log(validated_data, use_admin=True))

    @common_swagger_auto_schema(
        operation_summary=_("获取区域列表"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, url_path="get_regions")
    def get_regions(self, request, *args, **kwargs):
        """获取区域列表

        调用 Kubernetes API 获取可用的区域列表
        isPublic=true(默认) 返回共享集群的可用区域；isPublic=false 时按 bkBizId 返回独占集群的可用区域
        """
        deploy_params = get_deploy_params_from_request(request)
        return Response(KubernetesApi.bcs_regions(params=deploy_params, use_admin=True))
