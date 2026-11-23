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
import posixpath
import re
from typing import Dict, List

from django.utils.translation import gettext as _

from backend.components.sql_import.client import SQLSimulationApi
from backend.exceptions import ApiResultError, AppBaseException, ValidationError

logger = logging.getLogger("flow")

# SQL 文件名白名单：仅字母数字点线横线且以 .sql 结尾，防路径穿越与 shell 模式注入
# 配合 fullmatch 使用，拒绝尾随换行等脏字符
SQL_FILE_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.sql")


def is_valid_sql_file_name(file_name: str) -> bool:
    """校验 SQL 文件名是否合法。"""
    return bool(SQL_FILE_NAME_PATTERN.fullmatch(file_name))


def is_dts_schema_file_path(schema_file_path: str, bk_biz_id: int = 0) -> bool:
    """校验表结构文件路径是否位于 mysql/dts_schema/{biz}/ 目录下且文件名合法。"""
    file_dir, file_name = posixpath.split(schema_file_path)
    if not is_valid_sql_file_name(file_name):
        return False
    if bk_biz_id:
        return file_dir == "mysql/dts_schema/{}".format(bk_biz_id)
    return file_dir.startswith("mysql/dts_schema/")


def dts_schema_bkrepo_dir(bk_biz_id: int) -> str:
    """DTS 表结构文件在 bkrepo 的目录，符合 {db_type}/{file_type}/{bk_biz_id} 鉴权形状。"""
    return f"mysql/dts_schema/{bk_biz_id}"


def parse_schema_tables(schema_file_path: str) -> Dict[str, List[str]]:
    """调 dbsimulation 解析表结构文件，返回 {db: [table, ...]}（仅 CREATE TABLE 语句）。

    解析由 dbsimulation 的 tmysqlparse 完成，可识别 mysqldump 标准产物及编辑产物；
    文件不可读或任一语句语法错误都会失败，统一收敛为 ValueError 供校验器转为行错误。
    """
    path, file_name = posixpath.split(schema_file_path)
    try:
        resp = SQLSimulationApi.parse_file_schema_tables({"path": path, "files": [file_name]}, raw=True)
    except Exception as err:
        raise ValueError(_("解析表结构文件 {} 失败: {}").format(schema_file_path, err))
    if resp["code"] != 0:
        raise ValueError(_("解析表结构文件 {} 失败: {}").format(schema_file_path, resp["message"]))
    db_tables = resp["data"]["db_tables"]
    if not db_tables:
        raise ValueError(_("表结构文件 {} 解析不到任何库表，请确认文件为 mysqldump 标准产物").format(schema_file_path))
    return {item["db_name"]: item["tables"] for item in db_tables}


def parse_schema_shardkey(bk_biz_id: int, path: str, file_name: str) -> dict:
    """解析表结构文件的库表、分片键及行号。语法错误由 dbsimulation 整文件失败，不返回部分结果。"""
    path = (path or "").strip().lstrip("/")
    file_name = (file_name or "").strip().lstrip("/")
    schema_file_path = posixpath.join(path, file_name)
    if not is_dts_schema_file_path(schema_file_path, bk_biz_id):
        raise ValidationError(_("表结构文件必须位于 mysql/dts_schema/{}/ 且文件名合法").format(bk_biz_id))
    try:
        resp = SQLSimulationApi.parse_file_schema_shardkey({"path": path, "file": file_name}, raw=True)
    except AppBaseException:
        raise
    except Exception as err:
        raise ApiResultError(_("解析表结构文件 {} 失败: {}").format(schema_file_path, err))
    if not isinstance(resp, dict) or resp.get("code") != 0:
        message = resp.get("message") if isinstance(resp, dict) else _("解析表结构文件失败")
        code = resp.get("code") if isinstance(resp, dict) else None
        raise ApiResultError(message or _("解析表结构文件失败"), code=code, data=None)
    return resp.get("data")
