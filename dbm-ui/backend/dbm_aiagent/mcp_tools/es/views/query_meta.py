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
import logging.config

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.es.auth_parser.permissions import EsClusterByIpPermission, filter_es_clusters_by_ip
from backend.dbm_aiagent.mcp_tools.es.impl.cluster_meta import (
    cluster_overview,
    es_list_clusters,
    list_biz_by_name,
    list_my_es_bizs,
    search_specs_by_name,
)
from backend.dbm_aiagent.mcp_tools.es.serializers.cluster_meta import (
    EsBizDetailSerializer,
    EsBizInputSerializer,
    EsBizNameInputSerializer,
    EsClusterByIpInputSerializer,
    EsClusterByIpResultSerializer,
    EsClusterInputSerializer,
    EsClusterOutputSerializer,
    EsTopoOutputSerializer,
    SpecOutputSerializer,
    SpecSearchInputSerializer,
)
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import RejectPermission

logger = logging.getLogger("flow")

"""
ES meta 相关的 query
"""


class EsQueryMetaMcpToolsViewSet(McpToolsViewSet):
    default_permission_class = [RejectPermission()]

    @mcp_tools_api_decorator(
        description=str(_("查询我负责的ES业务列表")),
        request_slz=EsBizInputSerializer,
        response_slz=EsBizDetailSerializer(many=True),
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        name_prefix="es_query_meta",
    )
    def list_my_bizs(self, request, *args, **kwargs):
        return Response(list_my_es_bizs(userID=request.user.username))

    @mcp_tools_api_decorator(
        description=str(_("根据业务英文名查询业务详情")),
        request_slz=EsBizNameInputSerializer,
        response_slz=EsBizDetailSerializer(many=True),
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        name_prefix="es_query_meta",
    )
    def list_bizs_by_name(self, request, *args, **kwargs):
        biz_name = self.get_param("biz_name")
        return Response(list_biz_by_name(biz_name=biz_name))

    @mcp_tools_api_decorator(
        description=str(_("查询业务下的ES集群列表")),
        request_slz=EsBizInputSerializer,
        response_slz=EsClusterOutputSerializer(many=True),
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        name_prefix="es_query_meta",
    )
    def list_es_clusters(self, request, *args, **kwargs):
        bk_biz_id = self.get_param("bk_biz_id")
        return Response(es_list_clusters(bk_biz_id=bk_biz_id))

    @mcp_tools_api_decorator(
        description=str(
            _(
                "根据节点IP和云区域反查所属的ES集群。"
                "传入一个或多个节点IP以及 bk_cloud_id（可附带 bk_biz_id 限定业务范围），"
                "返回命中的ES集群列表（含集群域名、别名、版本、地域、状态）"
                "以及每个IP对应的实例信息（端口、角色、实例状态、bk_host_id、bk_cloud_id）；"
                "未返回结果的IP会出现在 not_found_ips 中，可能是该IP未部署ES实例，也可能是当前账号无权查看其归属集群。"
                "权限说明：ES DBA 可跨业务查询；普通用户传 bk_biz_id 时需有该业务的管理权限。"
            )
        ),
        request_slz=EsClusterByIpInputSerializer,
        response_slz=EsClusterByIpResultSerializer,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        permission_classes=[EsClusterByIpPermission],
        name_prefix="es_query_meta",
    )
    def list_clusters_by_ip(self, request, *args, **kwargs):
        ips = self.get_param("ips")
        bk_cloud_id = self.get_param("bk_cloud_id")
        bk_biz_id = self.get_param("bk_biz_id")
        return Response(filter_es_clusters_by_ip(ips=ips, bk_cloud_id=bk_cloud_id, bk_biz_id=bk_biz_id))

    @mcp_tools_api_decorator(
        description=str(_("查询 ES 集群信息")),
        request_slz=EsClusterInputSerializer,
        response_slz=EsTopoOutputSerializer,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        name_prefix="es_query_meta",
    )
    def cluster_overview(self, request, *args, **kwargs):
        immute_domain = self.get_param("immute_domain")
        return Response(cluster_overview(immute_domain=immute_domain))

    @mcp_tools_api_decorator(
        description=str(_("根据规格名称模糊查询规格信息")),
        request_slz=SpecSearchInputSerializer,
        response_slz=SpecOutputSerializer(many=True),
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_QUERY_META],
        name_prefix="es_query_meta",
    )
    def search_specs_by_name(self, request, *args, **kwargs):
        spec_name = self.get_param("spec_name")
        spec_cluster_type = self.get_param("spec_cluster_type", "es")
        return Response(search_specs_by_name(spec_name=spec_name, spec_cluster_type=spec_cluster_type))
