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
from backend.ticket.constants import TicketType
from backend.utils.basic import generate_root_id


def build_hetero_schema_sql(bk_biz_id: int, data: dict, created_by: str = "") -> dict:
    """触发表结构导出流程，返回流程 root_id 供轮询进度。"""
    from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema import MysqlDtsExportSchemaFlow

    root_id = generate_root_id()
    flow_data = {
        "bk_biz_id": bk_biz_id,
        "cluster_id": data["cluster_id"],
        # Builder 写 FlowTree 必读 created_by；兼容调用方把它放在 data 里
        "created_by": created_by or data.get("created_by") or "",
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
    return {"root_id": root_id, "file_path": f"/mysql/dts_schema/{bk_biz_id}/{root_id}_schema.sql"}
