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
import threading
from unittest import skipUnless
from unittest.mock import ANY, MagicMock, call, patch

import pytest
from django.core.cache import cache
from django.db import OperationalError, close_old_connections, connection
from django.test import TransactionTestCase, override_settings

from backend.db_meta.api.cluster.tendbsingle.decommission import (
    _decommission_meta_in_tx,
    _recycled_host_properties,
    _save_pending_cc_cleanup,
    compensate_pending_cc_cleanup,
    decommission,
)
from backend.db_meta.api.cluster.tendbsingle.handler import TenDBSingleClusterHandler
from backend.db_meta.enums import (
    AccessLayer,
    ClusterEntryType,
    ClusterPhase,
    ClusterStatus,
    ClusterType,
    InstanceInnerRole,
    InstanceRole,
    InstanceStatus,
    MachineType,
)
from backend.db_meta.exceptions import ClusterNotExistException
from backend.db_meta.models import BKCity, Cluster, ClusterEntry, LogicalCity, Machine, StorageInstance
from backend.exceptions import ApiError
from backend.flow.utils.mysql.mysql_db_meta import MySQLDBMeta
from backend.tests.mock_data import constant
from backend.tests.mock_data.components import cc


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "tendbsingle-decommission-test",
        }
    }
)
class TenDBSingleDecommissionTest(TransactionTestCase):
    def setUp(self):
        cache.clear()
        logical, _ = LogicalCity.objects.get_or_create(id=1, defaults={"name": "南京"})
        self.bk_city, _ = BKCity.objects.get_or_create(
            bk_idc_city_id=1,
            defaults={"logical_city": logical, "bk_idc_city_name": "南京"},
        )

    def tearDown(self):
        cache.clear()

    @patch(
        "backend.db_meta.api.cluster.tendbsingle.decommission.DBAdministrator.get_biz_db_type_admins",
        return_value=["dba1", "dba2"],
    )
    def test_recycled_host_properties(self, mock_admins):
        self.assertEqual(_recycled_host_properties(constant.BK_BIZ_ID, ""), {"dbm_meta": []})
        mock_admins.assert_not_called()

        self.assertEqual(
            _recycled_host_properties(constant.BK_BIZ_ID, ClusterType.TenDBSingle.value),
            {"dbm_meta": [], "operator": "dba1", "bk_bak_operator": "dba2"},
        )
        mock_admins.assert_called_once_with(bk_biz_id=constant.BK_BIZ_ID, db_type="mysql")

        mock_admins.return_value = []
        self.assertEqual(
            _recycled_host_properties(constant.BK_BIZ_ID, ClusterType.TenDBSingle.value),
            {"dbm_meta": []},
        )

    def _create_machine(self, bk_host_id=200001, ip=cc.NORMAL_IP):
        return Machine.objects.create(
            ip=ip,
            bk_biz_id=constant.BK_BIZ_ID,
            machine_type=MachineType.SINGLE.value,
            bk_city=self.bk_city,
            access_layer=AccessLayer.STORAGE.value,
            bk_host_id=bk_host_id,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBSingle.value,
        )

    def _create_storage(self, machine, port, bk_instance_id):
        return StorageInstance.objects.create(
            machine=machine,
            port=port,
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_id=1,
            access_layer=AccessLayer.STORAGE.value,
            machine_type=MachineType.SINGLE.value,
            instance_role=InstanceRole.ORPHAN.value,
            instance_inner_role=InstanceInnerRole.ORPHAN.value,
            cluster_type=ClusterType.TenDBSingle.value,
            status=InstanceStatus.RUNNING.value,
            bk_instance_id=bk_instance_id,
        )

    def _create_single_cluster(self, machine, name, domain, port, bk_instance_id):
        cluster = Cluster.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name=name,
            cluster_type=ClusterType.TenDBSingle.value,
            db_module_id=1,
            immute_domain=domain,
            phase=ClusterPhase.ONLINE.value,
            status=ClusterStatus.NORMAL.value,
            bk_cloud_id=0,
        )
        storage = self._create_storage(machine=machine, port=port, bk_instance_id=bk_instance_id)
        cluster.storageinstance_set.add(storage)
        ce = ClusterEntry.objects.create(
            cluster=cluster,
            cluster_entry_type=ClusterEntryType.DNS.value,
            entry=domain,
        )
        ce.storageinstance_set.add(storage)
        return cluster, storage

    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_single_cluster_runs_external_calls_outside_tx(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector
    ):
        tx_states = {}

        def _check_delete_password(*args, **kwargs):
            tx_states["delete_password_in_atomic"] = connection.in_atomic_block

        def _check_recycle_host(bk_host_ids, properties=None):
            tx_states["recycle_host_in_atomic"] = connection.in_atomic_block
            tx_states["machine_exists_when_recycle"] = Machine.objects.filter(bk_host_id__in=bk_host_ids).exists()
            tx_states["recycle_properties"] = properties

        mock_delete_password.side_effect = _check_delete_password
        cc_inst = MagicMock()
        cc_inst.recycle_host.side_effect = _check_recycle_host
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200001)
        cluster, storage = self._create_single_cluster(
            machine=machine,
            name="single-c1",
            domain="single-c1.db",
            port=20000,
            bk_instance_id=1001,
        )

        TenDBSingleClusterHandler(bk_biz_id=constant.BK_BIZ_ID, cluster_id=cluster.id).decommission()

        self.assertFalse(tx_states["delete_password_in_atomic"])
        self.assertFalse(tx_states["recycle_host_in_atomic"])
        self.assertFalse(tx_states["machine_exists_when_recycle"])
        mock_delete_password.assert_called_once()
        cc_inst.recycle_host.assert_called_once_with([200001], properties=ANY)
        self.assertEqual(tx_states["recycle_properties"]["dbm_meta"], [])
        self.assertIn("operator", tx_states["recycle_properties"])
        cc_inst.delete_service_instance.assert_not_called()
        self.assertFalse(Cluster.objects.filter(id=cluster.id).exists())
        self.assertFalse(StorageInstance.objects.filter(id=storage.id).exists())
        self.assertFalse(Machine.objects.filter(bk_host_id=200001).exists())

    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_multi_cluster_same_machine(self, mock_cc_manage_cls, mock_delete_password, _mock_collector):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200002)
        c1, s1 = self._create_single_cluster(
            machine=machine, name="multi-c1", domain="multi-c1.db", port=20000, bk_instance_id=2001
        )
        c2, s2 = self._create_single_cluster(
            machine=machine, name="multi-c2", domain="multi-c2.db", port=20001, bk_instance_id=2002
        )

        # 下架第一个集群：同机仍有 c2，不应删除 Machine，只删除服务实例
        decommission(c1)
        self.assertFalse(Cluster.objects.filter(id=c1.id).exists())
        self.assertFalse(StorageInstance.objects.filter(id=s1.id).exists())
        self.assertTrue(Machine.objects.filter(bk_host_id=200002).exists())
        self.assertTrue(StorageInstance.objects.filter(id=s2.id).exists())
        cc_inst.recycle_host.assert_not_called()
        cc_inst.delete_service_instance.assert_called_once_with(bk_instance_ids=[2001])

        cc_inst.reset_mock()

        # 下架第二个集群：已无剩余实例，删除 Machine 并回收主机
        decommission(c2)
        self.assertFalse(Cluster.objects.filter(id=c2.id).exists())
        self.assertFalse(StorageInstance.objects.filter(id=s2.id).exists())
        self.assertFalse(Machine.objects.filter(bk_host_id=200002).exists())
        cc_inst.recycle_host.assert_called_once_with([200002], properties=ANY)
        cc_inst.delete_service_instance.assert_not_called()

    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_filters_recycled_host_service_instances_and_deletes_individually(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector
    ):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst

        # m1 上只有本集群的两个实例 -> 全部删完后 m1 回收，不应再对 m1 上的实例调 delete_service_instance
        m1 = self._create_machine(bk_host_id=200011, ip=cc.NORMAL_IP)
        # m2 上除本集群的两个实例外还有其他集群实例 -> m2 不回收，且两个服务实例应逐个调用删除
        m2 = self._create_machine(bk_host_id=200012, ip=cc.NORMAL_IP2)
        cluster, _ = self._create_single_cluster(
            machine=m1, name="combo-c1", domain="combo-c1.db", port=20000, bk_instance_id=2101
        )
        s1_extra = self._create_storage(machine=m1, port=20001, bk_instance_id=2102)
        s2_a = self._create_storage(machine=m2, port=20002, bk_instance_id=2201)
        s2_b = self._create_storage(machine=m2, port=20003, bk_instance_id=2202)
        cluster.storageinstance_set.add(s1_extra, s2_a, s2_b)

        self._create_single_cluster(
            machine=m2, name="combo-keep", domain="combo-keep.db", port=20004, bk_instance_id=2203
        )

        decommission(cluster)

        cc_inst.recycle_host.assert_called_once_with([200011], properties=ANY)
        self.assertEqual(
            cc_inst.delete_service_instance.call_args_list,
            [call(bk_instance_ids=[2201]), call(bk_instance_ids=[2202])],
        )

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_retries_once_on_1205_lock_wait_timeout(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, mock_sleep
    ):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200003)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="retry-1205", domain="retry-1205.db", port=20000, bk_instance_id=3001
        )

        attempts = {"count": 0}

        def _flaky_tx(cluster_id, machine_ids):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OperationalError(1205, "Lock wait timeout exceeded; try restarting transaction")
            return _decommission_meta_in_tx(cluster_id, machine_ids)

        with patch(
            "backend.db_meta.api.cluster.tendbsingle.decommission._decommission_meta_in_tx",
            side_effect=_flaky_tx,
        ):
            decommission(cluster)

        self.assertEqual(attempts["count"], 2)
        self.assertEqual(mock_sleep.call_count, 1)
        cc_inst.recycle_host.assert_called_once_with([200003], properties=ANY)
        self.assertFalse(Cluster.objects.filter(id=cluster.id).exists())

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_stops_after_2_attempts_on_persistent_1205(
        self, mock_cc_manage_cls, mock_delete_password, mock_sleep
    ):
        mock_cc_manage_cls.return_value = MagicMock()
        machine = self._create_machine(bk_host_id=200031)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="retry-1205-fail", domain="retry-1205-fail.db", port=20000, bk_instance_id=3031
        )

        with patch(
            "backend.db_meta.api.cluster.tendbsingle.decommission._decommission_meta_in_tx",
            side_effect=OperationalError(1205, "Lock wait timeout exceeded; try restarting transaction"),
        ) as mock_tx:
            with pytest.raises(OperationalError):
                decommission(cluster)

        self.assertEqual(mock_tx.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_retries_up_to_3_attempts_on_1213_deadlock(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, mock_sleep
    ):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200032)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="retry-1213", domain="retry-1213.db", port=20000, bk_instance_id=3032
        )

        attempts = {"count": 0}

        def _flaky_tx(cluster_id, machine_ids):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise OperationalError(1213, "Deadlock found when trying to get lock; try restarting transaction")
            return _decommission_meta_in_tx(cluster_id, machine_ids)

        with patch(
            "backend.db_meta.api.cluster.tendbsingle.decommission._decommission_meta_in_tx",
            side_effect=_flaky_tx,
        ):
            decommission(cluster)

        self.assertEqual(attempts["count"], 3)
        self.assertEqual(mock_sleep.call_count, 2)
        cc_inst.recycle_host.assert_called_once_with([200032], properties=ANY)

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_does_not_retry_non_lock_operational_error(
        self, mock_cc_manage_cls, mock_delete_password, mock_sleep
    ):
        mock_cc_manage_cls.return_value = MagicMock()
        machine = self._create_machine(bk_host_id=200004)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="nonlock-c1", domain="nonlock-c1.db", port=20000, bk_instance_id=4001
        )

        with patch(
            "backend.db_meta.api.cluster.tendbsingle.decommission._decommission_meta_in_tx",
            side_effect=OperationalError(2006, "MySQL server has gone away"),
        ) as mock_tx:
            with pytest.raises(OperationalError):
                decommission(cluster)

        self.assertEqual(mock_tx.call_count, 1)
        mock_sleep.assert_not_called()
        # 事务失败已回滚，候选记录应被清理
        self.assertFalse(compensate_pending_cc_cleanup(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id))

    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_crash_after_commit_before_precise_record_is_compensated(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector
    ):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst
        machine = self._create_machine(bk_host_id=200006)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="crash-c1", domain="crash-c1.db", port=20000, bk_instance_id=6001
        )

        saved = []

        def _save_then_crash(payload):
            # 第一次（候选记录）正常写入，第二次（精确记录）模拟进程崩溃
            if saved:
                raise RuntimeError("crash")
            saved.append(1)
            _save_pending_cc_cleanup(payload)

        with patch(
            "backend.db_meta.api.cluster.tendbsingle.decommission._save_pending_cc_cleanup",
            side_effect=_save_then_crash,
        ):
            with pytest.raises(RuntimeError):
                decommission(cluster)

        cc_inst.recycle_host.assert_not_called()
        self.assertFalse(Machine.objects.filter(bk_host_id=200006).exists())

        self.assertTrue(compensate_pending_cc_cleanup(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id))
        cc_inst.recycle_host.assert_called_once_with([200006], properties=ANY)

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_retries_recycle_host_on_api_error_only(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, mock_sleep
    ):
        cc_inst = MagicMock()
        cc_inst.recycle_host.side_effect = [ApiError("cc busy"), None]
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200005)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="ccretry-c1", domain="ccretry-c1.db", port=20000, bk_instance_id=5001
        )

        decommission(cluster)

        self.assertEqual(cc_inst.recycle_host.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)
        self.assertFalse(Machine.objects.filter(bk_host_id=200005).exists())

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_decommission_does_not_retry_recycle_host_on_value_error(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, mock_sleep
    ):
        cc_inst = MagicMock()
        cc_inst.recycle_host.side_effect = ValueError("bad cluster_type")
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200051)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="ccvalerr-c1", domain="ccvalerr-c1.db", port=20000, bk_instance_id=5051
        )

        with pytest.raises(ValueError):
            decommission(cluster)

        self.assertEqual(cc_inst.recycle_host.call_count, 1)
        mock_sleep.assert_not_called()

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_mysql_single_destroy_by_domain_compensates_cc_on_retry(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, _mock_sleep
    ):
        cc_inst = MagicMock()
        # 首次执行时 3 次尝试全部失败，随后节点重试时恢复成功
        cc_inst.recycle_host.side_effect = [
            ApiError("cc down 1"),
            ApiError("cc down 2"),
            ApiError("cc down 3"),
            None,
        ]
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200006)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="comp-domain", domain="comp-domain.db", port=20000, bk_instance_id=6001
        )

        meta = MySQLDBMeta(
            ticket_data={"bk_biz_id": constant.BK_BIZ_ID},
            cluster={"domain": "comp-domain.db", "bk_biz_id": constant.BK_BIZ_ID},
        )
        with pytest.raises(ApiError):
            meta.mysql_single_destroy_by_domain()

        # DB 元数据已删
        self.assertFalse(Cluster.objects.filter(id=cluster.id).exists())
        self.assertEqual(cc_inst.recycle_host.call_count, 3)

        # 节点重试：走 DoesNotExist 分支，命中待补偿缓存并补跑 CC 回收
        self.assertTrue(meta.mysql_single_destroy_by_domain())
        self.assertEqual(cc_inst.recycle_host.call_count, 4)

        # 补偿记录已清除，再次以不存在的集群调用应按严格模式抛出 Cluster.DoesNotExist
        with pytest.raises(Cluster.DoesNotExist):
            meta.mysql_single_destroy_by_domain()
        self.assertEqual(cc_inst.recycle_host.call_count, 4)

        # revoke 入口保持原幂等语义，无集群无缓存仍返回 True
        self.assertTrue(meta.mysql_single_destroy_for_revoke())

    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.time.sleep")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_mysql_single_destroy_by_id_compensates_cc_on_retry(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector, _mock_sleep
    ):
        cc_inst = MagicMock()
        cc_inst.recycle_host.side_effect = [
            ApiError("cc down 1"),
            ApiError("cc down 2"),
            ApiError("cc down 3"),
            None,
        ]
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200007)
        cluster, _ = self._create_single_cluster(
            machine=machine, name="comp-id", domain="comp-id.db", port=20000, bk_instance_id=7001
        )
        cluster_id = cluster.id

        meta = MySQLDBMeta(
            ticket_data={"bk_biz_id": constant.BK_BIZ_ID},
            cluster={"id": cluster_id},
        )
        with pytest.raises(ApiError):
            meta.mysql_single_destroy()

        self.assertFalse(Cluster.objects.filter(id=cluster_id).exists())
        self.assertEqual(cc_inst.recycle_host.call_count, 3)

        # 节点重试：按 cluster_id 命中待补偿缓存并补跑 CC 回收
        self.assertTrue(meta.mysql_single_destroy())
        self.assertEqual(cc_inst.recycle_host.call_count, 4)

        # 无待补偿记录时按严格模式抛出 ClusterNotExistException
        with pytest.raises(ClusterNotExistException):
            meta.mysql_single_destroy()
        self.assertEqual(cc_inst.recycle_host.call_count, 4)

    @skipUnless(connection.vendor == "mysql", "真实行锁并发测试仅在 MySQL REPEATABLE READ 环境下运行")
    @patch("backend.db_meta.signals.trigger_operate_collector")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.DBPrivManagerApi.delete_password")
    @patch("backend.db_meta.api.cluster.tendbsingle.decommission.CcManage")
    def test_concurrent_decommission_same_machine_under_mysql_rr(
        self, mock_cc_manage_cls, mock_delete_password, _mock_collector
    ):
        cc_inst = MagicMock()
        mock_cc_manage_cls.return_value = cc_inst

        machine = self._create_machine(bk_host_id=200008)
        c1, _ = self._create_single_cluster(
            machine=machine, name="conc-c1", domain="conc-c1.db", port=20000, bk_instance_id=8001
        )
        c2, _ = self._create_single_cluster(
            machine=machine, name="conc-c2", domain="conc-c2.db", port=20001, bk_instance_id=8002
        )

        barrier = threading.Barrier(2)
        errors = []

        def _worker(target_cluster):
            try:
                close_old_connections()
                barrier.wait(timeout=5)
                decommission(target_cluster)
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)
            finally:
                close_old_connections()

        t1 = threading.Thread(target=_worker, args=(c1,))
        t2 = threading.Thread(target=_worker, args=(c2,))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertFalse(Machine.objects.filter(bk_host_id=200008).exists())
        cc_inst.recycle_host.assert_called_once_with([200008], properties=ANY)
        self.assertEqual(cc_inst.delete_service_instance.call_count, 1)
