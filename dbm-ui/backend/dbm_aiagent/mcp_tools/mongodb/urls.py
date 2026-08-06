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

from backend.dbm_aiagent.mcp_tools.mongodb.views.mcp import MongoMcpToolsViewSet
from backend.dbm_aiagent.mcp_tools.mongodb.views.mongodb_bill_mcp import MongoBillMcpToolsViewSet

routers = DefaultRouter(trailing_slash=True)

routers.register(r"", MongoBillMcpToolsViewSet, basename="mcp-mongodb-bill")
routers.register(r"mongodb-mcp", MongoMcpToolsViewSet, basename="mcp-mongodb")

urlpatterns = routers.urls
