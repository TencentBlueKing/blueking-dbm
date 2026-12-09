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
from django.conf import settings

from backend.core.consts import BK_PKG_INSTALL_PATH
from backend.core.encrypt.constants import AsymmetricCipherConfigType
from backend.core.encrypt.handlers import AsymmetricHandler
from backend.db_services.mysql.sql_import.constants import BKREPO_SQLFILE_PATH
from backend.flow.consts import DBActuatorActionEnum, DBActuatorTypeEnum
from backend.flow.utils.base.bkrepo import get_bk_repo_url
from backend.flow.utils.mysql.act_payload.base.payload_base import PayloadBase
from backend.flow.utils.mysql.act_payload.mixed.account_mixed.mysql_account_mixed import MySQLAccountMixed


def build_semantic_dump_schema_payload(
    bk_cloud_id: int, ticket_data: dict, cluster: dict, ip: str, runtime_account: dict
) -> dict:
    """组装 SQL 语义测试备份库表结构的 db-actuator payload"""
    db_cloud_token = AsymmetricHandler.encrypt(
        name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{bk_cloud_id}_dbactuator_token"
    )
    upload_sql_path = BKREPO_SQLFILE_PATH.format(biz=ticket_data["bk_biz_id"])
    return {
        "db_type": DBActuatorTypeEnum.MySQL.value,
        "action": DBActuatorActionEnum.SemanticDumpSchema.value,
        "payload": {
            "general": {"runtime_account": runtime_account},
            "extend": {
                "bk_cloud_id": bk_cloud_id,
                "db_cloud_token": db_cloud_token,
                "host": ip,
                "port": cluster["port"],
                "charset": ticket_data["charset"],
                "dump_all": cluster.get("dump_all", True),
                "parse_need_dump_dbs": cluster.get("parse_need_dump_dbs", []),
                "parse_create_dbs": cluster.get("parse_create_dbs", []),
                "execute_objects": cluster.get("execute_objects", None),
                "just_dump_special_tbls": cluster.get("just_dump_special_tbls", False),
                "special_tbls": cluster.get("special_tbls", []),
                "backup_file_name": f"{cluster['semantic_dump_schema_file_name']}",
                "backup_file_name_suffix": f"{cluster['semantic_dump_schema_file_name_suffix']}",
                "backup_dir": BK_PKG_INSTALL_PATH,
                "fileserver": {
                    "url": get_bk_repo_url(bk_cloud_id),
                    "bucket": settings.BKREPO_BUCKET,
                    "username": settings.BKREPO_USERNAME,
                    "password": settings.BKREPO_PASSWORD,
                    "project": settings.BKREPO_PROJECT,
                    "upload_path": upload_sql_path,
                },
            },
        },
    }


class SemanticDumpSchemaPayload(PayloadBase, MySQLAccountMixed):
    """SQL 语义测试备份库表结构专用 Payload，仅注入临时 admin 账号，避免不必要的 dbm-priv 调用"""

    def get_semantic_dump_schema_payload(self, **kwargs) -> dict:
        return build_semantic_dump_schema_payload(
            bk_cloud_id=self.bk_cloud_id,
            ticket_data=self.ticket_data,
            cluster=self.cluster,
            ip=kwargs["ip"],
            runtime_account=self.mysql_admin_account(self.ticket_data),
        )
