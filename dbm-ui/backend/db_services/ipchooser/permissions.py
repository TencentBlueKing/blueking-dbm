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
from rest_framework.exceptions import PermissionDenied

from backend.iam_app.handlers.drf_perm.base import DBManagePermission


class IpChooserDBManagePermission(DBManagePermission):
    """从 IP 选择器请求参数中提取业务ID，校验对应业务的 DB 管理权限"""

    def instance_biz_id_getter(self, request, view):
        data = request.data
        if view.action in ("trees", "check"):
            scope_list = data.get("scope_list") or []
            bk_biz_id = scope_list[0].get("scope_id") if scope_list else None
        elif view.action in ("query_hosts", "query_host_id_infos"):
            node_list = data.get("node_list") or []
            bk_biz_id = (node_list[0].get("meta") or {}).get("bk_biz_id") if node_list else None
        else:
            bk_biz_id = data.get("bk_biz_id")

        try:
            return [int(bk_biz_id)]
        except (TypeError, ValueError):
            raise PermissionDenied(_("缺少有效的业务ID"))
