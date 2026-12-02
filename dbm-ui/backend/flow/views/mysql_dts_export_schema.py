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
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from backend.db_meta.models import Cluster
from backend.flow.engine.controller.mysql import MySQLController
from backend.flow.utils.mysql.dts.schema_file import is_valid_sql_file_name
from backend.flow.views.base import FlowTestView
from backend.utils.basic import generate_root_id

logger = logging.getLogger("root")


class MysqlDtsExportSchemaSerializer(serializers.Serializer):
    """DTS 导出表结构入参。"""

    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID"))
    cluster_id = serializers.IntegerField(help_text=_("源 TenDBHA 集群 ID"))
    sync_scope = serializers.DictField(
        help_text=_("同步范围，结构同迁移单据：db_patterns / ignore_dbs / table_patterns / ignore_tables")
    )
    file_name = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text=_("导出的文件名（可选，缺省回退 {root_id}_schema.sql），产物路径 mysql/dts_schema/{biz}/{file_name}"),
    )

    def validate_file_name(self, value):
        if value and not is_valid_sql_file_name(value):
            raise ValidationError(_("文件名 {} 非法：仅允许字母、数字、点、下划线、横线，且必须以 .sql 结尾").format(value))
        return value

    def validate_sync_scope(self, value):
        # 同步范围必须有正向库表通配，契约与同名迁移单据一致
        if not value.get("db_patterns") or not value.get("table_patterns"):
            raise ValidationError(_("sync_scope 必须包含非空的 db_patterns 与 table_patterns"))
        return value


class MysqlDtsExportSchemaApiView(FlowTestView):
    """DTS 导出表结构：scene 测试 API，返回 root_id 供轮询 flow 状态。"""

    def post(self, request):
        serializer = MysqlDtsExportSchemaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # scene 测试接口：透传请求参数（含 ticket_type 等 Builder 所需字段），仅用 serializer 做必要校验
        data = dict(request.data)

        # 集群归属校验：集群必须属于该业务
        if not Cluster.objects.filter(id=data["cluster_id"], bk_biz_id=data["bk_biz_id"]).exists():
            raise ValidationError(_("集群 {} 不存在或不属于业务 {}").format(data["cluster_id"], data["bk_biz_id"]))

        data["created_by"] = request.user.username
        root_id = generate_root_id()
        try:
            controller = MySQLController(root_id=root_id, ticket_data=data)
            controller.mysql_dts_export_schema_scene()
        except ValueError as exc:
            # 构建期校验失败（范围展开为空、集群类型不支持等）按参数错误返回
            raise ValidationError(str(exc))
        except Exception as exc:
            # DRS 查询失败（ClusterSqlError）等构建期异常统一收敛为 400，避免直接 500
            logger.exception(_("导出表结构流程构建失败"))
            raise ValidationError(_("导出表结构流程构建失败: {}").format(exc))
        logger.info("dts export schema flow started, root_id=%s, cluster_id=%s", root_id, data["cluster_id"])
        return Response({"root_id": root_id})
