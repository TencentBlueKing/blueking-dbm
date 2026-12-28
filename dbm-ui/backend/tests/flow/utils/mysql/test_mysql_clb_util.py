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
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from rest_framework import serializers

from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType, ClusterType, TenDBClusterSpiderRole
from backend.db_services.plugin.nameservice import mysql_clb
from backend.flow.plugins.components.collections.name_service.mysql_clb_comp import (
    ClbOperationType,
    MySQLClbServiceOperation,
)
from backend.flow.utils.mysql.mysql_clb_util import build_mysql_clb_apply_subs
from backend.ticket.builders.tendbcluster.tendb_add_clb import TendbAddCLBDetailSerializer


class TestBuildMysqlClbApplySubs(SimpleTestCase):
    def test_apply_clb_false_returns_empty(self):
        subs = build_mysql_clb_apply_subs(
            root_id="root",
            data={"bk_biz_id": 1},
            bk_biz_id=1,
            domain_name="gamedb.test.db",
            creator="admin",
            apply_clb=False,
        )
        self.assertEqual(subs, [])

    def test_apply_clb_true_builds_three_acts(self):
        domain = "gamedb.test.db"
        captured = []

        with patch("backend.flow.utils.mysql.mysql_clb_util.SubBuilder") as mock_sub_builder_cls:
            mock_sub = MagicMock()
            mock_sub_builder_cls.return_value = mock_sub
            mock_sub.build_sub_process.return_value = MagicMock(name="clb_sub")
            mock_sub.add_act.side_effect = lambda **kw: captured.append(kw["kwargs"])

            subs = build_mysql_clb_apply_subs(
                root_id="root",
                data={"bk_biz_id": 1, "uid": "1"},
                bk_biz_id=1,
                domain_name=domain,
                creator="admin",
                apply_clb=True,
                spider_role=TenDBClusterSpiderRole.SPIDER_MASTER.value,
            )

        self.assertEqual(len(subs), 1)
        self.assertEqual(len(captured), 3)
        for kwargs in captured:
            self.assertEqual(kwargs["bk_biz_id"], 1)
            self.assertEqual(kwargs["domain_name"], domain)
            self.assertEqual(kwargs["creator"], "admin")
            self.assertEqual(kwargs["role"], TenDBClusterSpiderRole.SPIDER_MASTER.value)
            self.assertIsNone(kwargs["cluster_id"])
        op_types = [kwargs["name_service_operation_type"] for kwargs in captured]
        self.assertEqual(
            op_types,
            [
                ClbOperationType.CREATE_CLB.value,
                ClbOperationType.ADD_CLB_INFO_TO_META.value,
                ClbOperationType.ADD_CLB_DOMAIN_TO_DNS.value,
            ],
        )


class TestMysqlClbServiceDomainResolve(SimpleTestCase):
    @patch(
        "backend.flow.plugins.components.collections.name_service.mysql_clb_comp.mysql_clb.create_lb_and_register_target"
    )
    @patch("backend.flow.plugins.components.collections.name_service.mysql_clb_comp.Cluster")
    def test_resolve_cluster_id_from_domain(self, mock_cluster_model, mock_create_clb):
        mock_cluster_model.objects.filter.return_value.first.return_value = MagicMock(id=98)
        mock_create_clb.return_value = {"code": 0, "message": "ok", "data": {}}

        data = MagicMock()
        data.get_one_of_inputs.side_effect = lambda key: {
            "kwargs": {
                "name_service_operation_type": ClbOperationType.CREATE_CLB.value,
                "creator": "admin",
                "role": None,
                "cluster_id": None,
                "bk_biz_id": 20,
                "domain_name": "gamedb.test.db",
                "set_trans_data_dataclass": "TransDataKwargs",
            },
            "trans_data": "${trans_data}",
        }[key]
        data.outputs = {}

        service = MySQLClbServiceOperation()
        self.assertTrue(service._execute(data))
        mock_cluster_model.objects.filter.assert_called_once_with(bk_biz_id=20, immute_domain="gamedb.test.db")
        mock_create_clb.assert_called_once_with(cluster_id=98, role=None)


class TestMysqlClbSpiderSlaveValidation(SimpleTestCase):
    """覆盖 spider_slave CLB 缺失实例或从库 DNS 入口时的校验与防呆行为"""

    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    def test_get_slave_dns_entry_returns_none_when_missing(self, mock_entry_model):
        mock_entry_model.objects.filter.return_value.first.return_value = None
        self.assertIsNone(mysql_clb.get_slave_dns_entry(cluster_id=1))

    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    def test_get_slave_dns_entry_returns_entry_when_exists(self, mock_entry_model):
        mock_entry_model.objects.filter.return_value.first.return_value = MagicMock(entry="slave.gamedb.test.db")
        self.assertEqual(mysql_clb.get_slave_dns_entry(cluster_id=1), "slave.gamedb.test.db")

    @patch("backend.db_services.plugin.nameservice.mysql_clb.NameServiceApi")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_create_lb_returns_fail_without_slave_dns(self, mock_cluster_model, mock_entry_model, mock_ns_api):
        mock_cluster_model.objects.get.return_value = MagicMock(
            immute_domain="gamedb.test.db", bk_biz_id=20, region="ap-guangzhou"
        )
        mock_entry_model.objects.filter.return_value.first.return_value = None

        res = mysql_clb.create_lb_and_register_target(cluster_id=1, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value)
        self.assertEqual(res["code"], 3)
        mock_ns_api.clb_create_lb_and_register_target.assert_not_called()

    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_add_clb_domain_returns_fail_without_slave_dns(self, mock_cluster_model, mock_entry_model):
        mock_cluster_model.objects.get.return_value = MagicMock(immute_domain="gamedb.test.db")
        mock_entry_model.objects.filter.return_value.first.return_value = None

        res = mysql_clb.add_clb_domain_to_dns(
            cluster_id=1, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value, creator="admin"
        )
        self.assertEqual(res["code"], 3)

    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.ClusterEntry")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.Cluster")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.TendbSingleOpsBaseDetailSerializer.validate")
    def test_serializer_rejects_missing_spider_slave_instance(
        self, mock_super_validate, mock_cluster_model, mock_entry_model
    ):
        attrs = {
            "cluster_id": 1,
            "bk_cloud_id": 0,
            "spider_role": TenDBClusterSpiderRole.SPIDER_SLAVE.value,
        }
        mock_super_validate.return_value = attrs
        mock_cluster = MagicMock(immute_domain="gamedb.test.db")
        mock_cluster.proxyinstance_set.filter.return_value.exists.return_value = False
        mock_cluster_model.objects.get.return_value = mock_cluster

        serializer = TendbAddCLBDetailSerializer()
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)
        mock_entry_model.objects.filter.assert_not_called()

    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.ClusterEntry")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.Cluster")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.TendbSingleOpsBaseDetailSerializer.validate")
    def test_serializer_rejects_missing_slave_dns_entry(
        self, mock_super_validate, mock_cluster_model, mock_entry_model
    ):
        attrs = {
            "cluster_id": 1,
            "bk_cloud_id": 0,
            "spider_role": TenDBClusterSpiderRole.SPIDER_SLAVE.value,
        }
        mock_super_validate.return_value = attrs
        mock_cluster = MagicMock(immute_domain="gamedb.test.db")
        mock_cluster.proxyinstance_set.filter.return_value.exists.return_value = True
        mock_cluster_model.objects.get.return_value = mock_cluster
        mock_entry_model.objects.filter.return_value.exists.return_value = False

        serializer = TendbAddCLBDetailSerializer()
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.ClusterEntry")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.Cluster")
    @patch("backend.ticket.builders.tendbcluster.tendb_add_clb.TendbSingleOpsBaseDetailSerializer.validate")
    def test_serializer_allows_valid_spider_slave_clb(self, mock_super_validate, mock_cluster_model, mock_entry_model):
        attrs = {
            "cluster_id": 1,
            "bk_cloud_id": 0,
            "spider_role": TenDBClusterSpiderRole.SPIDER_SLAVE.value,
        }
        mock_super_validate.return_value = attrs
        mock_cluster = MagicMock(immute_domain="gamedb.test.db")
        mock_cluster.proxyinstance_set.filter.return_value.exists.return_value = True
        mock_cluster_model.objects.get.return_value = mock_cluster
        mock_entry_model.objects.filter.return_value.exists.return_value = True

        serializer = TendbAddCLBDetailSerializer()
        self.assertEqual(serializer.validate(attrs), attrs)


class TestMysqlClbSpiderSlaveOperations(SimpleTestCase):
    """覆盖 spider_slave CLB 域名绑定/解绑、CLB 域名删除与元数据错误透传"""

    @patch("backend.db_services.plugin.nameservice.mysql_clb.api.entry.clb.create_by_role")
    def test_add_clb_info_to_meta_returns_fail_when_upstream_failed(self, mock_create_by_role):
        res = mysql_clb.add_clb_info_to_meta(
            output={"code": 500, "message": "clb api error"},
            cluster_id=1,
            role=TenDBClusterSpiderRole.SPIDER_SLAVE.value,
            creator="admin",
        )
        self.assertEqual(res["code"], 500)
        self.assertEqual(res["message"], "clb api error")
        mock_create_by_role.assert_not_called()

    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_delete_clb_info_from_meta_returns_fail_when_upstream_failed(self, mock_cluster_model):
        res = mysql_clb.delete_clb_info_from_meta(
            output={"code": 500, "message": "delete lb failed"},
            cluster_id=1,
            role=TenDBClusterSpiderRole.SPIDER_SLAVE.value,
        )
        self.assertEqual(res["code"], 500)
        self.assertEqual(res["message"], "delete lb failed")
        mock_cluster_model.objects.get.assert_not_called()

    @patch("backend.db_services.plugin.nameservice.mysql_clb.dns_manage.DnsManage")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.CLBEntryDetail")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_delete_clb_domain_from_dns_removes_single_slave_clb_record(
        self, mock_cluster_model, mock_entry_model, mock_clb_detail_model, mock_dns_manage_cls
    ):
        mock_cluster = MagicMock(immute_domain="master.gamedb.test.db", bk_biz_id=20, bk_cloud_id=0)
        mock_cluster_model.objects.get.return_value = mock_cluster
        mock_entry_model.objects.filter.return_value.first.return_value = MagicMock(
            entry="clb.slave.gamedb.test.db", forward_to=MagicMock()
        )
        mock_clb_detail_model.objects.get.return_value = MagicMock(clb_ip="1.1.1.1", clb_port=25000)

        mock_dns = MagicMock()
        mock_dns.get_domain.return_value = [{"ip": "1.1.1.1", "port": 25000}]
        mock_dns.remove_domain_ip.return_value = True
        mock_dns_manage_cls.return_value = mock_dns

        res = mysql_clb.delete_clb_domain_from_dns(cluster_id=1, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value)
        self.assertEqual(res["code"], 0)
        mock_dns.get_domain.assert_called_once_with(domain_name="clb.slave.gamedb.test.db")
        mock_dns.remove_domain_ip.assert_called_once_with(
            domain="clb.slave.gamedb.test.db", del_instance_list=["1.1.1.1#25000"]
        )
        mock_cluster.clusterentry_set.filter.assert_called_once_with(
            cluster_entry_type=ClusterEntryType.CLBDNS, role=ClusterEntryRole.SLAVE_ENTRY
        )

    @patch("django.db.transaction.Atomic.__exit__", return_value=None)
    @patch("django.db.transaction.Atomic.__enter__", return_value=None)
    @patch("backend.db_services.plugin.nameservice.mysql_clb.dns_manage.DnsManage")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_dns_status_by_ip")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_clb_detail_by_cluster")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_slave_dns_entry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_immute_domain_bind_clb_ip_uses_slave_domain_and_slave_proxies(
        self,
        mock_cluster_model,
        mock_entry_model,
        mock_get_slave_dns,
        mock_get_clb_detail,
        mock_get_dns_status,
        mock_dns_manage_cls,
        _mock_atomic_enter,
        _mock_atomic_exit,
    ):
        mock_slave_proxy = MagicMock()
        mock_slave_proxy.machine.ip = "2.2.2.2"
        mock_dns_entry = MagicMock(forward_to_id=None)
        mock_clb_entry = MagicMock(id=99)

        mock_cluster = MagicMock(
            immute_domain="master.gamedb.test.db",
            bk_biz_id=20,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBCluster,
        )
        mock_cluster.proxyinstance_set.filter.return_value = [mock_slave_proxy]
        mock_cluster.clusterentry_set.filter.return_value.first.return_value = mock_dns_entry
        mock_cluster.clusterentry_set.get.side_effect = [mock_dns_entry, mock_clb_entry]
        mock_cluster_model.objects.get.return_value = mock_cluster

        mock_get_slave_dns.return_value = "slave.gamedb.test.db"
        mock_entry_model.objects.filter.return_value.exists.return_value = True
        mock_get_clb_detail.return_value = MagicMock(clb_ip="1.1.1.1", clb_port=25000)
        # 第一次查 CLB IP 不在 DNS（False），第二次查 slave proxy IP 在 DNS（True）
        mock_get_dns_status.side_effect = [False, True]

        mock_dns = MagicMock()
        mock_dns.create_domain.return_value = True
        mock_dns.remove_domain_ip.return_value = True
        mock_dns_manage_cls.return_value = mock_dns

        res = mysql_clb.immute_domain_clb_ip(
            cluster_id=1, creator="admin", bind=True, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value
        )
        self.assertEqual(res["code"], 0)
        mock_cluster.proxyinstance_set.filter.assert_called_once_with(
            tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE.value
        )
        mock_dns.create_domain.assert_called_once_with(
            instance_list=["1.1.1.1#25000"], add_domain_name="slave.gamedb.test.db"
        )
        mock_dns.remove_domain_ip.assert_called_once_with(
            domain="slave.gamedb.test.db", del_instance_list=["2.2.2.2#25000"]
        )
        self.assertEqual(mock_dns_entry.forward_to_id, 99)
        mock_dns_entry.save.assert_called_once_with(update_fields=["forward_to_id", "creator"])

    @patch("django.db.transaction.Atomic.__exit__", return_value=None)
    @patch("django.db.transaction.Atomic.__enter__", return_value=None)
    @patch("backend.db_services.plugin.nameservice.mysql_clb.dns_manage.DnsManage")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_dns_status_by_ip")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_clb_detail_by_cluster")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_slave_dns_entry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.ClusterEntry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_immute_domain_unbind_clb_ip_uses_slave_domain_and_slave_proxies(
        self,
        mock_cluster_model,
        mock_entry_model,
        mock_get_slave_dns,
        mock_get_clb_detail,
        mock_get_dns_status,
        mock_dns_manage_cls,
        _mock_atomic_enter,
        _mock_atomic_exit,
    ):
        mock_slave_proxy = MagicMock()
        mock_slave_proxy.machine.ip = "2.2.2.2"
        mock_dns_entry = MagicMock(forward_to_id=99)

        mock_cluster = MagicMock(
            immute_domain="master.gamedb.test.db",
            bk_biz_id=20,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBCluster,
        )
        mock_cluster.proxyinstance_set.filter.return_value = [mock_slave_proxy]
        mock_cluster.clusterentry_set.filter.return_value.first.return_value = mock_dns_entry
        mock_cluster.clusterentry_set.get.return_value = mock_dns_entry
        mock_cluster_model.objects.get.return_value = mock_cluster

        mock_get_slave_dns.return_value = "slave.gamedb.test.db"
        mock_entry_model.objects.filter.return_value.exists.return_value = True
        mock_get_clb_detail.return_value = MagicMock(clb_ip="1.1.1.1", clb_port=25000)
        # 第一次查 slave proxy IP 不在 DNS（False），第二次查 CLB IP 在 DNS（True）
        mock_get_dns_status.side_effect = [False, True]

        mock_dns = MagicMock()
        mock_dns.create_domain.return_value = True
        mock_dns.remove_domain_ip.return_value = True
        mock_dns_manage_cls.return_value = mock_dns

        res = mysql_clb.immute_domain_clb_ip(
            cluster_id=1, creator="admin", bind=False, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value
        )
        self.assertEqual(res["code"], 0)
        mock_cluster.proxyinstance_set.filter.assert_called_once_with(
            tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE.value
        )
        mock_dns.create_domain.assert_called_once_with(
            instance_list=["2.2.2.2#25000"], add_domain_name="slave.gamedb.test.db"
        )
        mock_dns.remove_domain_ip.assert_called_once_with("slave.gamedb.test.db", ["1.1.1.1#25000"])
        self.assertIsNone(mock_dns_entry.forward_to_id)
        mock_dns_entry.save.assert_called_once_with(update_fields=["forward_to_id", "creator"])

    @patch("backend.db_services.plugin.nameservice.mysql_clb.get_slave_dns_entry")
    @patch("backend.db_services.plugin.nameservice.mysql_clb.Cluster")
    def test_immute_domain_clb_ip_returns_fail_when_slave_dns_missing(self, mock_cluster_model, mock_get_slave_dns):
        mock_cluster_model.objects.get.return_value = MagicMock(immute_domain="master.gamedb.test.db")
        mock_get_slave_dns.return_value = None

        res = mysql_clb.immute_domain_clb_ip(
            cluster_id=1, creator="admin", bind=True, role=TenDBClusterSpiderRole.SPIDER_SLAVE.value
        )
        self.assertEqual(res["code"], 3)
