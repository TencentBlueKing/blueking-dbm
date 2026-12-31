# -*- coding: utf-8 -*-
import copy
from unittest.mock import patch

from django.test import TestCase

from backend.db_meta.enums import AccessLayer, ClusterType, MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import BKCity, Cluster, ClusterEntry, LogicalCity, Machine
from backend.exec_host.api.create import create
from backend.exec_host.api.decommission import decommission
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus
from backend.tests.mock_data import constant
from backend.tests.mock_data.components import cc

TEST_BK_CLOUD_ID = 0
TEST_NAME = "exechost-ut-01"


def _cc_api_mock_cloud0():
    hosts = copy.deepcopy(cc.MOCK_LIST_HOSTS_WITHOU_BIZ_RETURN)
    for info in hosts["info"]:
        info["bk_cloud_id"] = TEST_BK_CLOUD_ID
    return cc.CCApiMock(list_hosts_without_biz_return=hosts)


class ExecHostCreateTest(TestCase):
    def setUp(self):
        logical, _ = LogicalCity.objects.get_or_create(id=1, defaults={"name": "南京"})
        BKCity.objects.get_or_create(
            bk_idc_city_id=cc.REGISTERED_CITY_ID,
            defaults={"logical_city": logical, "bk_idc_city_name": "南京"},
        )

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_only_writes_exec_host_and_machine(self):
        job = create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            deploy_path="/data/mongo-dts",
            db_type="mongodb",
            purpose="mongoshake_dts",
            creator="tester",
        )
        self.assertEqual(job.status, ExecHostStatus.RUNNING.value)
        self.assertEqual(job.db_type, "mongodb")
        self.assertTrue(ExecHost.objects.filter(id=job.id).exists())
        self.assertTrue(Machine.objects.filter(ip=cc.NORMAL_IP, bk_cloud_id=TEST_BK_CLOUD_ID).exists())
        machine = Machine.objects.get(ip=cc.NORMAL_IP, bk_cloud_id=TEST_BK_CLOUD_ID)
        self.assertEqual(machine.machine_type, MachineType.EXEC_HOST.value)
        self.assertFalse(Cluster.objects.filter(cluster_type=ClusterType.ExecHost.value, name=TEST_NAME).exists())
        self.assertFalse(ClusterEntry.objects.filter(entry=cc.NORMAL_IP).exists())
        self.assertEqual(machine.spec_id, 0)

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_writes_spec_id_and_spec_config(self):
        spec_config = {"id": 83, "name": "exec-host-spec", "cpu": 4, "mem": 8}
        job = create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            creator="tester",
            spec_id=83,
            spec_config=spec_config,
        )
        machine = Machine.objects.get(ip=cc.NORMAL_IP, bk_cloud_id=TEST_BK_CLOUD_ID)
        self.assertEqual(job.status, ExecHostStatus.RUNNING.value)
        self.assertEqual(machine.spec_id, 83)
        self.assertEqual(machine.spec_config, spec_config)

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_rejects_duplicate_active_name(self):
        create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            creator="tester",
        )
        with self.assertRaises(DBMetaException):
            create(
                bk_biz_id=constant.BK_BIZ_ID,
                bk_cloud_id=TEST_BK_CLOUD_ID,
                name=TEST_NAME,
                ip=cc.NORMAL_IP2,
                creator="tester",
            )

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_rejects_existing_non_exec_host_machine(self):
        city = BKCity.objects.get(bk_idc_city_id=cc.REGISTERED_CITY_ID)
        Machine.objects.create(
            ip=cc.NORMAL_IP,
            bk_biz_id=constant.BK_BIZ_ID,
            machine_type=MachineType.MONGODB.value,
            bk_city=city,
            access_layer=AccessLayer.STORAGE.value,
            bk_host_id=200099,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            cluster_type=ClusterType.MongoReplicaSet.value,
        )
        with self.assertRaises(DBMetaException):
            create(
                bk_biz_id=constant.BK_BIZ_ID,
                bk_cloud_id=TEST_BK_CLOUD_ID,
                name=TEST_NAME,
                ip=cc.NORMAL_IP,
                creator="tester",
            )

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_rejects_active_exec_host_same_ip(self):
        create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            creator="tester",
        )
        with self.assertRaises(DBMetaException):
            create(
                bk_biz_id=constant.BK_BIZ_ID,
                bk_cloud_id=TEST_BK_CLOUD_ID,
                name="exechost-ut-02",
                ip=cc.NORMAL_IP,
                creator="tester",
            )

    @patch("backend.exec_host.api.decommission.CcManage")
    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_inserts_new_row_after_destroy_same_bk_host_id(self, _mock_cc_manage):
        first = create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            creator="tester",
            max_slots=4,
            remark="first",
        )
        lease = ExecHostLease.objects.create(
            exec_host=first,
            root_id="root-reuse-1",
            cluster_id=11,
            creator="tester",
            updater="tester",
        )
        decommission(exec_host_id=first.id, recycle_hosts=True, updater="tester")
        first.refresh_from_db()
        self.assertEqual(first.status, ExecHostStatus.DESTROYED.value)
        self.assertEqual(first.bk_host_id, 10001)
        self.assertEqual(first.remark, "first")

        created = create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name="exechost-ut-reapply",
            ip=cc.NORMAL_IP,
            creator="reapply",
            max_slots=8,
            remark="second",
            spec_id=83,
            spec_config={"id": 83, "cpu": 4},
        )
        first.refresh_from_db()
        self.assertNotEqual(created.id, first.id)
        self.assertEqual(created.status, ExecHostStatus.RUNNING.value)
        self.assertEqual(created.used_slots, 0)
        self.assertEqual(created.max_slots, 8)
        self.assertEqual(created.remark, "second")
        self.assertEqual(created.name, "exechost-ut-reapply")
        self.assertEqual(created.bk_biz_id, constant.BK_BIZ_ID)
        self.assertEqual(created.bk_cloud_id, TEST_BK_CLOUD_ID)
        self.assertEqual(created.ip, cc.NORMAL_IP)
        self.assertEqual(created.bk_host_id, 10001)
        self.assertEqual(first.status, ExecHostStatus.DESTROYED.value)
        self.assertEqual(first.remark, "first")
        self.assertEqual(ExecHost.objects.filter(bk_host_id=10001).count(), 2)
        self.assertTrue(Machine.objects.filter(ip=cc.NORMAL_IP, bk_cloud_id=TEST_BK_CLOUD_ID).exists())
        lease.refresh_from_db()
        self.assertEqual(lease.exec_host_id, first.id)

    @patch("backend.db_meta.api.machine.apis.CCApi", _cc_api_mock_cloud0())
    def test_create_inserts_new_row_when_only_destroyed_unique_keys_exist(self):
        stock = ExecHost.objects.create(
            name=TEST_NAME,
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            bk_host_id=10001,
            status=ExecHostStatus.DESTROYED.value,
            ip=cc.NORMAL_IP,
            max_slots=2,
            used_slots=1,
            remark="stale",
            creator="old",
            updater="old",
        )
        created = create(
            bk_biz_id=constant.BK_BIZ_ID,
            bk_cloud_id=TEST_BK_CLOUD_ID,
            name=TEST_NAME,
            ip=cc.NORMAL_IP,
            creator="tester",
            max_slots=6,
            remark="fresh",
        )
        stock.refresh_from_db()
        self.assertNotEqual(created.id, stock.id)
        self.assertEqual(created.status, ExecHostStatus.RUNNING.value)
        self.assertEqual(created.used_slots, 0)
        self.assertEqual(created.max_slots, 6)
        self.assertEqual(created.remark, "fresh")
        self.assertEqual(created.name, TEST_NAME)
        self.assertEqual(stock.status, ExecHostStatus.DESTROYED.value)
        self.assertEqual(stock.remark, "stale")
        self.assertEqual(stock.used_slots, 1)
        self.assertEqual(ExecHost.objects.filter(ip=cc.NORMAL_IP, bk_cloud_id=TEST_BK_CLOUD_ID).count(), 2)
