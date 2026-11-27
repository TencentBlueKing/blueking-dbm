# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from typing import Iterable

from django.utils.translation import gettext as _
from rest_framework.exceptions import PermissionDenied

from backend.bk_web import viewsets
from backend.iam_app.handlers.drf_perm.proxypass import ProxyPassPermission

logger = logging.getLogger("root")


class BaseProxyPassViewSet(viewsets.SystemViewSet):
    """透传视图的基本视图"""

    global_login_exempt = True

    def get_permissions(self):
        return [ProxyPassPermission()]

    def validate_target_cloud(self, bk_cloud_ids: Iterable[int]):
        """使用云区域 token 调用时，操作目标必须位于 token 所属云区域"""
        token_cloud_id = getattr(self.request, "proxypass_bk_cloud_id", None)
        if token_cloud_id is None:
            return
        invalid_cloud_ids = {int(cloud_id) for cloud_id in bk_cloud_ids} - {token_cloud_id}
        if invalid_cloud_ids:
            raise PermissionDenied(
                _("云区域(ID:{})的凭据不允许操作其他云区域(ID:{})的主机").format(token_cloud_id, sorted(invalid_cloud_ids))
            )
