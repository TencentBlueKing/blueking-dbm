# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from backend.db_meta.enums import ClusterType, InstanceInnerRole, InstanceRole, TenDBClusterSpiderRole
from backend.flow.utils.mysql.dts.checksum_helper import _scope_to_checksum_patterns, build_dts_checksum_ticket_info
from backend.flow.utils.mysql.dts.migrate_helper import build_dts_routine_checksum_verify_kwargs
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskSpec, SourceSpec, SyncScope
from backend.ticket.builders.common.constants import MySQLChecksumTicketMode
from backend.ticket.builders.mysql.mysql_checksum import MySQLChecksumFlowBuilder
from backend.ticket.constants import TicketType


class ScopeToChecksumPatternsTest(SimpleTestCase):
    def test_table_routes_source_db_all_tables(self):
        scope = SyncScope(
            table_routes=[{"source_db": "bkapp-power--aqe", "source_table": "*", "target_db": "bkapp-power--djp"}]
        )
        db_patterns, ignore_dbs, table_patterns, ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["bkapp-power--aqe"])
        self.assertEqual(table_patterns, ["*"])
        self.assertEqual(ignore_dbs, ["infodba_dts"])
        self.assertEqual(ignore_tables, [])

    def test_custom_meta_schema_added_to_ignore_dbs(self):
        scope = SyncScope(do_dbs=["app"], ignore_dbs=["tmp_db"], do_tables=[{"schema": "*", "table": "*"}])
        _db_patterns, ignore_dbs, _table_patterns, _ignore_tables = _scope_to_checksum_patterns(
            scope, meta_schema="custom_dts_meta"
        )
        self.assertEqual(ignore_dbs, ["tmp_db", "infodba_dts", "custom_dts_meta"])

    def test_table_routes_prefix_star_becomes_percent(self):
        scope = SyncScope(table_routes=[{"source_db": "bkapp-power--aqe", "source_table": "tb_*"}])
        db_patterns, _ignore_dbs, table_patterns, _ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["bkapp-power--aqe"])
        self.assertEqual(table_patterns, ["tb_%"])

    def test_source_db_pattern_preferred(self):
        scope = SyncScope(
            table_routes=[{"source_db": "db_exact", "source_db_pattern": "shard_*", "source_table": "*"}]
        )
        db_patterns, _ignore_dbs, table_patterns, _ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["shard_%"])
        self.assertEqual(table_patterns, ["*"])

    def test_missing_source_table_defaults_star(self):
        scope = SyncScope(table_routes=[{"source_db": "db_a"}])
        _db_patterns, _ignore_dbs, table_patterns, _ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(table_patterns, ["*"])

    def test_table_routes_win_over_db_patterns(self):
        scope = SyncScope(
            do_dbs=["should_not_use"],
            table_routes=[{"source_db": "bkapp-power--aqe", "source_table": "*"}],
        )
        db_patterns, _ignore_dbs, table_patterns, _ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["bkapp-power--aqe"])
        self.assertEqual(table_patterns, ["*"])

    def test_same_name_percent_stays_checksum_percent(self):
        from backend.flow.utils.mysql.dts.migrate_plan import _parse_sync_scope

        scope = _parse_sync_scope(
            {
                "db_patterns": ["db%"],
                "table_patterns": ["tb%"],
                "ignore_tables": ["tb1%"],
            }
        )
        db_patterns, _ignore_dbs, table_patterns, ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["db%"])
        self.assertEqual(table_patterns, ["tb%"])
        self.assertEqual(ignore_tables, ["tb1%"])

    def test_same_name_mid_percent_stays_checksum_percent(self):
        from backend.flow.utils.mysql.dts.migrate_plan import _parse_sync_scope

        scope = _parse_sync_scope({"db_patterns": ["pre%mid"], "table_patterns": ["*"]})
        db_patterns, _ignore_dbs, table_patterns, _ignore_tables = _scope_to_checksum_patterns(scope)
        self.assertEqual(db_patterns, ["pre%mid"])
        self.assertEqual(table_patterns, ["*"])


def _role_value(role):
    return getattr(role, "value", role)


def _make_storage_instance(*, inst_id, ip, port, role=None):
    machine = SimpleNamespace(ip=ip, id=inst_id)
    ins = SimpleNamespace(
        id=inst_id,
        machine=machine,
        machine_id=inst_id,
        port=port,
        instance_role=role,
        instance_inner_role=InstanceInnerRole.MASTER.value,
    )
    return ins


def _make_proxy_instance(*, inst_id, ip, port, spider_role=None):
    machine = SimpleNamespace(ip=ip, id=inst_id)
    return SimpleNamespace(
        id=inst_id,
        machine=machine,
        machine_id=inst_id,
        port=port,
        spider_role=_role_value(spider_role) if spider_role is not None else None,
    )


class _StorageQS:
    def __init__(self, storages):
        self._storages = list(storages)

    def filter(self, **kwargs):
        items = self._storages
        if "instance_role" in kwargs:
            items = [s for s in items if s.instance_role == kwargs["instance_role"]]
        if "instance_inner_role" in kwargs:
            items = [s for s in items if s.instance_inner_role == kwargs["instance_inner_role"]]
        if "machine__ip" in kwargs:
            items = [s for s in items if s.machine.ip == kwargs["machine__ip"]]
        if "port" in kwargs:
            items = [s for s in items if s.port == kwargs["port"]]
        return _StorageQS(items)

    def first(self):
        return self._storages[0] if self._storages else None

    def get(self, **kwargs):
        for s in self._storages:
            if all(getattr(s, k) == v for k, v in kwargs.items()):
                return s
        raise LookupError(kwargs)


class _ProxyQS:
    def __init__(self, proxies):
        self._proxies = list(proxies)

    def filter(self, **kwargs):
        items = self._proxies
        role = kwargs.get("tendbclusterspiderext__spider_role")
        if role is not None:
            role_val = _role_value(role)
            items = [p for p in items if p.spider_role == role_val]
        if "machine__ip" in kwargs:
            items = [p for p in items if p.machine.ip == kwargs["machine__ip"]]
        if "port" in kwargs:
            items = [p for p in items if p.port == kwargs["port"]]
        return _ProxyQS(items)

    def first(self):
        return self._proxies[0] if self._proxies else None


def _cluster(*, cluster_id, cluster_type, storages=None, proxies=None, bk_biz_id=21, bk_cloud_id=0):
    cluster = MagicMock()
    cluster.id = cluster_id
    cluster.cluster_type = cluster_type
    cluster.bk_biz_id = bk_biz_id
    cluster.bk_cloud_id = bk_cloud_id
    cluster.storageinstance_set = _StorageQS(storages or [])
    cluster.proxyinstance_set = _ProxyQS(proxies or [])
    return cluster


class BuildDtsChecksumTicketInfoTest(SimpleTestCase):
    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_uses_mysql_dts_checksum_type(self, mock_cluster_cls):
        src_cluster = SimpleNamespace(
            id=100,
            bk_biz_id=21,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBHA.value,
            storageinstance_set=MagicMock(),
        )
        dst_cluster = SimpleNamespace(
            id=200,
            bk_biz_id=21,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBHA.value,
            storageinstance_set=MagicMock(),
        )
        master_ins = _make_storage_instance(inst_id=1, ip="127.0.0.1", port=3306)
        slave_ins = _make_storage_instance(inst_id=2, ip="127.0.0.2", port=3306)
        src_cluster.storageinstance_set.filter.return_value.first.return_value = master_ins
        dst_cluster.storageinstance_set.filter.return_value.first.return_value = slave_ins
        mock_cluster_cls.objects.get.side_effect = [src_cluster, dst_cluster]

        task_spec = DtsTaskSpec(
            task_name="mysql-dts-21-100-200",
            target_cluster_id=200,
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="source-100-abc",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.1:3306",
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)

        self.assertEqual(info["ticket_type"], TicketType.MYSQL_DTS_CHECKSUM)
        details = info["details"]
        self.assertTrue(details["dts_mode"])
        self.assertFalse(details["is_sync_non_innodb"])
        self.assertFalse(details["need_manual_confirm"])
        self.assertEqual(details["data_repair"], {"is_repair": False, "mode": MySQLChecksumTicketMode.MANUAL})
        info0 = details["infos"][0]
        self.assertEqual(info0["cluster_id"], 100)
        self.assertEqual(info0["master"]["ip"], "127.0.0.1")
        self.assertEqual(info0["slaves"][0]["ip"], "127.0.0.2")
        self.assertEqual(info0["db_patterns"], ["db_a"])


class DtsChecksumTargetSpiderAlignTest(SimpleTestCase):
    """AE1–AE4：TenDBCluster 目标对齐 DTS Spider；HA 目标与源端行为不变。"""

    def _ha_src_cluster(self):
        master = _make_storage_instance(inst_id=9, ip="127.0.0.10", port=20000, role=InstanceRole.BACKEND_MASTER.value)
        master.is_stand_by = False
        master.instance_inner_role = InstanceInnerRole.MASTER.value
        standby = _make_storage_instance(
            inst_id=11, ip="127.0.0.12", port=20000, role=InstanceRole.BACKEND_SLAVE.value
        )
        standby.is_stand_by = True
        standby.instance_inner_role = InstanceInnerRole.SLAVE.value
        other = _make_storage_instance(inst_id=10, ip="127.0.0.11", port=20000, role=InstanceRole.BACKEND_SLAVE.value)
        other.is_stand_by = False
        other.instance_inner_role = InstanceInnerRole.SLAVE.value
        return _cluster(
            cluster_id=100,
            cluster_type=ClusterType.TenDBHA.value,
            storages=[other, standby, master],
        )

    def _cluster_dst(self):
        remote = _make_storage_instance(inst_id=40, ip="127.0.0.40", port=20000, role=InstanceRole.REMOTE_MASTER.value)
        primary = _make_proxy_instance(
            inst_id=50,
            ip="127.0.0.8",
            port=26000,
            spider_role=TenDBClusterSpiderRole.SPIDER_MASTER,
        )
        secondary = _make_proxy_instance(
            inst_id=51,
            ip="127.0.0.5",
            port=25000,
            spider_role=TenDBClusterSpiderRole.SPIDER_MASTER,
        )
        return (
            _cluster(
                cluster_id=200,
                cluster_type=ClusterType.TenDBCluster.value,
                storages=[remote],
                proxies=[primary, secondary],
            ),
            remote,
            primary,
            secondary,
        )

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_ae1_explicit_target_spider_not_remote_master(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, remote, unused_primary, secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-ae1",
            target_cluster_id=200,
            target_spider="127.0.0.5:25000",
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.12:20000",
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        slave = info["details"]["infos"][0]["slaves"][0]
        self.assertEqual((slave["ip"], slave["port"]), (secondary.machine.ip, secondary.port))
        self.assertNotEqual((slave["ip"], slave["port"]), (remote.machine.ip, remote.port))
        self.assertEqual(slave["instance_inner_role"], InstanceInnerRole.SLAVE.value)
        self.assertEqual(slave["id"], secondary.id)
        self.assertEqual(slave["bk_host_id"], secondary.machine_id)

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_ae3_default_spider_master_when_target_spider_none(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, remote, primary, unused_secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-ae3",
            target_cluster_id=200,
            target_spider=None,
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.12:20000",
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        slave = info["details"]["infos"][0]["slaves"][0]
        self.assertEqual((slave["ip"], slave["port"]), (primary.machine.ip, primary.port))
        self.assertNotEqual((slave["ip"], slave["port"]), (remote.machine.ip, remote.port))

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_ae2_unspecified_source_is_master(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, unused_remote, unused_primary, unused_secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-ae2",
            target_cluster_id=200,
            target_spider="127.0.0.5:25000",
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        master = info["details"]["infos"][0]["master"]
        self.assertEqual((master["ip"], master["port"]), ("127.0.0.10", 20000))

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_checksum_stays_on_backend_master_when_source_instance_role_is_slave(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, unused_remote, unused_primary, unused_secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-slave-role",
            target_cluster_id=200,
            target_spider="127.0.0.5:25000",
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_instance_role=InstanceRole.BACKEND_SLAVE.value,
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        master = info["details"]["infos"][0]["master"]
        self.assertEqual((master["ip"], master["port"]), ("127.0.0.10", 20000))
        self.assertEqual(master["instance_inner_role"], InstanceInnerRole.MASTER.value)

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_slave_backup_locale_checksum_stays_on_backend_master(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, unused_remote, unused_primary, unused_secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]
        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-source-role-slave",
            target_cluster_id=200,
            target_spider="127.0.0.5:25000",
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    backup_locale="slave",
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        master = info["details"]["infos"][0]["master"]
        self.assertEqual((master["ip"], master["port"]), ("127.0.0.10", 20000))
        self.assertNotEqual(master["ip"], "127.0.0.12")
        self.assertEqual(master["instance_inner_role"], InstanceInnerRole.MASTER.value)

    @patch("backend.flow.utils.mysql.dts.migrate_helper.Cluster")
    def test_routine_checksum_ignores_slave_source_host(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        target_master = _make_storage_instance(
            inst_id=20, ip="127.0.0.20", port=20000, role=InstanceRole.BACKEND_MASTER.value
        )
        dst = _cluster(cluster_id=200, cluster_type=ClusterType.TenDBHA.value, storages=[target_master])
        clusters = {100: src, 200: dst}

        def _get_cluster(*args, **kwargs):
            return clusters[kwargs["id"]]

        mock_cluster_cls.objects.get.side_effect = _get_cluster
        task_spec = DtsTaskSpec(
            task_name="ha-routine",
            target_cluster_id=200,
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.12:20000",
                    backup_locale="slave",
                )
            ],
        )
        kwargs = build_dts_routine_checksum_verify_kwargs(task_spec)
        self.assertEqual(
            kwargs["checksum_instance_tuples"], [{"master": "127.0.0.10:20000", "slave": "127.0.0.20:20000"}]
        )

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_ae4_ha_to_ha_still_uses_backend_master(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        backend_master = _make_storage_instance(
            inst_id=20, ip="127.0.0.22", port=20000, role=InstanceRole.BACKEND_MASTER.value
        )
        dst = _cluster(
            cluster_id=200,
            cluster_type=ClusterType.TenDBHA.value,
            storages=[backend_master],
        )
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-ha-ae4",
            target_cluster_id=200,
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.12:20000",
                )
            ],
        )
        info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)
        slave = info["details"]["infos"][0]["slaves"][0]
        self.assertEqual((slave["ip"], slave["port"]), (backend_master.machine.ip, backend_master.port))
        self.assertEqual(slave["instance_inner_role"], InstanceInnerRole.SLAVE.value)

    @patch("backend.flow.utils.mysql.dts.checksum_helper.Cluster")
    def test_invalid_spider_endpoint_raises(self, mock_cluster_cls):
        src = self._ha_src_cluster()
        dst, unused_remote, unused_primary, unused_secondary = self._cluster_dst()
        mock_cluster_cls.objects.get.side_effect = [src, dst]

        task_spec = DtsTaskSpec(
            task_name="ha-to-cluster-bad-spider",
            target_cluster_id=200,
            target_spider="127.0.0.99:25000",
            sources=[
                SourceSpec(
                    cluster_id=100,
                    source_name="src-100",
                    sync_scope=SyncScope(do_dbs=["db_a"], do_tables=[{"schema": "*", "table": "*"}]),
                    source_host="127.0.0.12:20000",
                )
            ],
        )
        with self.assertRaises(ValueError):
            build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)


class DtsModePatchTicketDetailTest(SimpleTestCase):
    @patch("backend.ticket.builders.common.base.BaseTicketFlowBuilderPatchMixin.patch_ticket_detail")
    @patch("backend.ticket.builders.mysql.mysql_checksum.DBInstance")
    @patch("backend.ticket.builders.mysql.mysql_checksum.StorageInstance")
    def test_dts_mode_preserves_preset_master(self, mock_storage_cls, mock_db_instance, mock_super_patch):
        preset_master = {
            "id": 99,
            "ip": "127.0.0.9",
            "port": 3306,
            "instance_inner_role": InstanceInnerRole.MASTER.value,
        }
        cluster_master = MagicMock()
        cluster_master.cluster.first.return_value.id = 100
        cluster_master.id = 1
        cluster_master.instance_inner_role = InstanceInnerRole.MASTER.value
        cluster_master.ip_port = "127.0.0.1:3306"
        mock_storage_cls.objects.select_related.return_value.filter.return_value = [cluster_master]
        mock_db_instance.from_inst_obj.return_value.as_dict.return_value = {
            "ip": "127.0.0.1",
            "port": 3306,
            "bk_cloud_id": 0,
            "bk_host_id": 1,
        }
        mock_super_patch.return_value = None

        ticket = MagicMock()
        ticket.details = {
            "dts_mode": True,
            "timing": "2026-07-24T12:15:00+08:00",
            "infos": [
                {
                    "cluster_id": 100,
                    "master": dict(preset_master),
                    "slaves": [{"ip": "127.0.0.2", "port": 3306}],
                }
            ],
        }
        builder = MySQLChecksumFlowBuilder(ticket)
        builder.patch_ticket_detail()

        self.assertEqual(ticket.details["infos"][0]["master"]["ip"], "127.0.0.9")
        self.assertEqual(ticket.details["infos"][0]["slaves"][0]["ip"], "127.0.0.2")


class DtsChecksumPayloadTest(SimpleTestCase):
    """get_checksum_payload 必须把 MYSQL_DTS_CHECKSUM 的 db_patterns 下发给 actuator。"""

    def _payload(self, ticket_type, db_patterns):
        from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload

        obj = MysqlActPayload.__new__(MysqlActPayload)
        obj.account = {}
        obj.ticket_data = {
            "ticket_type": ticket_type,
            "bk_biz_id": 20,
            "cluster_id": 322,
            "immute_domain": "mysql57db.brook.make.db",
            "master": {"ip": "127.0.0.1", "port": 20000, "instance_inner_role": "master"},
            "slaves": [],
            "db_patterns": db_patterns,
            "ignore_dbs": [],
            "table_patterns": ["*"],
            "ignore_tables": [],
            "runtime_hour": 48,
            "uid": 967,
            "dts_mode": True,
            "dts_master_addr": "127.0.0.2:12345",
            "dts_task_name": "demo-task",
            "dts_source_name_list": ["demo-source1", "demo-source2"],
        }
        return obj.get_checksum_payload(
            trans_data={"master_access_slave_user": "u", "master_access_slave_password": "p"}
        )

    def test_mysql_dts_checksum_keeps_db_patterns(self):
        result = self._payload(TicketType.MYSQL_DTS_CHECKSUM.value, ["make001"])
        self.assertEqual(result["payload"]["extend"]["db_patterns"], ["make001"])
        self.assertEqual(result["payload"]["extend"]["table_patterns"], ["*"])

    def test_mysql_checksum_keeps_db_patterns(self):
        result = self._payload(TicketType.MYSQL_CHECKSUM.value, ["make001"])
        self.assertEqual(result["payload"]["extend"]["db_patterns"], ["make001"])
