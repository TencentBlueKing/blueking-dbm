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
import ipaddress
import random
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import get_random_string
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import city_map
from backend.db_meta.models.cluster import Cluster
from backend.db_meta.models.instance import StorageInstance
from backend.db_meta.models.machine import Machine
from backend.db_services.mysql.permission.exceptions import CloneDataHasExpiredException, DBPermissionBaseException
from backend.iam_app.handlers.drf_perm.ticket import CreateTicketOneResourcePermission
from backend.ticket.builders.mysql.mysql_clone_rules import (
    MySQLCloneRulesSerializer,
    MySQLInstanceCloneRulesFlowBuilder,
)
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket
from backend.ticket.views import TicketViewSet

pytestmark = pytest.mark.django_db
client = APIClient()


def create_instance(bk_biz_id: int, ip: str, port: int = 3306):
    """创建「集群 + 机器 + 存储实例」，返回 ip:port"""
    logic_city = city_map.LogicalCity.objects.create(name=get_random_string(6))
    bk_city = city_map.BKCity.objects.create(
        bk_idc_city_id=random.randint(1, 1000000),
        bk_idc_city_name=get_random_string(6),
        logical_city=logic_city,
    )
    cluster = Cluster.objects.create(
        name=get_random_string(6),
        cluster_type=ClusterType.TenDBHA,
        immute_domain=f"{get_random_string(6)}.db",
        bk_biz_id=bk_biz_id,
        db_module_id=0,
    )
    machine = Machine.objects.create(
        ip=ip,
        bk_biz_id=bk_biz_id,
        bk_city=bk_city,
        bk_host_id=int(ipaddress.IPv4Address(ip)),
        db_module_id=0,
    )
    instance = StorageInstance.objects.create(
        machine=machine, port=port, cluster_type=ClusterType.TenDBHA, bk_biz_id=bk_biz_id, db_module_id=0
    )
    instance.cluster.add(cluster)
    return f"{ip}:{port}"


@pytest.fixture
def clone_addresses(db):
    """业务1(自己的) 与 业务2(他人的) 各一个实例"""
    return {
        "own": create_instance(1, "127.0.0.1"),
        "victim": create_instance(2, "127.0.0.2"),
    }


def make_request(data, batch=False):
    return SimpleNamespace(data=data)


def make_permission():
    return CreateTicketOneResourcePermission(ticket_type=TicketType.MYSQL_INSTANCE_CLONE_RULES)


class TestCloneRulesCreatePermission:
    """复核 H-02 扩展: 鉴权必须基于实际执行的数据, 不能读请求里的 clone_data_list"""

    def test_reject_without_clone_data(self, clone_addresses):
        """POC 场景: 只传伪造的 clone_data_list, 不传 clone_uid/clone_plugin_infos"""
        permission = make_permission()
        request = make_request(
            {
                "bk_biz_id": 2,
                "details": {
                    "clone_type": "instance",
                    "clone_data_list": [{"source": clone_addresses["victim"], "target": clone_addresses["victim"]}],
                },
            }
        )

        with pytest.raises(PermissionDenied):
            permission.has_permission(request, Mock())

    def test_auth_uses_plugin_infos_as_clone_data(self, clone_addresses):
        """clone_plugin_infos 与 patch_ticket_detail 的执行数据一致, 鉴权同样以它为准"""
        permission = make_permission()
        request = make_request(
            {
                "bk_biz_id": 2,
                "details": {
                    "clone_type": "instance",
                    "clone_plugin_infos": [
                        {"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}
                    ],
                },
            }
        )

        cluster_ids = permission.clonepriv_instance_cluster_ids_getter(request, Mock())

        target_cluster_id = StorageInstance.objects.get(bk_biz_id=2).cluster.first().id
        assert cluster_ids == [target_cluster_id]

    def test_auth_uses_cached_clone_data(self, clone_addresses):
        """clone_data_list 填自己的实例, clone_uid 缓存指向他人实例时, 鉴权以缓存数据为准"""
        cache.set("clone-uid-mismatch", [{"source": clone_addresses["victim"], "target": clone_addresses["victim"]}])
        permission = make_permission()
        request = make_request(
            {
                "bk_biz_id": 2,
                "details": {
                    "clone_type": "instance",
                    "clone_uid": "clone-uid-mismatch",
                    "clone_data_list": [{"source": clone_addresses["own"], "target": clone_addresses["own"]}],
                },
            }
        )

        cluster_ids = permission.clonepriv_instance_cluster_ids_getter(request, Mock())

        target_cluster_id = StorageInstance.objects.get(bk_biz_id=2).cluster.first().id
        assert cluster_ids == [target_cluster_id]
        cache.delete("clone-uid-mismatch")


class TestCloneRulesSerializer:
    """提单项校验: 实际执行的数据必须存在且属于单据业务"""

    def make_serializer(self, details, bk_biz_id=2):
        return MySQLCloneRulesSerializer(
            data=details,
            context={
                "bk_biz_id": bk_biz_id,
                "ticket_type": TicketType.MYSQL_INSTANCE_CLONE_RULES,
                "request": make_request({}),
            },
        )

    def test_reject_without_clone_data(self):
        serializer = self.make_serializer({"clone_type": "instance"})

        assert not serializer.is_valid()
        assert "权限克隆数据不存在或已过期" in str(serializer.errors)

    def test_reject_instance_not_in_ticket_business(self, clone_addresses):
        cache.set("clone-uid-cross-biz", [{"source": clone_addresses["own"], "target": clone_addresses["own"]}])
        serializer = self.make_serializer({"clone_type": "instance", "clone_uid": "clone-uid-cross-biz"}, bk_biz_id=2)

        assert not serializer.is_valid()
        assert "不属于单据所属业务" in str(serializer.errors)
        cache.delete("clone-uid-cross-biz")

    def test_allow_instance_in_ticket_business(self, clone_addresses):
        cache.set("clone-uid-own-biz", [{"source": clone_addresses["victim"], "target": clone_addresses["victim"]}])
        serializer = self.make_serializer({"clone_type": "instance", "clone_uid": "clone-uid-own-biz"}, bk_biz_id=2)

        assert serializer.is_valid(), serializer.errors
        cache.delete("clone-uid-own-biz")

    def test_reject_plugin_infos_cross_biz(self, clone_addresses):
        serializer = self.make_serializer(
            {
                "clone_type": "instance",
                "clone_plugin_infos": [
                    {"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}
                ],
            },
            bk_biz_id=1,
        )

        assert not serializer.is_valid()
        assert "不属于单据所属业务" in str(serializer.errors)

    def test_allow_plugin_infos_in_ticket_business(self, clone_addresses):
        serializer = self.make_serializer(
            {
                "clone_type": "instance",
                "clone_plugin_infos": [
                    {"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}
                ],
            }
        )

        assert serializer.is_valid(), serializer.errors

    def test_client_clone_skips_instance_ownership(self):
        """客户端克隆的 source/target 是客户端IP, 不是实例, 不做归属校验"""
        cache.set("clone-uid-client", [{"source": "127.0.0.1", "target": ["127.0.0.2"], "bk_cloud_id": 0}])
        serializer = self.make_serializer({"clone_type": "client", "clone_uid": "clone-uid-client"}, bk_biz_id=2)

        assert serializer.is_valid(), serializer.errors
        cache.delete("clone-uid-client")


class TestCloneRulesPatchTicketDetail:
    """执行前回填: patch_ticket_detail 与鉴权/校验同源(get_clone_data_list)"""

    def make_builder(self, details):
        ticket = Ticket.objects.create(
            bk_biz_id=2,
            ticket_type=TicketType.MYSQL_INSTANCE_CLONE_RULES,
            creator="admin",
            remark="test",
            details=details,
        )
        return MySQLInstanceCloneRulesFlowBuilder(ticket)

    def test_use_cached_clone_data(self, clone_addresses):
        """有 clone_uid 时以缓存数据为准, 忽略请求里的 clone_data_list"""
        clone_data = [{"source": clone_addresses["victim"], "target": [clone_addresses["victim"]]}]
        cache.set("clone-uid-patch", clone_data)
        builder = self.make_builder(
            {
                "clone_type": "instance",
                "clone_uid": "clone-uid-patch",
                "clone_data_list": [{"source": clone_addresses["own"], "target": clone_addresses["own"]}],
            }
        )

        try:
            builder.patch_ticket_detail()
        finally:
            cache.delete("clone-uid-patch")

        assert Ticket.objects.get(id=builder.ticket.id).details["clone_data"] == clone_data

    def test_use_plugin_infos_and_drop_it(self, clone_addresses):
        """插件传入的 clone_plugin_infos 落到 clone_data, 原始入参不再保留"""
        plugin_infos = [{"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}]
        builder = self.make_builder({"clone_type": "instance", "clone_plugin_infos": plugin_infos})

        builder.patch_ticket_detail()

        details = Ticket.objects.get(id=builder.ticket.id).details
        assert details["clone_data"] == plugin_infos
        assert "clone_plugin_infos" not in details

    def test_expired_clone_uid_rejected(self):
        builder = self.make_builder({"clone_type": "instance", "clone_uid": "clone-uid-not-exist"})

        with pytest.raises(CloneDataHasExpiredException):
            builder.patch_ticket_detail()

    def test_missing_clone_data_rejected(self):
        builder = self.make_builder({"clone_type": "instance"})

        with pytest.raises(DBPermissionBaseException):
            builder.patch_ticket_detail()


class TestCloneRulesTicketCreate:
    """POC 复现: 伪造业务ID + clone_plugin_infos / 不传克隆数据, 提单时就要被拒绝"""

    @patch.object(settings, "MIDDLEWARE", [])
    @patch.object(TicketViewSet, "permission_classes")
    @patch.object(TicketViewSet, "get_permissions", lambda x: [])
    def test_create_with_cross_biz_plugin_infos_rejected(self, mocked_permission_classes, clone_addresses):
        """clone_plugin_infos 指向其他业务的实例, 提单时即被拒绝"""
        mocked_permission_classes.return_value = [AllowAny]
        client.login(username="admin")

        response = client.post(
            "/apis/tickets/",
            data={
                "bk_biz_id": 1,
                "ticket_type": TicketType.MYSQL_INSTANCE_CLONE_RULES,
                "details": {
                    "clone_type": "instance",
                    "clone_plugin_infos": [
                        {"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}
                    ],
                },
            },
            format="json",
        )

        assert response.json()["result"] is False
        assert "不属于单据所属业务" in response.json()["message"]
        assert Ticket.objects.count() == 0

    @patch.object(settings, "MIDDLEWARE", [])
    @patch.object(TicketViewSet, "permission_classes")
    @patch.object(TicketViewSet, "get_permissions", lambda x: [])
    def test_create_with_own_biz_plugin_infos_allowed(self, mocked_permission_classes, clone_addresses):
        mocked_permission_classes.return_value = [AllowAny]
        client.login(username="admin")

        response = client.post(
            "/apis/tickets/",
            data={
                "bk_biz_id": 2,
                "ticket_type": TicketType.MYSQL_INSTANCE_CLONE_RULES,
                "details": {
                    "clone_type": "instance",
                    "clone_plugin_infos": [
                        {"source": clone_addresses["victim"], "target": [clone_addresses["victim"]], "bk_cloud_id": 0}
                    ],
                },
            },
            format="json",
        )

        assert response.json()["result"] is True, response.json()
        assert Ticket.objects.count() == 1

    @patch.object(settings, "MIDDLEWARE", [])
    @patch.object(TicketViewSet, "permission_classes")
    @patch.object(TicketViewSet, "get_permissions", lambda x: [])
    def test_create_without_clone_data_rejected(self, mocked_permission_classes, clone_addresses):
        mocked_permission_classes.return_value = [AllowAny]
        client.login(username="admin")

        response = client.post(
            "/apis/tickets/",
            data={
                "bk_biz_id": 2,
                "ticket_type": TicketType.MYSQL_INSTANCE_CLONE_RULES,
                "details": {
                    "clone_type": "instance",
                    "clone_data_list": [{"source": clone_addresses["victim"], "target": clone_addresses["victim"]}],
                },
            },
            format="json",
        )

        assert response.json()["result"] is False
        assert "权限克隆数据不存在或已过期" in response.json()["message"]
        assert Ticket.objects.count() == 0
