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
from backend.dbm_aiagent.mcp_tools.common.impl.redis_shard_distribution import query_redis_shard_distribution
from backend.dbm_aiagent.mcp_tools.common.serializers.redis_shard_distribution import (
    QueryRedisShardDistributionInputSerializer,
    QueryRedisShardDistributionOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.iam_app.handlers.drf_perm.mcp import McpIsDbaPermission


class Team2AdminRedisShardMcpToolsViewSet(McpToolsViewSet):
    """team2admin-mcp Redis 集群分片分布查询。"""

    default_permission_class = [DBManagePermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询 Redis 集群分片分布。"
                "shards 只含 seg_range 和 master/slave 的 ip:port；"
                "机器的 bk_cloud_region、bk_cloud_zone、机房、机架只在 machines 里出现一次，并带 master/slave 数量。"
                "Twemproxy 系列有 seg_range；Predixy/RedisCluster 的 slot 范围不在元数据里，seg_range 为空。"
                "入参 cluster_id 或 cluster_domain，二选一。"
            )
        ),
        request_slz=QueryRedisShardDistributionInputSerializer,
        response_slz=QueryRedisShardDistributionOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_redis_shard_distribution(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            query_redis_shard_distribution(
                cluster_id=p.get("cluster_id"),
                cluster_domain=p.get("cluster_domain"),
            )
        )
