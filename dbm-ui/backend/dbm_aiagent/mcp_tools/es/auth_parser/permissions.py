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
from collections.abc import Mapping
from typing import List

from backend.configuration.constants import PLAT_BIZ_ID, DBType
from backend.configuration.models import DBAdministrator
from backend.dbm_aiagent.mcp_tools.es.impl.cluster_meta import dedup_ips, list_es_clusters_by_ip
from backend.iam_app.handlers.drf_perm.mcp import McpBizManageOrDbaPermission


def _is_es_dba(username: str) -> bool:
    """判断调用方是否为平台级 ES 类型的 DBA"""
    if not username:
        return False
    return DBAdministrator.objects.filter(bk_biz_id=PLAT_BIZ_ID, db_type=DBType.Es, users__contains=username).exists()


def filter_es_clusters_by_ip(ips: List[str], bk_cloud_id: int, bk_biz_id: int = None) -> dict:
    """根据 IP 和云区域反查 ES 集群。

    权限入口只校验查询范围：ES DBA 可跨业务查询；普通用户需要带 bk_biz_id 并通过业务管理权限。
    业务外或云区域外命中的 IP 不返回，对外表现为 not_found_ips。
    """
    unique_ips = dedup_ips(ips)
    if not unique_ips:
        return {"clusters": [], "not_found_ips": []}

    return list_es_clusters_by_ip(ips=unique_ips, bk_cloud_id=bk_cloud_id, bk_biz_id=bk_biz_id)


class EsClusterByIpPermission(McpBizManageOrDbaPermission):
    def has_permission(self, request, view):
        username = request.user.username
        if _is_es_dba(username):
            return True

        data = request.query_params if request.method == "GET" else request.data
        if not isinstance(data, Mapping):
            return False

        bk_biz_id = data.get("bk_biz_id")
        if bk_biz_id in (None, ""):
            return False

        try:
            int(str(bk_biz_id).strip())
        except (TypeError, ValueError):
            return False

        return super().has_permission(request, view)
