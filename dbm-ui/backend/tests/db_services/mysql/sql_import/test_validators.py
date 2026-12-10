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
import pytest
from rest_framework import serializers

from backend.db_services.mysql.sql_import.constants import MAX_UPLOAD_SQL_FILE_NAME_LENGTH
from backend.db_services.mysql.sql_import.validators import (
    resolve_sql_file_repo_path,
    resolve_sql_file_repo_paths,
    validate_sql_file_name,
    validate_sql_file_name_field,
    validate_sql_file_repo_path,
)

# 语法检查 execute_objects[].sql_files 的页面占位符，字段级校验器必须放行
PLACEHOLDER_CASES = ["/", " / ", "  /  "]

# 放行的真实文件名（字段级校验器，不带后缀约束）
ALLOWED_NAMES = [
    "a.sql",
    "A.SQL",
    "update_user.sql",
    "update-user.sql",
    "update_user_01.sql",
    "v1.0.0.sql",
    "变更脚本.sql",
    "测试_01-02.sql",
    "员工表-2026.SQL",
    "123456.sql",
    "a",
    "README",
    " a.sql ",  # 前后空白会被 strip 掉，内部空白才拦截
]

# 拦截的文件名：(取值, 错误信息关键字)
REJECTED_NAMES = [
    ("", "不能为空"),
    ("   ", "不能为空"),
    (None, "不能为空"),
    ("a\\b.sql", "路径分隔符"),
    ("..\\a.sql", "路径分隔符"),
    ("../a.sql", "'..'"),
    ("a..sql", "'..'"),
    (".hidden.sql", "以 '.' 开头"),
    ("a b.sql", "空白或控制字符"),
    ("a\tb.sql", "空白或控制字符"),
    ("a\nb.sql", "空白或控制字符"),
    ("a\x00.sql", "空白或控制字符"),
    ("a/b.sql", "非法字符"),
    ("/etc/passwd", "非法字符"),
    ("/var/lib/a.sql", "非法字符"),
    ("a;b.sql", "非法字符"),
    ("a'b.sql", "非法字符"),
    ('a"b.sql', "非法字符"),
    ("$(whoami).sql", "非法字符"),
    ("a*.sql", "非法字符"),
    ("a?.sql", "非法字符"),
    ("a|b.sql", "非法字符"),
    ("a>b.sql", "非法字符"),
    ("a#b.sql", "非法字符"),
    ("a@b.sql", "非法字符"),
    ("a%b.sql", "非法字符"),
    ("a&b.sql", "非法字符"),
    ("a~b.sql", "非法字符"),
    ("sqlé.sql", "非法字符"),
    ("テスト.sql", "非法字符"),
    ("ａ.sql", "非法字符"),  # 全角字母
]

# 后缀校验：(取值, suffix, 是否放行)
SUFFIX_CASES = [
    ("a.sql", ".sql", True),
    ("A.SQL", ".sql", True),
    ("a.js", ".js", True),
    ("a.txt", ".sql", False),
    ("a.sql.bak", ".sql", False),
    ("a.sql", ".js", False),
]


class TestValidateSQLFileNameField:
    """字段级校验器：语法检查 execute_objects[].sql_files"""

    @pytest.mark.parametrize("value", PLACEHOLDER_CASES)
    def test_placeholder_is_allowed(self, value):
        """占位符 "/" 放行"""
        assert validate_sql_file_name_field(value) is None

    @pytest.mark.parametrize("value", ALLOWED_NAMES)
    def test_allowed_names(self, value):
        """常规文件名放行"""
        assert validate_sql_file_name_field(value) is None

    @pytest.mark.parametrize("value,error", REJECTED_NAMES)
    def test_rejected_names(self, value, error):
        """非法文件名拦截，错误信息可读"""
        with pytest.raises(serializers.ValidationError) as exc:
            validate_sql_file_name_field(value)
        assert error in str(exc.value)

    def test_length_boundary(self):
        """长度边界：120 个字符放行，121 个字符拦截"""
        limited = MAX_UPLOAD_SQL_FILE_NAME_LENGTH
        assert validate_sql_file_name_field("a" * (limited - 4) + ".sql") is None

        with pytest.raises(serializers.ValidationError) as exc:
            validate_sql_file_name_field("a" * (limited - 3) + ".sql")
        assert "超长" in str(exc.value)


class TestValidateSQLFileName:
    """通用文件名校验：suffix 为空时也拒绝占位符"""

    def test_placeholder_rejected_without_field_validator(self):
        """占位符只在字段级校验器放行，通用校验不认"""
        with pytest.raises(serializers.ValidationError) as exc:
            validate_sql_file_name("/")
        assert "非法字符" in str(exc.value)

    @pytest.mark.parametrize("value,suffix,allowed", SUFFIX_CASES)
    def test_suffix(self, value, suffix, allowed):
        """后缀校验：.sql 用于 MySQL/TenDBCluster，.js 用于 MongoDB"""
        if allowed:
            assert validate_sql_file_name(value, suffix)
        else:
            with pytest.raises(serializers.ValidationError) as exc:
                validate_sql_file_name(value, suffix)
            assert "必须以" in str(exc.value)

    def test_strip_return_value(self):
        """通用校验返回归一化后的文件名"""
        assert validate_sql_file_name("  a.sql  ") == "a.sql"


# 插件直调传入的制品库对象路径：(取值, base_path)，全部应放行
ALLOWED_REPO_PATHS = [
    ("sqlserver/sqlfile/198/a.sql", "sqlserver/sqlfile/198"),
    ("sqlserver/sqlfile/198/CH_GlobalDB_CraftLimitStats_delete_EV_261210.sql", "sqlserver/sqlfile/198"),
    ("sqlserver/sqlfile/198/sub/a.sql", "sqlserver/sqlfile/198"),  # 允许业务目录下再分目录
    ("/sqlserver/sqlfile/198/a.sql", "sqlserver/sqlfile/198"),  # 首尾斜杠会被归一化
    ("mysql/sqlfile/198/a.sql", "mysql/sqlfile/198"),
    ("oracle/sqlfile/198/a.sql", "oracle/sqlfile/198/"),  # oracle 常量带尾斜杠
    ("sqlserver/sqlfile/198/a.sql", None),  # 无 base_path 时只做字符校验
    ("change.sql", None),  # 插件也可能只传文件名
]

# 拦截的路径：(取值, base_path, 错误信息关键字)
REJECTED_REPO_PATHS = [
    ("", "sqlserver/sqlfile/198", "不能为空"),
    ("sqlserver/sqlfile/199/a.sql", "sqlserver/sqlfile/198", "必须位于"),  # 跨业务
    # 「包含 sqlfile/{biz} 即放行」的绕过路径，必须按前缀收敛拦住
    ("mysql/sqlfile/199/sqlfile/198/a.sql", "mysql/sqlfile/198", "必须位于"),
    ("anything/else/sqlfile/198/a.sql", "mysql/sqlfile/198", "必须位于"),
    ("sqlfile/198/a.sql", "mysql/sqlfile/198", "必须位于"),
    ("mysql2/sqlfile/198/a.sql", "mysql/sqlfile/198", "必须位于"),  # 前缀相同但目录不同
    ("mysql/sqlfile/1980/a.sql", "mysql/sqlfile/198", "必须位于"),  # biz 前缀相同但不是同一目录
    ("sqlserver/sqlfile/198/a.sql", "mysql/sqlfile/198", "必须位于"),  # 跨库类型目录
    ("sqlserver/other/198/a.sql", "sqlserver/sqlfile/198", "必须位于"),  # 不在 sqlfile 目录下
    ("sqlserver/sqlfile/198/../199/a.sql", "sqlserver/sqlfile/198", "'..'"),
    ("sqlserver/sqlfile/198/../../etc/passwd", "sqlserver/sqlfile/198", "'..'"),
    ("sqlserver\\sqlfile\\198\\a.sql", "sqlserver/sqlfile/198", "路径分隔符"),
    ("sqlserver/sqlfile/198/a b.sql", "sqlserver/sqlfile/198", "空白或控制字符"),
    ("sqlserver/sqlfile/198/a;b.sql", "sqlserver/sqlfile/198", "非法字符"),
    ("sqlserver/sqlfile/198/.hidden.sql", "sqlserver/sqlfile/198", "以 '.' 开头"),
]


class TestValidateSQLFileRepoPath:
    """制品库路径校验：sql_filenames 由插件直调传入，值是完整对象键"""

    @pytest.mark.parametrize("value,base_path", ALLOWED_REPO_PATHS)
    def test_allowed_repo_paths(self, value, base_path):
        """合法的制品库路径放行，返回值可直接作为对象键"""
        assert validate_sql_file_repo_path(value, None, base_path) == value.strip("/")

    @pytest.mark.parametrize("value,base_path,error", REJECTED_REPO_PATHS)
    def test_rejected_repo_paths(self, value, base_path, error):
        """非法路径拦截，错误信息可读"""
        with pytest.raises(serializers.ValidationError) as exc:
            validate_sql_file_repo_path(value, None, base_path)
        assert error in str(exc.value)

    def test_prefix_bypass_rejected(self):
        """回归用例：「sqlfile/{biz} 出现在任意位置」不能再被当成合法业务目录"""
        base = "mysql/sqlfile/198"
        for bypass in (
            "mysql/sqlfile/199/sqlfile/198/a.sql",
            "sqlfile/198/a.sql",
            "anything/else/sqlfile/198/a.sql",
            "sqlserver/sqlfile/198/a.sql",
        ):
            with pytest.raises(serializers.ValidationError) as exc:
                validate_sql_file_repo_path(bypass, None, base)
            assert "必须位于" in str(exc.value)

    def test_suffix(self):
        """后缀按集群类型收敛"""
        assert validate_sql_file_repo_path("mysql/sqlfile/198/a.sql", ".sql", "mysql/sqlfile/198")
        # MongoDB 集群也走 mysql 的制品库目录，只是后缀换成 .js
        assert validate_sql_file_repo_path("mysql/sqlfile/198/a.js", ".js", "mysql/sqlfile/198")

        with pytest.raises(serializers.ValidationError) as exc:
            validate_sql_file_repo_path("mysql/sqlfile/198/a.txt", ".sql", "mysql/sqlfile/198")
        assert "必须以" in str(exc.value)

    def test_repo_path_not_rejected_as_file_name(self):
        """回归用例：路径中的斜杠不能再被当成文件名字符集校验"""
        path = "sqlserver/sqlfile/198/CH_GlobalDB_CraftLimitStats_delete_EV_261210.sql"
        # 按纯文件名校验必挂，这是 8700100 的根因
        with pytest.raises(serializers.ValidationError):
            validate_sql_file_name(path, ".sql")
        # 按路径校验必须放行
        assert validate_sql_file_repo_path(path, ".sql", "sqlserver/sqlfile/198") == path


class TestResolveSQLFileRepoPath:
    """入参归一化：插件传文件名和传制品库路径两种形式都要能用"""

    def test_file_name_joined_with_base_path(self):
        """只传文件名时按集群类型拼上业务目录"""
        assert (
            resolve_sql_file_repo_path("change.sql", "sqlserver/sqlfile/198", ".sql")
            == "sqlserver/sqlfile/198/change.sql"
        )
        # oracle 的路径常量带尾斜杠，不能拼出双斜杠
        assert (
            resolve_sql_file_repo_path("change.sql", "oracle/sqlfile/198/", ".sql") == "oracle/sqlfile/198/change.sql"
        )

    def test_repo_path_kept_as_is(self):
        """传完整对象键时原样使用，不再重复拼业务目录"""
        path = "sqlserver/sqlfile/198/change.sql"
        assert resolve_sql_file_repo_path(path, "sqlserver/sqlfile/198", ".sql") == path

    def test_illegal_input_still_rejected(self):
        """归一化不能绕过原有校验"""
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_path("../../etc/passwd", "sqlserver/sqlfile/198")
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_path("sqlserver/sqlfile/199/change.sql", "sqlserver/sqlfile/198")
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_path("change.txt", "sqlserver/sqlfile/198", ".sql")

    def test_cross_db_type_and_nested_bypass_rejected(self):
        """回归用例：跨库类型目录、以及嵌套 sqlfile/{biz} 的绕过路径"""
        with pytest.raises(serializers.ValidationError) as exc:
            # mysql 接口传 sqlserver 目录
            resolve_sql_file_repo_path("sqlserver/sqlfile/198/a.sql", "mysql/sqlfile/198")
        assert "mysql/sqlfile/198" in str(exc.value)

        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_path("mysql/sqlfile/199/sqlfile/198/a.sql", "mysql/sqlfile/198")

        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_path("sqlfile/198/a.sql", "mysql/sqlfile/198")


class TestResolveSQLFileRepoPaths:
    """批量归一化：下游是「一个目录 + 一组文件名」，同批次必须同目录且不重名"""

    def test_same_dir_pass(self):
        """同目录多文件正常放行，顺序与入参一致"""
        paths = [
            "sqlserver/sqlfile/198/x/a.sql",
            "sqlserver/sqlfile/198/x/b.sql",
            "sqlserver/sqlfile/198/x/c.sql",
        ]
        assert resolve_sql_file_repo_paths(paths, "sqlserver/sqlfile/198") == paths

    def test_file_name_and_path_mixed_pass(self):
        """文件名与路径混传，拼出的目录仍一致"""
        assert resolve_sql_file_repo_paths(["change.sql", "sqlserver/sqlfile/198/b.sql"], "sqlserver/sqlfile/198") == [
            "sqlserver/sqlfile/198/change.sql",
            "sqlserver/sqlfile/198/b.sql",
        ]

    def test_root_and_sub_dir_mixed_rejected(self):
        """业务根目录与子目录混传同样算跨目录"""
        with pytest.raises(serializers.ValidationError) as exc:
            resolve_sql_file_repo_paths(["change.sql", "sqlserver/sqlfile/198/x/b.sql"], "sqlserver/sqlfile/198")
        assert "同一目录" in str(exc.value)

    def test_cross_dir_rejected(self):
        """跨目录必须报错：下游只接受一个 path，非首个目录的文件会被漏检却显示通过"""
        with pytest.raises(serializers.ValidationError) as exc:
            resolve_sql_file_repo_paths(
                ["sqlserver/sqlfile/198/x/a.sql", "sqlserver/sqlfile/198/y/a.sql"], "sqlserver/sqlfile/198"
            )
        assert "同一目录" in str(exc.value)

    def test_duplicate_file_name_rejected(self):
        """重名必须报错：结果按 basename 归档会互相覆盖"""
        with pytest.raises(serializers.ValidationError) as exc:
            resolve_sql_file_repo_paths(
                ["sqlserver/sqlfile/198/x/a.sql", "sqlserver/sqlfile/198/x/a.sql"], "sqlserver/sqlfile/198"
            )
        assert "重复文件名" in str(exc.value)

    def test_duplicate_after_normalize_rejected(self):
        """归一化后重名也要拦住（同一个文件被传了两种写法）"""
        with pytest.raises(serializers.ValidationError) as exc:
            resolve_sql_file_repo_paths(
                ["/sqlserver/sqlfile/198/x/a.sql", "sqlserver/sqlfile/198/x/a.sql"], "sqlserver/sqlfile/198"
            )
        assert "重复文件名" in str(exc.value)

    def test_illegal_path_still_rejected(self):
        """批量入口不能绕过单文件校验"""
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_paths(["../../etc/passwd"], "sqlserver/sqlfile/198")
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_paths(["sqlserver/sqlfile/199/a.sql"], "sqlserver/sqlfile/198")
        with pytest.raises(serializers.ValidationError):
            resolve_sql_file_repo_paths(["sqlserver/sqlfile/198/a.txt"], "sqlserver/sqlfile/198", ".sql")
