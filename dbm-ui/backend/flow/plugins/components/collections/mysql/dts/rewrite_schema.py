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
from pipeline.component_framework.component import Component

from backend.components.sql_import.client import SQLSimulationApi
from backend.flow.plugins.components.collections.common.base_service import BaseService

VALID_UPLOAD_STATUSES = ("success", "skipped")
MAX_LOGGED_SYNTAX_FAILURES = 20
MAX_LOGGED_MISSING_SHARD_KEY_TABLES = 20


class MysqlDtsRewriteSchemaService(BaseService):
    """调用模拟执行服务将导出的表结构文件改写（注入 shard_key 注释）并上传制品库。

    支持透传源实例 MySQL 版本（kwargs.version），避免高版本语法/排序规则按默认低版本解析失败。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        bk_repo_base_path = kwargs.get("bk_repo_base_path") or ""
        sql_file = kwargs.get("sql_file") or ""
        if not bk_repo_base_path or not sql_file:
            self.log_error(_("表结构改写参数缺失: bk_repo_base_path={}, sql_file={}").format(bk_repo_base_path, sql_file))
            return False

        upload_path = kwargs.get("upload_path") or bk_repo_base_path
        upload_file_name = kwargs.get("upload_file_name") or ""
        version = (kwargs.get("version") or "").strip()

        payload = {
            "bk_repo_base_path": bk_repo_base_path,
            "sql_file": sql_file,
            "upload_path": upload_path,
        }
        if upload_file_name:
            payload["upload_file_name"] = upload_file_name
        if version:
            payload["version"] = version

        try:
            resp = SQLSimulationApi.rewrite_sql_file(payload, raw=True)
        except Exception as exc:  # pylint: disable=broad-except
            self.log_error(_("调用表结构改写接口异常: {}").format(exc))
            return False

        code = resp.get("code")
        msg = resp.get("message") or ""
        res_data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        syntax = res_data.get("syntax") or {}
        failures = syntax.get("failures") or []
        upload = res_data.get("upload") or {}
        upload_status = upload.get("status") or ""

        if code != 0 or not syntax.get("passed", False) or upload_status not in VALID_UPLOAD_STATUSES:
            self.log_error(
                _("表结构改写失败: code={}, message={}, upload_status={}, upload_message={}").format(
                    code,
                    msg,
                    upload_status,
                    upload.get("message") or "",
                )
            )
            for failure in failures[:MAX_LOGGED_SYNTAX_FAILURES]:
                self.log_error(
                    _("语法错误明细: line={}, error_code={}, error_msg={}, sql={}").format(
                        failure.get("line"),
                        failure.get("error_code"),
                        failure.get("error_msg"),
                        failure.get("sql_text"),
                    )
                )
            if len(failures) > MAX_LOGGED_SYNTAX_FAILURES:
                self.log_error(_("其余 {} 条语法错误已省略").format(len(failures) - MAX_LOGGED_SYNTAX_FAILURES))
            return False

        tables = res_data.get("tables") or []
        create_table_count = res_data.get("create_table_count", len(tables))
        changed_count = sum(1 for item in tables if item.get("changed"))
        missing_shard_key_tables = [
            str(item.get("table_name") or f"line:{item.get('line')}") for item in tables if not item.get("shard_key")
        ]
        target_full_path = (
            upload.get("full_path") or f"{upload_path}/{res_data.get('rewritten_file') or upload_file_name}"
        )

        self.log_info(
            _("表结构改写完成: 源文件={}/{}, 产物={}, 建表总数={}, 已改写表数={}, 上传状态={}").format(
                bk_repo_base_path,
                sql_file,
                target_full_path,
                create_table_count,
                changed_count,
                upload_status,
            )
        )
        if missing_shard_key_tables:
            self.log_warning(
                _("以下 {} 张表未自动推导出 shard_key，可在表结构编辑阶段按需补充: {}").format(
                    len(missing_shard_key_tables),
                    ", ".join(missing_shard_key_tables[:MAX_LOGGED_MISSING_SHARD_KEY_TABLES]),
                )
            )
        return True


class MysqlDtsRewriteSchemaComponent(Component):
    name = __name__
    code = "mysql_dts_rewrite_schema"
    bound_service = MysqlDtsRewriteSchemaService
