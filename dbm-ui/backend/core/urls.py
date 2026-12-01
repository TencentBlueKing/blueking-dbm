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

from django.urls import re_path
from rest_framework.routers import DefaultRouter

from backend.core.encrypt.views import EncryptViewSet
from backend.core.storages.views import StorageViewSet

routers = DefaultRouter(trailing_slash=True)
routers.register(r"encrypt", EncryptViewSet, basename="encrypt")
routers.register(r"storage", StorageViewSet, basename="storage")

# 制品库临时上传/下载地址由前端按制品库格式拼接，不带结尾斜杠，需在路由器之前单独注册：
# 路由器只匹配带结尾斜杠的地址，否则会命中 format 后缀规则，把文件扩展名截成 format 参数
TEMPORARY_FILE_PATH = r"(?P<project>[\.\w-]+)/(?P<repo>[\.\w-]+)/(?P<path>[\./\w-]*[\.\w-])"

urlpatterns = [
    re_path(
        rf"^storage/generic/temporary/download/{TEMPORARY_FILE_PATH}$",
        StorageViewSet.as_view({"get": "temporary_download"}),
    ),
    re_path(
        rf"^storage/generic/temporary/upload/{TEMPORARY_FILE_PATH}$",
        StorageViewSet.as_view({"put": "temporary_upload"}),
    ),
] + routers.urls
