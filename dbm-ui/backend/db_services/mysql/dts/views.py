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

from django.utils.translation import gettext as _
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_services.mysql.dts.handlers import MySQLDtsMigrateHandler
from backend.db_services.mysql.dts.schema_sql import build_hetero_schema_sql
from backend.db_services.mysql.dts.serializers import (
    HeteroSchemaShardkeySerializer,
    HeteroSchemaSqlSerializer,
    ResetDtsTaskSerializer,
)
from backend.flow.utils.mysql.dts.schema_file import parse_schema_shardkey
from backend.iam_app.handlers.drf_perm.base import DBManagePermission

SWAGGER_TAG = "db_services/mysql/dts"
logger = logging.getLogger("root")


class MySQLDtsMigrateViewSet(viewsets.SystemViewSet):
    default_permission_class = [DBManagePermission()]

    @common_swagger_auto_schema(
        operation_summary=_("重置 DTS 任务（删除后重建并从 Dump 重跑，不清目标业务数据）"),
        request_body=ResetDtsTaskSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=ResetDtsTaskSerializer)
    def reset_task(self, request, *args, **kwargs):
        # 手写 as_view 时 @action(serializer_class=...) 不会生效，须显式传入
        data = self.params_validate(ResetDtsTaskSerializer)
        result = MySQLDtsMigrateHandler.reset_task(
            task_name=data["task_name"],
            dts_cluster_id=data["dts_cluster_id"],
        )
        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("导出异构迁移表结构（异步，返回流程 root_id）"),
        request_body=HeteroSchemaSqlSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=HeteroSchemaSqlSerializer)
    def schema_sql(self, request, bk_biz_id, *args, **kwargs):
        """
        按库表范围触发表结构导出流程，返回 root_id 供轮询流程状态。
        SQL 产物上传 bkrepo 固定目录，可供页面编辑后写回迁移单据。
        """
        data = self.params_validate(HeteroSchemaSqlSerializer)
        try:
            result = build_hetero_schema_sql(bk_biz_id, data, created_by=request.user.username)
        except ValidationError:
            raise
        except ValueError as exc:
            raise ValidationError(str(exc))
        except Exception as exc:
            logger.exception(_("导出表结构流程构建失败"))
            raise ValidationError(_("导出表结构流程构建失败: {}").format(exc))
        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("解析异构迁移表结构文件的库表、分片键及行号"),
        request_body=HeteroSchemaShardkeySerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=HeteroSchemaShardkeySerializer)
    def schema_shardkey(self, request, bk_biz_id, *args, **kwargs):
        """
        调用 db-simulation 解析表结构文件。任一 SQL 语法错误时整单失败，不返回部分结果。
        同一库表多次 CREATE TABLE 会全部保留，前端用 db_name + table_name + line 做唯一 key。
        """
        data = self.params_validate(HeteroSchemaShardkeySerializer)
        return Response(parse_schema_shardkey(bk_biz_id, data["path"], data["file"]))
