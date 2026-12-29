# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from functools import cached_property

from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.serializers import IntegerField

from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_services.dbbase.resources import serializers
from backend.db_services.kubernetes.victoriametrics import constants
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect import yasg_slz
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.serializers import (
    ListStorageNodesSerializer,
    ListStorageSourceClustersSerializer,
    StorageSourceClusterFilterSerializer,
)
from backend.db_services.kubernetes.victoriametrics.views import BaseVictoriaMetricsResourceViewSet
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission


@method_decorator(
    name="list",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取集群列表"),
        query_serializer=serializers.ListResourceSLZ(),
        responses={status.HTTP_200_OK: yasg_slz.PaginatedResourceSLZ()},
        tags=[constants.RESOURCE_TAG],
    ),
)
@method_decorator(
    name="retrieve",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取集群详情"),
        operation_description=_(
            "优先展示真实绑定。无绑定时按 vmselect 配置识别历史来源，识别出的来源 bound_at 为 null，"
            "缺少摘要时副本数为 null、BCS 名为空。未识别的地址返回在顶层 storage_nodes。"
        ),
        responses={status.HTTP_200_OK: yasg_slz.ResourceSLZ()},
        tags=[constants.RESOURCE_TAG],
    ),
)
@method_decorator(
    name="list_instances",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取实例列表"),
        query_serializer=serializers.ListInstancesSerializer(),
        responses={status.HTTP_200_OK: yasg_slz.PaginatedResourceSLZ()},
        tags=[constants.RESOURCE_TAG],
    ),
)
@method_decorator(
    name="retrieve_instance",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取实例详情"),
        query_serializer=serializers.RetrieveInstancesSerializer(),
        tags=[constants.RESOURCE_TAG],
    ),
)
@method_decorator(
    name="get_table_fields",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取查询返回字段"),
        responses={status.HTTP_200_OK: yasg_slz.ResourceFieldSLZ()},
        tags=[constants.RESOURCE_TAG],
    ),
)
class VictoriaMetricsSelectResourceViewSet(BaseVictoriaMetricsResourceViewSet):
    query_class = VictoriaMetricsSelectListRetrieveResource

    @common_swagger_auto_schema(
        operation_summary=_("获取同业务 VM 标准集群列表"),
        operation_description=_("默认每页 20 条。未指定目标 BCS 集群时，访问模式为空，暂不可选。"),
        query_serializer=StorageSourceClusterFilterSerializer(),
        responses={status.HTTP_200_OK: yasg_slz.StorageSourceClusterListSLZ()},
        tags=[constants.RESOURCE_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=ListStorageSourceClustersSerializer)
    def list_storage_source_clusters(self, request, bk_biz_id: int):
        params = self._storage_source_params
        self.paginator.default_limit = params["limit"]
        results = self.paginator.paginate_list(
            request, bk_biz_id, self.query_class.list_storage_source_clusters, params
        )
        return Response({"count": self.paginator.count, "results": results})

    @cached_property
    def _storage_source_params(self):
        return self.params_validate(self.get_serializer_class())

    @cached_property
    def _storage_nodes_params(self):
        return self.params_validate(self.get_serializer_class())

    def _get_custom_permissions(self):
        if self.action == "list_storage_source_clusters":
            permissions = super()._get_custom_permissions()
            query_id = self._storage_source_params.get("exclude_bound_of")
            if query_id is not None:
                permissions.append(
                    ResourceActionPermission(
                        [ActionEnum.K8S_VICTORIAMETRICS_VIEW],
                        ResourceEnum.K8S_VICTORIAMETRICS,
                        instance_ids_getter=lambda request, view: [query_id],
                    )
                )
            return permissions
        if self.action == "list_bound_storage_clusters":
            IntegerField(min_value=1, max_value=2**63 - 1).run_validation(self.kwargs["cluster_id"])
            return [ResourceActionPermission([ActionEnum.K8S_VICTORIAMETRICS_VIEW], ResourceEnum.K8S_VICTORIAMETRICS)]
        if self.action == "list_storage_nodes":
            params = self._storage_nodes_params
            cluster_ids = [params["storage_cluster_id"]]
            if "query_cluster_id" in params:
                cluster_ids.append(params["query_cluster_id"])
            return [
                ResourceActionPermission(
                    [ActionEnum.K8S_VICTORIAMETRICS_VIEW],
                    ResourceEnum.K8S_VICTORIAMETRICS,
                    instance_ids_getter=lambda request, view: cluster_ids,
                )
            ]
        return super()._get_custom_permissions()

    @common_swagger_auto_schema(
        operation_summary=_("获取标准集群 vmstorage 实例列表"),
        operation_description=_("查询集群 ID 与目标 BCS 集群二选一。跨 BCS 未开启存储入口时返回空地址列表。"),
        query_serializer=ListStorageNodesSerializer(),
        responses={status.HTTP_200_OK: yasg_slz.StorageNodesSLZ()},
        tags=[constants.RESOURCE_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=ListStorageNodesSerializer)
    def list_storage_nodes(self, request, bk_biz_id: int):
        return Response(self.query_class.list_storage_nodes(bk_biz_id, **self._storage_nodes_params))

    @common_swagger_auto_schema(
        operation_summary=_("获取 VM 查询集群已绑定标准集群列表"),
        responses={status.HTTP_200_OK: yasg_slz.BoundStorageClusterListSLZ()},
        tags=[constants.RESOURCE_TAG],
    )
    @action(methods=["GET"], detail=True)
    def list_bound_storage_clusters(self, request, bk_biz_id: int, cluster_id: int):
        results = self.query_class.list_bound_storage_clusters(bk_biz_id, cluster_id)
        return Response({"count": len(results), "results": results})
