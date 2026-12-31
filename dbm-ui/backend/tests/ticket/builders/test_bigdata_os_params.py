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

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import Package
from backend.db_services.ipchooser.constants import BkOsType
from backend.tests.mock_data import constant
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}

BIGDATA_CASES = [
    (
        DBType.Es.value,
        ClusterType.Es.value,
        "7.10.2",
        TicketType.ES_APPLY,
        TicketType.ES_SCALE_UP,
        TicketType.ES_REPLACE,
        ["master", "hot", "cold"],
    ),
    (
        DBType.Hdfs.value,
        ClusterType.Hdfs.value,
        "2.6.0-cdh5.4.11",
        TicketType.HDFS_APPLY,
        TicketType.HDFS_SCALE_UP,
        TicketType.HDFS_REPLACE,
        ["namenode", "zookeeper", "datanode"],
    ),
    (
        DBType.Kafka.value,
        ClusterType.Kafka.value,
        "2.4.0",
        TicketType.KAFKA_APPLY,
        TicketType.KAFKA_SCALE_UP,
        TicketType.KAFKA_REPLACE,
        ["zookeeper", "broker"],
    ),
    (
        DBType.Pulsar.value,
        ClusterType.Pulsar.value,
        "3.0.1",
        TicketType.PULSAR_APPLY,
        TicketType.PULSAR_SCALE_UP,
        TicketType.PULSAR_REPLACE,
        ["zookeeper", "bookkeeper", "broker"],
    ),
    (
        DBType.Doris.value,
        ClusterType.Doris.value,
        "2.1.6",
        TicketType.DORIS_APPLY,
        TicketType.DORIS_SCALE_UP,
        TicketType.DORIS_REPLACE,
        ["follower", "hot", "warm"],
    ),
]


def _make_bigdata_package(
    db_type: str,
    version: str,
    permit_os: list,
    permit_os_type: str = BkOsType.LINUX.value,
) -> Package:
    return Package.objects.create(
        name=f"{db_type}-{version}.tar.gz",
        version=version,
        pkg_type=db_type,
        db_type=db_type,
        path=f"/pkg/{db_type}-{version}.tar.gz",
        size=1,
        md5="abc",
        enable=True,
        permit_os=permit_os,
        permit_os_type=permit_os_type,
        **_AUDIT,
    )


def _make_cluster(name: str, cluster_type: str, major_version: str) -> Cluster:
    return Cluster.objects.create(
        name=name,
        bk_biz_id=constant.BK_BIZ_ID,
        cluster_type=cluster_type,
        major_version=major_version,
        immute_domain=f"{name}.{cluster_type}.db",
        region="default",
        **_AUDIT,
    )


class TestBigDataTicketResourceOsParams:
    @pytest.mark.parametrize(
        "db_type,cluster_type,version,apply_ticket,scale_ticket,replace_ticket,roles",
        BIGDATA_CASES,
    )
    def test_apply_scale_up_and_replace_os_params(
        self, db_type, cluster_type, version, apply_ticket, scale_ticket, replace_ticket, roles
    ):
        _make_bigdata_package(db_type, version, ["tlinux-3.2", "tlinux-4"])
        cluster = _make_cluster(f"test-{db_type}", cluster_type, version)

        # 1. APPLY：按 db_version 填充所有非手动选机角色
        apply_spec = {role: {"spec_id": idx + 1, "count": 2} for idx, role in enumerate(roles)}
        apply_spec[roles[-1]] = {"hosts": [{"ip": "127.0.0.1"}]}  # 手动选机角色应跳过
        apply_builder_cls = BuilderFactory.registry[apply_ticket].resource_apply_builder
        apply_builder = apply_builder_cls(
            SimpleNamespace(group=db_type, details={"db_version": version, "resource_spec": apply_spec})
        )
        apply_builder.format()

        patched_apply = apply_builder.ticket_data["resource_spec"]
        for role in roles[:-1]:
            assert patched_apply[role]["os_type"] == BkOsType.LINUX.value
            assert patched_apply[role]["os_names"] == ["tlinux-3.2", "tlinux-4"]
        assert "os_type" not in patched_apply[roles[-1]]
        assert "os_names" not in patched_apply[roles[-1]]

        # 2. SCALE_UP / REPLACE：按 cluster.major_version 填充所有待申请角色
        for ticket_type in (scale_ticket, replace_ticket):
            ops_spec = {role: {"spec_id": idx + 1, "count": 1} for idx, role in enumerate(roles[:2])}
            ops_builder_cls = BuilderFactory.registry[ticket_type].resource_apply_builder
            ops_builder = ops_builder_cls(
                SimpleNamespace(group=db_type, details={"cluster_id": cluster.id, "resource_spec": ops_spec})
            )
            ops_builder.format()

            patched_ops = ops_builder.ticket_data["resource_spec"]
            for role in roles[:2]:
                assert patched_ops[role]["os_type"] == BkOsType.LINUX.value
                assert patched_ops[role]["os_names"] == ["tlinux-3.2", "tlinux-4"]

    def test_unrestricted_os_only_sets_os_type(self):
        _make_bigdata_package(DBType.Es.value, "7.10.2", [])
        builder_cls = BuilderFactory.registry[TicketType.ES_APPLY].resource_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Es.value,
                details={"db_version": "7.10.2", "resource_spec": {"hot": {"spec_id": 1, "count": 2}}},
            )
        )
        builder.format()

        assert builder.ticket_data["resource_spec"]["hot"]["os_type"] == BkOsType.LINUX.value
        assert "os_names" not in builder.ticket_data["resource_spec"]["hot"]

    def test_raises_when_package_missing(self):
        builder_cls = BuilderFactory.registry[TicketType.KAFKA_APPLY].resource_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Kafka.value,
                details={"db_version": "9.9.9", "resource_spec": {"broker": {"spec_id": 1, "count": 2}}},
            )
        )
        with pytest.raises(PackageNotExistException):
            builder.format()

    def test_all_core_bigdata_apply_tickets_accounted_for(self):
        """确保 ES/HDFS/Kafka/Pulsar/Doris 所有已注册的资源申请单据均已纳入覆盖列表。"""
        core_groups = {
            DBType.Es.value,
            DBType.Hdfs.value,
            DBType.Kafka.value,
            DBType.Pulsar.value,
            DBType.Doris.value,
        }
        covered = {
            ticket_type
            for _, _, _, apply_t, scale_t, replace_t, _ in BIGDATA_CASES
            for ticket_type in (apply_t, scale_t, replace_t)
        }
        registered = {
            ticket_type
            for ticket_type, builder_cls in BuilderFactory.registry.items()
            if getattr(builder_cls, "group", None) in core_groups
            and (builder_cls.resource_apply_builder or builder_cls.resource_batch_apply_builder)
        }
        assert registered == covered
