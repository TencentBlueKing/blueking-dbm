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
import logging

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.db_services.cmdb.biz import get_resource_biz
from backend.db_services.dbresource.handlers import async_create_replenish
from backend.db_services.dbresource.models import ResourceReplenishRecord
from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_parse_bizs
from backend.dbm_aiagent.mcp_tools.common.serializers.resource_replenish import (
    HcmResourceReplenishInputSerializer,
    HcmResourceReplenishOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.mcp import McpDBManagePermission
from backend.ticket.constants import ReplenishTypeEnum

logger = logging.getLogger("root")


class HcmResourceReplenishMcpToolsViewSet(McpToolsViewSet):
    @mcp_tools_api_decorator(
        description=str(
            _(
                """
                创建海磊主机资源补货记录（异步提单，返回 record_id 用于轮询补货状态）
                支持的参数（infos 数组内每一项）：
                db_type 类型str 数据库类型，如 mysql
                spec_id 类型int 规格ID
                city 类型str 城市，如 上海
                subzone 类型str 园区名称；传 'all' 表示海磊侧选择「可用区：全部，资源分布式方式：分 Campus（Camplus）生产」
                os_name 类型str 操作系统名称
                count 类型int 申请数量
                device_class 类型list[str] 选填，指定机型；可填一个或多个规格绑定的机型，不传时沿用原机型选择规则
                disk_capacities 类型list[object] 选填，指定磁盘容量；每项为 {"mount_point": "/data", "size": 2000}，
                单位与规格一致，按规格已配置的挂载点填写；未填写的挂载点沿用原规格
                说明：device_class 与 disk_capacities 均可按需单独填写，也可同时填写；两项都不填时补货行为与原来一致。
                校验失败时返回失败明细的位置（infos 数组下标）和原因，整批不下单。
                """
            )
        ),
        request_slz=HcmResourceReplenishInputSerializer,
        response_slz=HcmResourceReplenishOutputSerializer,
        tags=[DBMMCPTags.WRITE],
        permission_classes=[McpDBManagePermission],
        mcp_auth_parser=auth_parse_bizs,
        mcp=[DBMMcpTools.RESOURCE_REPLENISH],
        name_prefix="resource_replenish",
    )
    def hcm_resource_replenish(self, request, *args, **kwargs):
        username = request.user.username
        infos = self.get_param("infos")
        bk_biz_id = get_resource_biz()
        # 先创建空记录用于防重入和状态轮询，异步任务完成后更新 ticket_ids 和 details
        record = ResourceReplenishRecord.objects.create(
            creator=username, ticket_ids=[], details={}, replenish_type=ReplenishTypeEnum.INCREMENT
        )
        # 一次提单可能很多，所以异步发起
        kwargs = {"username": username, "bk_biz_id": bk_biz_id, "infos": infos, "record_id": record.id}
        async_create_replenish.apply_async(kwargs=kwargs)
        return Response(data={"record_id": record.id})
