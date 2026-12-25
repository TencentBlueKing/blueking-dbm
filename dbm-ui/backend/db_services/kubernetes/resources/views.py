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

from functools import cached_property

from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.resources.views import BaseListResourceViewSet
from backend.db_services.dbbase.resources.viewsets import ResourceViewSet
from backend.db_services.kubernetes.permissions import (
    K8sInstancePermission,
    matches_operate_cluster,
    resolve_operate_cluster,
)
from backend.db_services.kubernetes.resources import constants
from backend.db_services.kubernetes.resources.query import KubernetesBaseListRetrieveResource
from backend.db_services.kubernetes.resources.serializers import (
    ClusterOperationLogSerializer,
    KubernetesComponentSpecSerializer,
    KubernetesRetrieveInstancesSerializer,
    KubernetesTopoGraphSerializer,
    UpdateK8sClusterMetaSerializer,
)
from backend.iam_app.handlers.permission import Permission


@method_decorator(
    name="list",
    decorator=common_swagger_auto_schema(tags=[constants.RESOURCE_TAG]),
)
class ListResourceViewSet(BaseListResourceViewSet):
    pass


class KubernetesResourceViewSet(ResourceViewSet):
    query_class = KubernetesBaseListRetrieveResource
    retrieve_instances_slz = KubernetesRetrieveInstancesSerializer

    def _get_custom_permissions(self):
        if self.action == "retrieve_instance":
            return [K8sInstancePermission()]
        return super()._get_custom_permissions()

    @cached_property
    def instance_params(self):
        return self.params_validate(self.retrieve_instances_slz)

    @Permission.decorator_permission_field(
        id_field=lambda d: d["id"],
        data_field=lambda d: d["results"],
        action_filed=lambda d: d["view_class"].list_perm_actions,
    )
    def list(self, request, bk_biz_id: int):
        """查询集群列表"""
        query_params = self.params_validate(self.query_serializer_class)
        query_params.setdefault("bk_username", request.user.username)
        data = self.paginator.paginate_list(request, bk_biz_id, self.query_class.list_clusters, query_params)
        self.query_class.fill_cluster_refs(data)
        return self.get_paginated_response(data)

    @action(methods=["GET"], detail=False, url_path="retrieve_instance")
    def retrieve_instance(self, request, bk_biz_id: int):
        """查询实例详情"""
        return Response(self.query_class.retrieve_ins(self.instance_params))

    @common_swagger_auto_schema(
        operation_summary=_("获取集群操作记录"),
        tags=[constants.RESOURCE_TAG],
    )
    @action(
        methods=["GET"], detail=False, url_path="get_operation_log", serializer_class=ClusterOperationLogSerializer
    )
    def get_operation_log(self, request, *args, **kwargs):
        """获取集群操作日志"""
        # 使用 query_params.dict() 获取参数，格式 (requestType=RestartCluster,CStopCluster)
        # 会在 MultiValueCharField 中自动转换为列表
        query_params = request.query_params.dict()

        # 验证参数
        serializer = self.get_serializer(data=query_params)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # 业务以鉴权使用的路由参数为准，且只允许查询当前业务下的集群
        bk_biz_id = data["bk_biz_id"] = kwargs["bk_biz_id"]
        resolve_operate_cluster({**data, "namespace": data["nameSpace"]}, bk_biz_id)

        data = self.paginator.paginate_list(request, bk_biz_id, self.query_class.get_operation_log, data)
        return self.get_paginated_response(data)

    @common_swagger_auto_schema(
        operation_summary=_("获取集群拓扑"),
        tags=[constants.RESOURCE_TAG],
    )
    @action(methods=["GET"], detail=True, url_path="get_topo_graph", serializer_class=KubernetesTopoGraphSerializer)
    def get_topo_graph(self, request, bk_biz_id: int, cluster_id: int):
        """获取拓扑图"""
        data = self.params_validate(self.get_serializer_class())
        cluster = Cluster.objects.filter(
            id=cluster_id, bk_biz_id=bk_biz_id, cluster_type__in=ClusterType.k8s_container_cluster_type_values()
        ).first()
        if not cluster or not matches_operate_cluster(cluster, {**data, "clusterName": cluster.name}):
            raise PermissionDenied(_("拓扑目标与集群不一致"))
        return Response(
            self.query_class.get_topo_graph(bk_biz_id, cluster_id, data["k8sClusterName"], data["namespace"])
        )

    @common_swagger_auto_schema(
        operation_summary=_("获取区域列表"),
        tags=[constants.RESOURCE_TAG],
    )
    @action(methods=["GET"], detail=False, url_path="get_regions")
    def get_regions(self, request, *args, **kwargs):
        """获取区域列表

        isPublic=true(默认) 返回共享集群的可用区域；isPublic=false 时按 bkBizId 返回独占集群的可用区域
        """
        params = request.query_params.dict()
        params.pop("bkBizId", None)
        return Response(self.query_class.get_regions(params, kwargs["bk_biz_id"]))

    @common_swagger_auto_schema(
        operation_summary=_("获取集群组件规格"),
        tags=[constants.RESOURCE_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        url_path="get_component_spec",
        serializer_class=KubernetesComponentSpecSerializer,
    )
    def get_component_spec(self, request, *args, **kwargs):
        """获取集群组件规格"""
        data = self.params_validate(self.get_serializer_class())
        resolve_operate_cluster(data, kwargs["bk_biz_id"])
        data["bk_username"] = request.user.username
        return Response(self.query_class.get_component_spec(data))

    @common_swagger_auto_schema(
        operation_summary=_("更新集群别名和标签"),
        tags=[constants.RESOURCE_TAG],
    )
    @action(
        methods=["POST"],
        detail=False,
        url_path="update_cluster_meta",
        serializer_class=UpdateK8sClusterMetaSerializer,
    )
    def update_cluster_meta(self, request, *args, **kwargs):
        """更新集群别名和标签，并同步到 DBS 端"""
        data = self.params_validate(self.get_serializer_class())
        self.query_class.update_cluster_meta(
            bk_biz_id=kwargs["bk_biz_id"],
            cluster_id=data["cluster_id"],
            bk_username=request.user.username,
            updated_by=request.user.username,
            cluster_alias=data.get("cluster_alias"),
            tags=data.get("tags"),
        )
        return Response()
