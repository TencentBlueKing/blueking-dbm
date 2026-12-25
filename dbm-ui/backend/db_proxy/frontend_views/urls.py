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

from rest_framework.routers import DefaultRouter

from backend.db_proxy.frontend_views.views import DBExtensionViewSet
from backend.exec_host.views import ExecHostLeaseViewSet, ExecHostRegionGroupViewSet, ExecHostViewSet

routers = DefaultRouter(trailing_slash=True)
routers.register(r"", DBExtensionViewSet, basename="dbextension")
routers.register(r"exechost", ExecHostViewSet, basename="exechost")
routers.register(r"exechost_region_group", ExecHostRegionGroupViewSet, basename="exechost_region_group")
routers.register(r"exechost_lease", ExecHostLeaseViewSet, basename="exechost_lease")

urlpatterns = routers.urls
