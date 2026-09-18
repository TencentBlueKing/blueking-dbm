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
import os
from typing import Any, Dict, List, Optional

from django.core.files.uploadedfile import InMemoryUploadedFile

from backend.components.sql_import.client import SQLSimulationApi
from backend.db_services.mysql.sql_import.handlers import SQLHandler as MySQLSQLHandler
from backend.db_services.mysql.sql_import.validators import resolve_sql_file_repo_paths
from backend.db_services.sqlserver.sql_import.constants import BKREPO_SQLSERVER_SQLFILE_PATH


class SQLHandler(object):
    """
    封装sql导入相关处理操作
    """

    def __init__(self, bk_biz_id: int, context: Dict = None, cluster_type: str = ""):
        """
        @param bk_biz_id: 业务ID
        @param context: 上下文数据
        @param cluster_type: 集群类型
        """

        self.bk_biz_id = bk_biz_id
        self.context = context
        self.cluster_type = cluster_type

    @classmethod
    def upload_sql_file(
        cls, bk_biz_id: int, sql_content: str = None, sql_files: List[InMemoryUploadedFile] = None
    ) -> List[Dict[str, Any]]:
        """
        将sql文本或者sql文件上传到制品库
        @param bk_biz_id: 业务ID
        @param sql_content: sql 语句内容
        @param sql_files: sql 语句文件
        """
        # 逻辑同mysql的sql文件上传，直接复用即可
        upload_sql_path = BKREPO_SQLSERVER_SQLFILE_PATH.format(biz=bk_biz_id)
        sql_file_info_list = MySQLSQLHandler.upload_sql_file(
            upload_sql_path, sql_content, sql_files, encoding="utf8-bom"
        )
        for sql_file_info in sql_file_info_list:
            sql_file_info["raw_file_name"] = sql_file_info["sql_path"].split("/")[-1]
        return sql_file_info_list

    @staticmethod
    def grammar_check(
        bk_biz_id: int,
        sql_content: str = None,
        sql_filenames: List[str] = None,
        sql_files: List[InMemoryUploadedFile] = None,
        versions: list = None,
        default_storage_engine: list = None,
    ) -> Optional[Dict]:
        """
        sql 语法检查
        @param bk_biz_id: 业务ID
        @param sql_content: sql内容
        @param sql_filenames: sql文件名或制品库对象路径(已在制品库上传好了，适配sql执行插件形式)
        @param sql_files: sql文件
        @param versions 版本列表
        """
        if sql_filenames:
            # 插件可能传制品库对象路径，也可能只传文件名，统一归一化为对象键后再取目录。
            # 路径必须落在 sqlserver/sqlfile/{biz} 下，且同批次同目录、文件名不重复：
            # 下游只接受「一个目录 + 一组文件名」，跨目录或重名会漏检却显示通过
            base_path = BKREPO_SQLSERVER_SQLFILE_PATH.format(biz=bk_biz_id)
            sql_file_info_list = [
                {"sql_path": sql_path} for sql_path in resolve_sql_file_repo_paths(sql_filenames, base_path)
            ]
        else:
            upload_sql_path = BKREPO_SQLSERVER_SQLFILE_PATH.format(biz=bk_biz_id)
            sql_file_info_list = MySQLSQLHandler.upload_sql_file(upload_sql_path, sql_content, sql_files)
        file_name_list = [os.path.split(sql_file_info["sql_path"])[1] for sql_file_info in sql_file_info_list]
        dir_name = os.path.split(sql_file_info_list[0]["sql_path"])[0]
        check_result = SQLSimulationApi.sqlserver_grammar_check(
            params={"bk_biz_id": bk_biz_id, "path": dir_name, "files": file_name_list}
        )
        result_map = {result["file_name"]: result for result in check_result.get("results", [])}
        data = {}
        # 填充虚构sqlserver内容。
        for sql_file_info in sql_file_info_list:
            sql_path = sql_file_info["sql_path"]
            file_name = os.path.split(sql_path)[1]
            result = result_map.get(file_name, {})
            syntax_fails = []
            if result.get("status") == "fail":
                syntax_fails.append({"error_msg": result.get("message", "")})
            data[file_name] = {
                "syntax_fails": syntax_fails,
                "highrisk_warnings": "",
                "bancommand_warnings": "",
                "content": sql_file_info.get("sql_content"),
                "sql_path": sql_path,
                "raw_file_name": sql_file_info.get("raw_file_name"),
                "skip_check": "",
            }

        return data
