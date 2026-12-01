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

from backend.db_meta.models import Cluster
from backend.dbm_aiagent.mcp_tools.mysql.constants import MYSQL_MCP_DB_READ


def auth_parse_partition_configs(request, *args, **kwargs):
    """
    从分区配置数组里取出集群域名，供集群操作权限校验。
    request 接收 params:
    - configs: 完整分区配置列表，每条包含 cluster_domain
    """
    data = request.query_params if request.method == "GET" else request.data
    configs = data.get("configs") if hasattr(data, "get") else None
    if not isinstance(configs, list) or not configs:
        raise ValueError("configs is required")
    domains = []
    for item in configs:
        if not isinstance(item, dict) or not item.get("cluster_domain"):
            raise ValueError("cluster_domain is required")
        domains.append(item["cluster_domain"])
    cluster_ids = list(
        Cluster.objects.using(MYSQL_MCP_DB_READ).filter(immute_domain__in=set(domains)).values_list("id", flat=True)
    )
    if not cluster_ids:
        raise ValueError("parse error, no clusters found for the given params")
    return cluster_ids
