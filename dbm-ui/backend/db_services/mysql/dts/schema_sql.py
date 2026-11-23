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
from rest_framework.exceptions import ValidationError

from backend.db_meta.models import Cluster
from backend.flow.utils.mysql.dts.schema_file import dts_schema_bkrepo_dir
from backend.ticket.constants import TicketType
from backend.utils.basic import generate_root_id


def build_hetero_schema_sql(bk_biz_id: int, data: dict, created_by: str = "") -> dict:
    """触发表结构导出流程，返回流程 root_id 供轮询进度。"""
    from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema import MysqlDtsExportSchemaFlow

    # 路由上的 bk_biz_id 已由业务级 DBManagePermission 鉴权，这里必须确认 cluster 属于该业务。
    # 只按 cluster_id 取集群会让有业务 A 权限的调用方导出业务 B 的表结构。
    bk_biz_id = int(bk_biz_id)
    cluster_id = data["cluster_id"]
    cluster = Cluster.objects.filter(id=cluster_id).first()
    if not cluster or cluster.bk_biz_id != bk_biz_id:
        raise ValidationError(_("集群 {} 不存在或不属于业务 {}").format(cluster_id, bk_biz_id))

    root_id = generate_root_id()
    flow_data = {
        "bk_biz_id": bk_biz_id,
        "cluster_id": data["cluster_id"],
        # 只接受调用方传入的创建人，不读请求体，避免伪造 FlowTree.created_by
        "created_by": created_by or "",
        "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO,
        "sync_scope": {
            "db_patterns": data["db_patterns"],
            "ignore_dbs": data.get("ignore_dbs") or [],
            "table_patterns": data["table_patterns"],
            "ignore_tables": data.get("ignore_tables") or [],
        },
    }
    mysql_dts_export_schema_flow = MysqlDtsExportSchemaFlow(root_id, flow_data)
    mysql_dts_export_schema_flow.run_flow()
    return {"root_id": root_id, "file_path": f"{dts_schema_bkrepo_dir(bk_biz_id)}/{root_id}_schema.sql"}
