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
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from backend import env
from backend.configuration.models import FunctionController
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, DBModule
from backend.ticket.builders.common.base import CommonValidate
from backend.ticket.builders.mysql.mysql_ha_apply import MysqlHAApplyDetailSerializer, MysqlHAApplyFlowParamBuilder
from backend.ticket.builders.mysql.mysql_single_apply import (
    MysqlSingleApplyDetailSerializer,
    MysqlSingleApplyFlowParamBuilder,
)
from backend.ticket.handler import CheckDomainRepeatHandler

pytestmark = pytest.mark.django_db


def _enable_community(monkeypatch):
    monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", True)


def _ticket_ctx():
    return SimpleNamespace(
        db_module_map={1: "dbm"},
        db_module_id__biz_id_map={1: 2},
        app_abbr_map={2: "dba"},
    )


class TestClusterDomainSuffix:
    @pytest.mark.parametrize(
        "suffix,expected",
        [
            ("db", True),
            ("db.example.com", True),
            ("a.b.c.d.e", True),
            ("a.b.c.d.e.f", False),
            ("bad_suffix", False),
            ("-db.example.com", False),
            ("", False),
            (("a" * 63 + ".") * 4 + "a" * 63, False),
        ],
    )
    def test_validate_domain_suffix(self, suffix, expected):
        if expected:
            assert ClusterType.validate_domain_suffix(suffix) == suffix
        else:
            with pytest.raises(ValidationError):
                ClusterType.validate_domain_suffix(suffix)

    def test_mysql_template_reads_suffix_dynamically(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")

        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db.example.com"
        assert ClusterType.get_mysql_domain_template("master").endswith(".db.example.com")
        assert ClusterType.get_mysql_domain_template("slave").endswith(".db.example.com")
        assert ClusterType.get_domain_template_map()[ClusterType.TenDBHA].endswith(".db.example.com")

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db")
        assert ClusterType.get_mysql_domain_template("master").endswith(".db")

    def test_domain_suffix_follows_env(self, monkeypatch):
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", False)
        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db"

        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", True)
        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db.example.com"
        assert ClusterType.get_domain_suffix(ClusterType.Es) == "db.example.com"

    def test_validate_generate_domain_rejects_invalid_suffix(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "bad_suffix")
        with pytest.raises(ValidationError):
            CommonValidate.validate_generate_domain(ClusterType.Es, "es", "cluster", "dba")

    def test_validate_generate_domain_uses_cluster_type_not_prefix(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        captured = []
        monkeypatch.setattr(
            CommonValidate, "_validate_domain_valid", classmethod(lambda cls, domain: captured.append(domain))
        )

        CommonValidate.validate_generate_domain(ClusterType.RedisInstance, "cache", "c1", "dba")
        CommonValidate.validate_generate_domain(ClusterType.TenDBCluster, "spider", "c1", "dba")

        assert captured == ["cache.c1.dba.db.example.com", "spider.c1.dba.db"]

    def test_validate_generate_domain_rejects_overlong_suffix(self, monkeypatch):
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", ("a" * 63 + ".") * 4 + "a" * 63)
        with pytest.raises(ValidationError):
            CommonValidate.validate_cluster_domain_suffix(env.CLUSTER_DOMAIN_SUFFIX)

    def test_single_apply_persists_master_domain_on_validate(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        attrs = {"db_module_id": 1, "domains": [{"key": "c1"}]}

        serializer._fill_apply_domains(attrs, roles=("master",))

        assert attrs["domains"][0]["master"] == "dbmdb.c1.dba.db.example.com"

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.other.com")
        serializer._format_domains(attrs["domains"], {"db_module_id": 1})
        assert attrs["domains"][0]["master"] == "dbmdb.c1.dba.db.example.com"

    def test_ha_apply_persists_slave_domain_on_validate(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        attrs = {"db_module_id": 1, "domains": [{"key": "c1", "master": "dbmdb.c1.dba.db.example.com"}]}

        serializer._fill_apply_domains(attrs, roles=("slave",))

        assert attrs["domains"][0]["slave"] == "dbmdr.c1.dba.db.example.com"

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.other.com")
        serializer._format_domains(attrs["domains"], {"db_module_id": 1})
        assert attrs["domains"][0]["master"] == "dbmdb.c1.dba.db.example.com"
        assert attrs["domains"][0]["slave"] == "dbmdr.c1.dba.db.example.com"

    def test_single_apply_keeps_historical_master_domain(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"

    def test_single_apply_formats_missing_master_domain(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db.example.com"

    def test_ha_apply_keeps_historical_master_slave_domains(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db", "slave": "dbmdr.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"
        assert domains[0]["slave"] == "dbmdr.c1.dba.db"

    def test_ha_apply_formats_missing_slave_domain(self, monkeypatch):
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"
        assert domains[0]["slave"] == "dbmdr.c1.dba.db.example.com"

    def test_single_apply_flow_uses_persisted_domain_after_suffix_change(self, monkeypatch):
        """后缀变更后部署域名沿用建单固化的 master，模板只取一次"""
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        attrs = {"db_module_id": 1, "domains": [{"key": "c1"}, {"key": "c2"}, {"key": "c3"}]}

        with patch.object(
            FunctionController, "is_community_enabled", wraps=FunctionController.is_community_enabled
        ) as mocked:
            serializer._fill_apply_domains(attrs, roles=("master",))
            assert mocked.call_count == 1
        persisted = [domain["master"] for domain in attrs["domains"]]
        assert persisted[0] == "dbmdb.c1.dba.db.example.com"

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.other.com")
        details = {"db_module_id": 1, "bk_biz_id": 2, "domains": attrs["domains"]}
        with patch.object(DBModule.objects, "get", return_value=SimpleNamespace(alias_name="dbm")), patch.object(
            AppCache, "get_app_attr", return_value="dba"
        ), patch.object(
            FunctionController, "is_community_enabled", wraps=FunctionController.is_community_enabled
        ) as mocked:
            clusters = MysqlSingleApplyFlowParamBuilder(SimpleNamespace(details=details)).format_cluster_domains()
            assert mocked.call_count == 1

        assert [cluster["master"] for cluster in clusters] == persisted

    def test_ha_apply_flow_uses_persisted_domains_after_suffix_change(self, monkeypatch):
        """后缀变更后 HA 部署域名沿用建单固化的 master/slave，模板按 role 各取一次"""
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        attrs = {"db_module_id": 1, "domains": [{"key": "c1"}, {"key": "c2"}, {"key": "c3"}]}

        with patch.object(
            FunctionController, "is_community_enabled", wraps=FunctionController.is_community_enabled
        ) as mocked:
            serializer._fill_apply_domains(attrs, roles=("master", "slave"))
            assert mocked.call_count == 2
        persisted = [(domain["master"], domain["slave"]) for domain in attrs["domains"]]
        assert persisted[0] == ("dbmdb.c1.dba.db.example.com", "dbmdr.c1.dba.db.example.com")

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.other.com")
        details = {"db_module_id": 1, "bk_biz_id": 2, "domains": attrs["domains"]}
        with patch.object(DBModule.objects, "get", return_value=SimpleNamespace(alias_name="dbm")), patch.object(
            AppCache, "get_app_attr", return_value="dba"
        ), patch.object(
            FunctionController, "is_community_enabled", wraps=FunctionController.is_community_enabled
        ) as mocked:
            clusters = MysqlHAApplyFlowParamBuilder(SimpleNamespace(details=details)).format_cluster_domains()
            assert mocked.call_count == 2

        assert [(cluster["master"], cluster["slave"]) for cluster in clusters] == persisted

    def test_format_domains_replaces_underscore(self, monkeypatch):
        """历史单据兜底生成域名时同样替换下划线"""
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        ctx = SimpleNamespace(db_module_map={1: "db_m"}, db_module_id__biz_id_map={1: 2}, app_abbr_map={2: "d_ba"})
        domains = [{"key": "c1"}]
        MysqlSingleApplyDetailSerializer(context={"ticket_ctx": ctx})._format_domains(domains, {"db_module_id": 1})
        assert domains[0]["master"] == "db-mdb.c1.d-ba.db.example.com"

    def test_check_domain_repeat_handler_queries_template_once(self, monkeypatch):
        """域名重复校验批量查询时域名模板只取一次"""
        _enable_community(monkeypatch)
        handler = CheckDomainRepeatHandler(ClusterType.TenDBHA.value)
        with patch.object(ClusterType, "get_domain_template_map", wraps=ClusterType.get_domain_template_map) as mocked:
            result = handler.get_has_model_domain(1, ["c1", "c2", "c3"], "dba")
        assert mocked.call_count == 1
        assert len(result) == 3

    def test_get_domain_suffix_validates_configured_suffix(self, monkeypatch):
        """非法后缀在取值处即报错，无需等到下游 DNS/元数据阶段"""
        _enable_community(monkeypatch)
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "bad_suffix")
        with pytest.raises(ValidationError):
            ClusterType.get_domain_suffix(ClusterType.TenDBHA)

    def test_env_does_not_expose_suffix_temporaries(self):
        assert not hasattr(env, "suffix")
        assert not hasattr(env, "cleaned")
