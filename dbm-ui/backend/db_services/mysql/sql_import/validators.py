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
import posixpath
import re
import unicodedata
from collections import Counter
from typing import List

from django.utils.translation import gettext as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_services.mysql.sql_import.constants import MAX_UPLOAD_SQL_FILE_NAME_LENGTH

# 文件名允许：字母、数字、中文、下划线、连字符、点
SQL_FILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5.]+$")
# 路径允许：字母、数字、下划线、连字符，分段用单个斜杠连接。刻意不含点，避免 ".." 逃逸目录
SQL_FILE_PATH_PATTERN = re.compile(r"^[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*$")

MAX_SQL_FILE_PATH_LENGTH = 255
# 错误信息中展示的文件名最大长度，避免超长或含特殊字符的内容直接回显到前端
MAX_ERROR_DISPLAY_LENGTH = 50

# 语法检查接口的 execute_objects 中 sql_files 只是页面占位符，后端会用实际上传的文件名覆盖它，
# 前端固定传 "/"，这里放行该占位值，其余取值仍按真实文件名收敛
SQL_FILE_NAME_PLACEHOLDERS = {"/"}


def _display(value: str) -> str:
    """截断用于错误提示的原始值"""
    return value if len(value) <= MAX_ERROR_DISPLAY_LENGTH else f"{value[:MAX_ERROR_DISPLAY_LENGTH]}..."


def validate_sql_file_name(file_name: str, suffix: str = None) -> str:
    """
    校验 SQL 文件名合法性

    文件名最终会拼进制品库对象路径、作业平台下发地址，DBA 侧的校验脚本也会直接使用它，
    因此必须在服务端按白名单收敛。前端校验只能拦住正常操作，伪造请求无法拦截。

    @param file_name: 文件名，不含目录部分
    @param suffix: 期望后缀（如 .sql / .js），为空时只做通用校验
    @return: 校验通过的文件名
    """
    name = (file_name or "").strip()

    if not name:
        raise serializers.ValidationError(_("SQL 文件名不能为空"))

    if len(name) > MAX_UPLOAD_SQL_FILE_NAME_LENGTH:
        raise serializers.ValidationError(
            _("SQL 文件名[{}]超长，最多允许{}个字符").format(_display(name), MAX_UPLOAD_SQL_FILE_NAME_LENGTH)
        )

    if "\\" in name:
        raise serializers.ValidationError(_("SQL 文件名[{}]不允许包含路径分隔符").format(_display(name)))

    if ".." in name:
        raise serializers.ValidationError(_("SQL 文件名[{}]不允许包含 '..'").format(_display(name)))

    if name.startswith("."):
        raise serializers.ValidationError(_("SQL 文件名[{}]不允许以 '.' 开头").format(_display(name)))

    if any(char.isspace() or unicodedata.category(char) == "Cc" for char in name):
        raise serializers.ValidationError(_("SQL 文件名[{}]不允许包含空白或控制字符").format(_display(name)))

    if not SQL_FILE_NAME_PATTERN.fullmatch(name):
        raise serializers.ValidationError(_("SQL 文件名[{}]包含非法字符，仅允许字母、数字、中文、下划线、连字符和点").format(_display(name)))

    if suffix and not name.lower().endswith(suffix):
        raise serializers.ValidationError(_("SQL 文件名[{}]必须以{}结尾").format(_display(name), suffix))

    return name


def validate_sql_file_name_field(value: str) -> None:
    """
    Serializer 字段级校验器，仅做通用规则，后缀由上层按集群类型决定

    语法检查的 execute_objects 里 sql_files 是页面占位符（固定 "/"），随后会被实际的
    上传文件名整体覆盖，不会拼进制品库路径，因此这里单独放行，避免占位符被文件名规则误拒。
    """
    if (value or "").strip() in SQL_FILE_NAME_PLACEHOLDERS:
        return

    validate_sql_file_name(value)


def validate_sql_file_path(path: str) -> str:
    """
    校验文件在制品库中的目录路径

    路径由后端拼接生成（如 mysql/sqlfile/4），这里做纵深防御，避免上层数据被篡改后
    拼出可以逃逸到其它业务目录的访问路径。

    @param path: 制品库内的相对目录，首尾斜杠会被归一化掉
    @return: 校验通过并归一化后的路径
    """
    # 各 db 类型的路径常量写法不一致（如 oracle 带尾斜杠），统一归一化，避免拼出双斜杠
    value = (path or "").strip().strip("/")

    if not value:
        raise serializers.ValidationError(_("SQL 文件路径不能为空"))

    if len(value) > MAX_SQL_FILE_PATH_LENGTH:
        raise serializers.ValidationError(_("SQL 文件路径[{}]超长").format(_display(value)))

    if ".." in value:
        raise serializers.ValidationError(_("SQL 文件路径[{}]不允许包含 '..'").format(_display(value)))

    if not SQL_FILE_PATH_PATTERN.fullmatch(value):
        raise serializers.ValidationError(_("SQL 文件路径[{}]包含非法字符，仅允许字母、数字、下划线、连字符和斜杠").format(_display(value)))

    return value


def validate_sql_file_repo_path(path: str, suffix: str = None, base_path: str = None) -> str:
    """
    校验外部插件直调 API 传入的制品库对象路径

    sql_filenames 由 sql 执行插件直接调用接口传入，值是制品库里的完整对象键
    （如 sqlserver/sqlfile/198/xxx.sql），本身就是一个合法路径，不能按纯文件名字符集收敛。
    这里拆成「目录 + 文件名」分别校验。

    目录归属只认 base_path 前缀，不做「路径里出现过 sqlfile/{bk_biz_id} 就放行」这种包含判断：
    后者形同虚设，`mysql/sqlfile/199/sqlfile/198/a.sql`、`anything/else/sqlfile/198/a.sql`
    都能绕过，跨业务、跨库类型读取他人文件依然成立。收敛交给持有各自目录常量的 handler 做，
    serializer 层不知道集群类型（cluster_type 默认 mysql），无法凭 bk_biz_id 推出正确目录。

    @param path: 制品库内的相对对象路径，或纯文件名
    @param suffix: 期望后缀（如 .sql / .js），为空时只做通用校验
    @param base_path: 该集群类型对应的制品库业务目录，如 sqlserver/sqlfile/{biz}；
                      为空时只做字符、路径穿越与后缀校验
    @return: 归一化后的路径（去掉首尾斜杠），可直接作为制品库对象键使用
    """
    value = (path or "").strip()

    if not value:
        raise serializers.ValidationError(_("SQL 文件路径不能为空"))

    if "\\" in value:
        raise serializers.ValidationError(_("SQL 文件路径[{}]不允许包含路径分隔符 \\").format(_display(value)))

    if any(char.isspace() or unicodedata.category(char) == "Cc" for char in value):
        raise serializers.ValidationError(_("SQL 文件路径[{}]不允许包含空白或控制字符").format(_display(value)))

    # 插件也可能只传文件名，此时退回纯文件名规则
    dir_path, _sep, base_name = value.rpartition("/")
    if not dir_path:
        return validate_sql_file_name(value, suffix)

    dir_path = validate_sql_file_path(dir_path)
    file_name = validate_sql_file_name(base_name, suffix)
    normalized = f"{dir_path}/{file_name}"

    if base_path:
        base = validate_sql_file_path(base_path)
        # 必须是业务目录本身下的文件，或业务目录的子目录；不接受「包含即放行」
        if not normalized.startswith(f"{base}/"):
            raise serializers.ValidationError(_("SQL 文件路径[{}]必须位于 {}/ 目录下").format(_display(value), base))

    return normalized


def resolve_sql_file_repo_path(path: str, base_path: str, suffix: str = None) -> str:
    """
    把插件传入的「文件名」或「制品库路径」统一归一化为制品库对象键

    sql 执行插件直调语法检查接口时，历史上有两种传法：
    - 只传文件名（change.sql），由后端按集群类型拼上业务目录
    - 传制品库完整对象键（sqlserver/sqlfile/198/change.sql）
    两种都必须能跑，因此这里统一收敛：纯文件名按 base_path 拼成对象键，
    路径形式必须落在 base_path 之下，否则拒绝——这一步同时挡住了跨业务与跨库类型的读取。

    @param path: 插件传入的文件名或制品库路径
    @param base_path: 该集群类型对应的制品库业务目录，如 sqlserver/sqlfile/{biz}
    @param suffix: 期望后缀（如 .sql / .js）
    @return: 归一化后的制品库对象键
    """
    # 常量写法不一致（oracle 带尾斜杠），统一归一化，避免拼出双斜杠
    base = validate_sql_file_path(base_path)
    value = (path or "").strip()

    if "/" not in value:
        return f"{base}/{validate_sql_file_name(value, suffix)}"

    return validate_sql_file_repo_path(value, suffix, base)


def resolve_sql_file_repo_paths(paths: List[str], base_path: str, suffix: str = None) -> List[str]:
    """
    批量归一化插件传入的文件名 / 制品库路径，并校验这一批能被同一次语法检查覆盖

    语法检查下游的协议是「一个目录 + 一组文件名」（path + files），没有逐文件的路径，
    因此同一批必须满足两个前提，否则会出现「漏检但显示通过」：
    - 同目录：跨目录时非首个目录的文件会被下游当成首个目录下的同名文件，检查对象错位；
      handlers 又按首个文件取 dir_name，返回的 sql_path 与真正被检查的文件对不上
    - 文件名不重复：结果按 basename 归档，后一个会覆盖前一个的检查结果与 sql_path

    @param paths: 插件传入的文件名或制品库路径列表
    @param base_path: 该集群类型对应的制品库业务目录，如 sqlserver/sqlfile/{biz}
    @param suffix: 期望后缀（如 .sql / .js）
    @return: 归一化后的制品库对象键列表，顺序与入参一致
    """
    resolved = [resolve_sql_file_repo_path(path, base_path, suffix) for path in paths]

    dir_names = sorted({posixpath.dirname(path) for path in resolved})
    if len(dir_names) > 1:
        raise serializers.ValidationError(_("同一批 SQL 文件必须位于同一目录下，当前涉及目录：{}").format("、".join(dir_names)))

    names = [posixpath.basename(path) for path in resolved]
    duplicated = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicated:
        raise serializers.ValidationError(_("同一批 SQL 文件存在重复文件名[{}]，语法检查结果会互相覆盖").format("、".join(duplicated)))

    return resolved


def get_sql_file_suffix(cluster_type: str = None) -> str:
    """按集群类型返回允许的文件后缀"""
    if cluster_type == DBType.MongoDB.value:
        return ".js"

    return ".sql"
