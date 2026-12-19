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
from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.utils.translation import gettext_lazy as _

BKREPO_SQLFILE_PATH = "mysql/sqlfile/{biz}"
BKREPO_DBCONSOLE_DUMPFILE_PATH = "dbconsole/dump/{biz}"
BKREPO_SQLSERVER_DATA_EXPORT_PATH = "sqlserver/data_export/{biz}"

CACHE_SEMANTIC_TASK_FIELD = "{user}_{cluster_type}_semantic_check_task"
CACHE_SEMANTIC_DATA_FIELD = "{root_id}_semantic_data"
SQL_SEMANTIC_CHECK_DATA_EXPIRE_TIME = 7 * 24 * 60 * 60

# 语义检查流程(非语义测试节点)失败时的兜底错误信息
SEMANTIC_FLOW_ERROR_CACHE_KEY = "semantic_flow_error_{root_id}_{node_id}_{version_id}"
SEMANTIC_FLOW_ERROR_CACHE_TIME = 5 * 60
SEMANTIC_FLOW_ERROR_LINE_ID = -1
SEMANTIC_FLOW_ERROR_MAX_LOG_LINES = 5
SEMANTIC_FLOW_ERROR_MAX_MSG_LENGTH = 1000

# 最大预览SQL文件大小200MB
MAX_PREVIEW_SQL_FILE_SIZE = 200 * 1024 * 1024
# 最大上传SQL文件大小1G
MAX_UPLOAD_SQL_FILE_SIZE = 1024 * 1024 * 1024
# 单次 SQL 变更最多上传的文件数量
MAX_UPLOAD_SQL_FILE_COUNT = 200
# 最大上传SQL文件名长度
MAX_UPLOAD_SQL_FILE_NAME_LENGTH = 120


class SQLCharset(StrStructuredEnum):
    """sql语句的字符集类型"""

    DEFAULT = EnumField("default", _("DEFAULT"))
    UTF8 = EnumField("utf8", _("UTF8"))
    UTF8MB4 = EnumField("utf8mb4", _("UTF8MB4"))
    LATIN1 = EnumField("latin1", _("LATIN1"))
    GBK = EnumField("gbk", _("gbk"))
    GB2312 = EnumField("gb2312", _("gb2312"))


class SQLExecuteTicketMode(StrStructuredEnum):
    """
    SQL执行单据的执行模式
    """

    MANUAL = EnumField("manual", _("手动执行"))
    AUTO = EnumField("auto", _("自动执行"))
    TIMER = EnumField("timer", _("定时执行"))


class SQLImportMode(StrStructuredEnum):
    """
    SQL导入的模式
    """

    FILE = EnumField("file", _("文件上传"))
    MANUAL = EnumField("manual", _("手动输入"))


class SemanticExecStatus(StrStructuredEnum):
    """
    SQL语义执行状态
    """

    FAILED = EnumField("Failed", _("执行失败"))
    SUCCESS = EnumField("Success", _("执行成功"))
    LOAD_SCHEMA_FAILED = EnumField("LoadSchemaFailed", _("导入表结构失败"))
