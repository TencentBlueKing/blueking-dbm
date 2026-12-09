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
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_default
from backend.dbm_aiagent.mcp_tools.common.impl.set_cluster_tags import set_cluster_tags
from backend.dbm_aiagent.mcp_tools.common.serializers.set_cluster_tags import (
    SetClusterTagsInputSerializer,
    SetClusterTagsOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.iam_app.handlers.drf_perm.mcp import McpIsDbaPermission


class Team2AdminClusterTagMcpToolsViewSet(McpToolsViewSet):
    """team2admin-mcp 设置集群标签（仅挂载 team2admin-mcp）。"""

    default_permission_class = [DBManagePermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "设置集群标签。mode=update 覆盖；mode=add 追加（已有同 key 跳过）；"
                "mode=remove 按 key 删除。标签格式 [{'key':'value'}]。"
                "集群必须都属于 bk_biz_id。"
            )
        ),
        request_slz=SetClusterTagsInputSerializer,
        response_slz=SetClusterTagsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.WRITE],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def set_cluster_tags(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            set_cluster_tags(
                bk_biz_id=p["bk_biz_id"],
                mode=p["mode"],
                tags=p.get("tags") or [],
                keys=p.get("keys") or [],
                cluster_ids=p.get("cluster_ids"),
                cluster_domains=p.get("cluster_domains"),
            )
        )
