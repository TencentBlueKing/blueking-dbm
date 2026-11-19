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

import pytest
from rest_framework.exceptions import ValidationError

from backend import env
from backend.configuration.models import FunctionController
from backend.db_meta.enums import ClusterType
from backend.ticket.builders.common.base import CommonValidate
from backend.ticket.builders.mysql.mysql_ha_apply import MysqlHAApplyDetailSerializer
from backend.ticket.builders.mysql.mysql_single_apply import MysqlSingleApplyDetailSerializer

pytestmark = pytest.mark.django_db


def _enable_community():
    FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})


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
    def test_is_domain_suffix_valid(self, suffix, expected):
        assert ClusterType.is_domain_suffix_valid(suffix) is expected

    def test_mysql_template_reads_suffix_dynamically(self, monkeypatch):
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")

        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db.example.com"
        assert ClusterType.get_mysql_domain_template("master").endswith(".db.example.com")
        assert ClusterType.get_mysql_domain_template("slave").endswith(".db.example.com")
        assert ClusterType.get_domain_template_map()[ClusterType.TenDBHA].endswith(".db.example.com")

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db")
        assert ClusterType.get_mysql_domain_template("master").endswith(".db")

    def test_domain_suffix_follows_function_controller_not_env(self, monkeypatch):
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", True)
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": False})

        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db"

        _enable_community()
        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", False)
        assert ClusterType.get_domain_suffix(ClusterType.TenDBHA) == "db.example.com"
        assert ClusterType.get_domain_suffix(ClusterType.Es) == "db.example.com"

    def test_validate_generate_domain_rejects_invalid_suffix(self, monkeypatch):
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "bad_suffix")
        with pytest.raises(ValidationError):
            CommonValidate.validate_generate_domain(ClusterType.Es, "es", "cluster", "dba")

    def test_validate_generate_domain_uses_cluster_type_not_prefix(self, monkeypatch):
        _enable_community()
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
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        attrs = {"db_module_id": 1, "domains": [{"key": "c1"}]}

        serializer._fill_apply_domains(attrs, roles=("master",))

        assert attrs["domains"][0]["master"] == "dbmdb.c1.dba.db.example.com"

        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.other.com")
        serializer._format_domains(attrs["domains"], {"db_module_id": 1})
        assert attrs["domains"][0]["master"] == "dbmdb.c1.dba.db.example.com"

    def test_ha_apply_persists_slave_domain_on_validate(self, monkeypatch):
        _enable_community()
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
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"

    def test_single_apply_formats_missing_master_domain(self, monkeypatch):
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlSingleApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db.example.com"

    def test_ha_apply_keeps_historical_master_slave_domains(self, monkeypatch):
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db", "slave": "dbmdr.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"
        assert domains[0]["slave"] == "dbmdr.c1.dba.db"

    def test_ha_apply_formats_missing_slave_domain(self, monkeypatch):
        _enable_community()
        monkeypatch.setattr(env, "CLUSTER_DOMAIN_SUFFIX", "db.example.com")
        serializer = MysqlHAApplyDetailSerializer(context={"ticket_ctx": _ticket_ctx()})
        domains = [{"key": "c1", "master": "dbmdb.c1.dba.db"}]

        serializer._format_domains(domains, {"db_module_id": 1})

        assert domains[0]["master"] == "dbmdb.c1.dba.db"
        assert domains[0]["slave"] == "dbmdr.c1.dba.db.example.com"
