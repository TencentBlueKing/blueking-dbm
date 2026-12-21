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
import json

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_services.mysql.sql_import import mock_data
from backend.db_services.mysql.sql_import.constants import (
    MAX_UPLOAD_SQL_FILE_COUNT,
    MAX_UPLOAD_SQL_FILE_SIZE,
    SQLCharset,
    SQLExecuteTicketMode,
    SQLImportMode,
)
from backend.exceptions import ValidationError
from backend.flow.models import StateType
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.constants import TicketType

from .validators import (
    get_sql_file_suffix,
    validate_sql_file_name,
    validate_sql_file_name_field,
    validate_sql_file_repo_path,
)


class ExecuteSQLObjectsSerializer(serializers.Serializer):
    dbnames = serializers.ListField(help_text=_("目标变更DB"), child=serializers.CharField())
    ignore_dbnames = serializers.ListField(help_text=_("忽略DB"), child=serializers.CharField(), required=False)
    sql_files = serializers.ListField(
        help_text=_("sql执行文件"), child=serializers.CharField(validators=[validate_sql_file_name_field])
    )


class SQLGrammarCheckClusterInfoSerializer(serializers.Serializer):
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    version = serializers.CharField(help_text=_("版本"))
    engine = serializers.CharField(help_text=_("默认存储引擎"), allow_blank=True)


class SQLGrammarCheckSerializer(serializers.Serializer):
    sql_content = serializers.CharField(help_text=_("sql语句"), required=False)
    sql_filenames = serializers.ListField(
        help_text=_("sql文件名列表"),
        child=serializers.CharField(trim_whitespace=False),
        required=False,
        allow_empty=False,
    )
    sql_files = serializers.ListField(
        help_text=_("sql文件列表"), child=serializers.FileField(help_text=_("sql文件"), required=False), required=False
    )
    cluster_type = serializers.ChoiceField(
        help_text=_("集群类型"), choices=DBType.get_choices(), required=False, default=DBType.MySQL
    )
    versions = serializers.ListField(help_text=_("版本列表"), child=serializers.CharField(), default=[], required=False)
    execute_objects = serializers.CharField(help_text=_("sql执行体信息"), required=False)

    cluster_info = serializers.CharField(help_text=_("集群信息列表"), required=False)

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_GRAMMAR_CHECK_REQUEST_DATA}

    def validate_execute_objects(self, value):
        execute_objects = json.loads(value)
        for execute_object in execute_objects:
            serializer = ExecuteSQLObjectsSerializer(data=execute_object)
            if not serializer.is_valid():
                raise serializers.ValidationError(serializer.errors)
        return execute_objects

    def validate_cluster_info(self, value):
        cluster_info = json.loads(value)
        for cluster in cluster_info:
            serializer = SQLGrammarCheckClusterInfoSerializer(data=cluster)
            if not serializer.is_valid():
                raise serializers.ValidationError(serializer.errors)
        return cluster_info

    def validate(self, attrs):
        if not (attrs.get("sql_content") or attrs.get("sql_files") or attrs.get("sql_filenames")):
            raise ValidationError(_("不允许语法检查的sql的内容为空！"))

        sql_files = attrs.get("sql_files") or []
        if len(sql_files) > MAX_UPLOAD_SQL_FILE_COUNT:
            raise ValidationError(_("最多上传{}个文件").format(MAX_UPLOAD_SQL_FILE_COUNT))

        suffix = get_sql_file_suffix(attrs.get("cluster_type"))

        for file in attrs.get("sql_files", []):
            if file.size > MAX_UPLOAD_SQL_FILE_SIZE:
                raise serializers.ValidationError(_("请保证单个文件[{}]不超过1G").format(file.name))
            # 浏览器上传的文件名可能带目录，只校验最终落库的 basename
            validate_sql_file_name(file.name.split("/")[-1], suffix)

        # 已在制品库中的文件同样需要校验。这类请求由 sql 执行插件直接调用接口传入，
        # 值是制品库的完整对象键（如 sqlserver/sqlfile/198/xxx.sql），按路径规则放行。
        # 目录归属这里不收敛：serializer 拿不到集群类型对应的目录（cluster_type 默认 mysql），
        # 由各 handler 用各自的 base_path 做前缀校验，见 resolve_sql_file_repo_path
        if attrs.get("sql_filenames"):
            attrs["sql_filenames"] = [
                validate_sql_file_repo_path(file_name, suffix) for file_name in attrs["sql_filenames"]
            ]

        return attrs


class SQLGrammarCheckResponseSerializer(serializers.Serializer):
    class SQLGrammarCheckResultSerializer(serializers.Serializer):
        syntax_fails = serializers.ListField(help_text=_("语法错误"), allow_empty=True, allow_null=True)
        highrisk_warnings = serializers.ListField(help_text=_("高危警告"), allow_empty=True, allow_null=True)
        bancommand_warnings = serializers.ListField(help_text=_("禁止命令"), allow_empty=True, allow_null=True)
        file_md5 = serializers.CharField(
            help_text=_("文件MD5指纹，用于执行前校验文件是否被篡改"), required=False, allow_null=True, allow_blank=True
        )

    sql_file_name = serializers.DictField(help_text=_("语法检查结果"), child=SQLGrammarCheckResultSerializer())

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_GRAMMAR_CHECK_RESPONSE_DATA}


class SQLCommonGrammarCheckExecuteObjectSerializer(serializers.Serializer):
    line_id = serializers.IntegerField(help_text=_("行号，由后端按行序覆盖"), required=False)
    sql_files = serializers.ListField(
        help_text=_("该行使用的sql文件名，必须出现在files中"),
        child=serializers.CharField(trim_whitespace=False),
        allow_empty=False,
    )
    dbnames = serializers.ListField(
        help_text=_("目标变更DB，可带%、?通配"), child=serializers.CharField(), required=False, default=list
    )
    ignore_dbnames = serializers.ListField(
        help_text=_("排除DB"), child=serializers.CharField(), required=False, default=list
    )


class SQLCommonGrammarCheckSerializer(serializers.Serializer):
    path = serializers.CharField(help_text=_("制品库中sql文件所在目录"))
    files = serializers.ListField(
        help_text=_("sql文件名列表，只接受单个文件名"),
        child=serializers.CharField(trim_whitespace=False),
        allow_empty=False,
    )
    execute_objects = serializers.ListSerializer(
        help_text=_("sql执行体信息"), child=SQLCommonGrammarCheckExecuteObjectSerializer(), required=False
    )

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_COMMON_GRAMMAR_CHECK_REQUEST_DATA}

    def validate(self, attrs):
        for execute_object in attrs.get("execute_objects") or []:
            unknown_files = set(execute_object["sql_files"]) - set(attrs["files"])
            if unknown_files:
                raise ValidationError(_("execute_objects中的sql文件{}必须出现在files中").format(sorted(unknown_files)))
        return attrs


class SQLSemanticCheckSerializer(serializers.Serializer):
    class ExecuteSQLObjectSerializer(ExecuteSQLObjectsSerializer):
        import_mode = serializers.ChoiceField(help_text=_("sql导入模式"), choices=SQLImportMode.get_choices())

        sql_files = serializers.ListField(
            help_text=_("sql执行文件"),
            child=serializers.CharField(trim_whitespace=False),
            allow_empty=False,
        )

    class SQLImportModeSerializer(serializers.Serializer):
        mode = serializers.ChoiceField(help_text=_("单据执行模式"), choices=SQLExecuteTicketMode.get_choices())
        trigger_time = DBTimezoneField(help_text=_("定时任务触发时间"), required=False, allow_blank=True)

    class SQLImportBackUpSerializer(serializers.Serializer):
        backup_on = serializers.CharField(help_text=_("备份源"), required=False)
        db_patterns = serializers.ListField(help_text=_("匹配DB列表"), child=serializers.CharField())
        table_patterns = serializers.ListField(help_text=_("匹配Table列表"), child=serializers.CharField())
        ignore_dbs = serializers.ListField(
            help_text=_("忽略DB列表"), child=serializers.CharField(), required=False, default=[]
        )
        ignore_tables = serializers.ListField(
            help_text=_("忽略Table列表"), child=serializers.CharField(), required=False, default=[]
        )

    charset = serializers.ChoiceField(
        help_text=_("字符集"), required=False, choices=SQLCharset.get_choices(), default=SQLCharset.DEFAULT.value
    )
    cluster_ids = serializers.ListField(help_text=_("集群ID列表"), child=serializers.IntegerField(), allow_empty=False)
    execute_objects = serializers.ListSerializer(help_text=_("sql执行体信息"), child=ExecuteSQLObjectSerializer())
    ticket_type = serializers.ChoiceField(help_text=_("单据类型"), choices=TicketType.get_choices())
    ticket_mode = SQLImportModeSerializer()
    backup = serializers.ListSerializer(help_text=_("备份信息"), child=SQLImportBackUpSerializer(), required=False)
    cluster_type = serializers.ChoiceField(
        help_text=_("集群类型，默认为mysql"), choices=DBType.get_choices(), required=False, default=DBType.MySQL
    )
    is_auto_commit = serializers.BooleanField(help_text=_("模拟执行成功后是否自动提单"), required=False, default=True)
    remark = serializers.CharField(help_text=_("提单备注"), required=False, default="", allow_blank=True)

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_SEMANTIC_CHECK_REQUEST_DATA}

    def validate(self, attrs):
        # sql_files 会被拼进制品库路径并下发到目标机，这里按集群类型再做一次完整校验
        suffix = get_sql_file_suffix(attrs.get("cluster_type"))
        for execute_object in attrs.get("execute_objects") or []:
            sql_files = execute_object.get("sql_files") or []
            if len(sql_files) > MAX_UPLOAD_SQL_FILE_COUNT:
                raise ValidationError(_("最多上传{}个文件").format(MAX_UPLOAD_SQL_FILE_COUNT))
            for sql_file in sql_files:
                validate_sql_file_name(sql_file, suffix)

        return attrs


class SQLSemanticCheckResponseSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))
    node_id = serializers.CharField(help_text=_("语义测试的node_id"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_SEMANTIC_CHECK_RESPONSE_DATA}


class ImportSQLForceSerializer(SQLSemanticCheckSerializer):
    class ExecuteObjectSerializer(serializers.Serializer):
        dbnames = serializers.ListField(help_text=_("目标变更DB"), child=serializers.CharField())
        ignore_dbnames = serializers.ListField(help_text=_("忽略DB"), child=serializers.CharField())
        # 支持sql文件或者sql内容
        sql_content = serializers.CharField(help_text=_("sql执行内容"), required=False, default=None)
        sql_files = serializers.ListField(
            help_text=_("sql执行文件"),
            child=serializers.CharField(trim_whitespace=False),
            required=False,
            default=None,
            allow_empty=False,
        )

    ticket_type = serializers.ChoiceField(help_text=_("单据类型"), choices=TicketType.get_choices(), required=False)
    execute_objects = serializers.ListSerializer(help_text=_("sql执行体信息"), child=ExecuteObjectSerializer())


class SQLUserConfigSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))
    is_auto_commit = serializers.BooleanField(help_text=_("是否自动创建单据"))
    is_skip_pause = serializers.BooleanField(help_text=_("是否自动跳过确认"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.SQL_TICKET_AUTO_COMMIT_REQUEST_DATA}


class QuerySQLUserConfigSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))


class QuerySQLUserConfigResponseSerializer(serializers.Serializer):
    is_auto_commit = serializers.BooleanField(help_text=_("是否自动创建单据"))
    is_skip_pause = serializers.BooleanField(help_text=_("是否自动跳过确认"))

    class Meta:
        swagger_schema_fields = {"example": {"is_auto_commit": True, "is_skip_pause": True}}


class GetUserSemanticListSerializer(serializers.Serializer):
    cluster_type = serializers.ChoiceField(
        help_text=_("集群类型mysql/tendbcluster,为空查询所有任务"), choices=DBType.get_choices(), required=False, default=""
    )

    class Meta:
        swagger_schema_fields = {"example": mock_data.USER_SEMANTIC_LIST_REQUEST_DATA}


class GetUserSemanticListResponseSerializer(serializers.Serializer):
    class SemanticInfoSerializer(serializers.Serializer):
        root_id = serializers.CharField(help_text=_("流程id"))
        created_at = serializers.CharField(help_text=_("创建时间"))
        status = serializers.ChoiceField(help_text=_("执行状态"), choices=StateType.get_choices())

    semantic_list = serializers.ListSerializer(help_text=_("语义检查执行信息列表"), child=SemanticInfoSerializer())

    class Meta:
        swagger_schema_fields = {"example": mock_data.USER_SEMANTIC_LIST_REQUEST_DATA}


class DeleteUserSemanticListSerializer(serializers.Serializer):
    # user = serializers.CharField(help_text=_("用户名"))
    task_ids = serializers.ListField(help_text=_("语义执行的root id列表"), child=serializers.CharField())
    cluster_type = serializers.ChoiceField(
        help_text=_("集群类型"), choices=DBType.get_choices(), required=False, default=""
    )

    class Meta:
        swagger_schema_fields = {"example": mock_data.DELETE_USER_SEMANTIC_LIST_REQUEST_DATA}


class RevokeSemanticCheckSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.REVOKE_SEMANTIC_CHECK_REQUEST_DATA}


class RevokeSemanticCheckResponseSerializer(serializers.Serializer):
    result = serializers.BooleanField(help_text=_("是否撤销成功"))
    message = serializers.CharField(help_text=_("撤销相关信息"))
    data = serializers.CharField(help_text=_("撤销相关数据"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.REVOKE_SEMANTIC_CHECK_RESPONSE_DATA}


class QuerySemanticDataSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.REVOKE_SEMANTIC_CHECK_REQUEST_DATA}


class QuerySemanticDataResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock_data.SEMANTIC_SQL_FILES}


class GetSemanticCheckResultLogsSerializer(serializers.Serializer):
    cluster_type = serializers.ChoiceField(help_text=_("集群类型"), choices=DBType.get_choices())
    root_id = serializers.CharField(help_text=_("流程id"))
    node_id = serializers.CharField(help_text=_("节点id"))


class GetSemanticCheckResultLogsResponseSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock_data.SEMANTIC_CHECK_RESULT_LOGS}


class GetSemanticExecResultSerializer(serializers.Serializer):
    root_id = serializers.CharField(help_text=_("流程id"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.REVOKE_SEMANTIC_CHECK_REQUEST_DATA}


class GetSemanticExecResultResSerializer(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": mock_data.SEMANTIC_EXEC_RESULT_DATA}
