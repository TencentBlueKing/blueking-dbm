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

import re
from dataclasses import dataclass

from django.utils.translation import gettext as _

from backend.components.db_remote_service.client import DRSApi
from backend.flow.utils.mysql.dts.constants import is_dts_system_db
from backend.flow.utils.mysql.mysql_version_parse import get_online_mysql_version

_SAFE_VARIABLE_NAME_RE = re.compile(r"^[a-zA-Z0-9_]+$")


@dataclass
class Endpoint:
    ip: str
    port: int
    bk_cloud_id: int
    cluster_id: int

    @property
    def address(self) -> str:
        return f"{self.ip}:{self.port}"


class PrecheckCollectError(Exception):
    """DTS 预检查采集失败。"""


def _query(endpoint: Endpoint, sql: str) -> list[dict]:
    try:
        response = DRSApi.short_rpc(
            {
                "addresses": [endpoint.address],
                "cmds": [sql],
                "force": False,
                "bk_cloud_id": endpoint.bk_cloud_id,
            }
        )
        if not response:
            raise ValueError("DRS returned an empty response")
        instance_result = response[0]
        if instance_result.get("error_msg"):
            raise ValueError(instance_result["error_msg"])
        command_results = instance_result.get("cmd_results") or []
        if not command_results:
            raise ValueError("DRS returned no command result")
        command_result = command_results[0]
        if command_result.get("error_msg"):
            raise ValueError(command_result["error_msg"])
        return command_result.get("table_data") or []
    except PrecheckCollectError:
        raise
    except Exception as exc:
        raise PrecheckCollectError(
            _("集群 {} 实例 {} 查询失败: {}").format(endpoint.cluster_id, endpoint.address, exc)
        ) from exc


def _row_get(row, *keys):
    if isinstance(row, dict):
        lowered = {str(key).lower(): value for key, value in row.items()}
        for key in keys:
            if key.lower() in lowered:
                return lowered[key.lower()]
        return None
    if isinstance(row, (list, tuple)) and len(row) >= 2:
        if keys and keys[0].lower() in {"variable_name", "variable"}:
            return row[0]
        return row[1]
    return None


def _parse_variable_rows(rows: list) -> dict[str, str]:
    result = {}
    for row in rows or []:
        name = _row_get(row, "Variable_name", "variable_name")
        if name is None or str(name).strip() == "":
            continue
        value = _row_get(row, "Value", "value")
        result[str(name).strip().lower()] = "" if value is None else str(value)
    return result


class InstanceCollector:
    def __init__(self, endpoint: Endpoint) -> None:
        self.endpoint = endpoint

    def query(self, sql: str) -> list[dict]:
        return _query(self.endpoint, sql)

    def mysql_version(self) -> str:
        try:
            version = get_online_mysql_version(
                self.endpoint.ip,
                self.endpoint.port,
                self.endpoint.bk_cloud_id,
            )
        except Exception as exc:
            raise PrecheckCollectError(
                _("集群 {} 实例 {} 版本采集失败: {}").format(self.endpoint.cluster_id, self.endpoint.address, exc)
            ) from exc
        if not version:
            raise PrecheckCollectError(_("集群 {} 实例 {} 版本为空").format(self.endpoint.cluster_id, self.endpoint.address))
        return version

    def user_schemas(self) -> list[str]:
        """采集实例上的业务库列表，排除系统库与 DTS 元数据库（大小写不敏感）。"""
        rows = _query(self.endpoint, "SHOW DATABASES")
        schemas = []
        for row in rows:
            schema = row.get("Database") or row.get("database")
            if schema and not is_dts_system_db(schema):
                schemas.append(schema)
        return schemas

    def global_variables(self, names: list[str]) -> dict[str, str]:
        if not names:
            return {}
        unique = []
        seen = set()
        for name in names:
            key = str(name).strip().lower()
            if not key or key in seen:
                continue
            if not _SAFE_VARIABLE_NAME_RE.match(key):
                raise PrecheckCollectError(_("非法的 MySQL 变量名: {}").format(name))
            seen.add(key)
            unique.append(key)
        sql = "SHOW GLOBAL VARIABLES WHERE Variable_name IN ({})".format(", ".join(f"'{name}'" for name in unique))
        result = _parse_variable_rows(_query(self.endpoint, sql))
        # IN 查询偶发漏行时，按变量名再取一次。空字符串是合法值，不能当成没查到。
        for name in unique:
            if name in result:
                continue
            fallback = _parse_variable_rows(
                _query(self.endpoint, "SHOW GLOBAL VARIABLES WHERE Variable_name = '{}'".format(name))
            )
            if name in fallback:
                result[name] = fallback[name]
        # 重查仍未返回的变量保留为缺失，不能和 sql_mode 等合法空值混在一起。
        return {name: result[name] for name in unique if name in result}
