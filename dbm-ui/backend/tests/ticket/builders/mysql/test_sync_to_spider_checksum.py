# -*- coding: utf-8 -*-
"""SYNC_TO_SPIDER_CHECKSUM 单据校验、Builder、Flow 选点、Payload 与互斥矩阵测试。"""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase

from backend.db_meta.enums import ClusterType, InstancePhase, InstanceStatus
from backend.flow.engine.bamboo.scene.mysql.sync_to_spider_checksum import _resolve_checksum_source_targets
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.ticket.builders.mysql.sync_to_spider_checksum import (
    SyncToSpiderChecksumBuilder,
    SyncToSpiderChecksumDetailSerializer,
)
from backend.ticket.constants import EXCLUSIVE_TICKET_EXCEL_PATH, TicketType
from backend.utils.excel import ExcelHandler


class SyncToSpiderChecksumSerializerTest(SimpleTestCase):
    @patch("backend.ticket.builders.mysql.base.MySQLBaseOperateDetailSerializer.validate")
    @patch("backend.ticket.builders.mysql.base.CommonValidate.validate_database_table_selector")
    def test_validate_returns_attrs_and_maps_cluster_id_without_target_address(
        self, mock_selector, mock_super_validate
    ):
        attrs = {
            "infos": [
                {
                    "source_cluster_id": 100,
                    "db_patterns": ["db_a"],
                    "ignore_dbs": [],
                    "table_patterns": ["*"],
                    "ignore_tables": [],
                }
            ]
        }
        mock_super_validate.return_value = attrs
        mock_selector.return_value = (True, "")

        slz = SyncToSpiderChecksumDetailSerializer(context={"bk_biz_id": 21})
        result = slz.validate(attrs)

        self.assertEqual(result, attrs)
        self.assertNotIn("target_address", result["infos"][0])
        passed_infos = mock_selector.call_args.kwargs["infos"]
        self.assertEqual(passed_infos[0]["cluster_id"], 100)


class SyncToSpiderChecksumBuilderTest(SimpleTestCase):
    def test_need_itsm_is_false(self):
        builder = SyncToSpiderChecksumBuilder(ticket=MagicMock(details={}))
        self.assertFalse(builder.need_itsm)
        self.assertFalse(SyncToSpiderChecksumBuilder.editable_need_itsm)
        self.assertFalse(SyncToSpiderChecksumBuilder.default_need_itsm)

    @patch("backend.ticket.builders.mysql.base.BaseMySQLTicketFlowBuilder.patch_ticket_detail")
    def test_patch_ticket_detail_sets_trigger_time(self, _mock_super):
        ticket = MagicMock()
        ticket.details = {"timing": "2026-12-22 02:00:00+0800"}
        builder = SyncToSpiderChecksumBuilder(ticket=ticket)
        builder.patch_ticket_detail()
        self.assertEqual(ticket.details["trigger_time"], "2026-12-22 02:00:00+0800")
        ticket.save.assert_called_once_with(update_fields=["details"])


class SyncToSpiderChecksumPayloadTest(SimpleTestCase):
    def test_format_shard_db_patterns(self):
        self.assertEqual(
            MysqlActPayload.format_shard_db_patterns(["db_a", "db%", "*", "", "  "], 0), ["db_a_0", "db%", "*"]
        )
        self.assertEqual(MysqlActPayload.format_shard_db_patterns(["db_a", ""], None), ["db_a"])

    def test_payload_uses_cluster_shard_id_and_empty_slaves(self):
        payload_builder = MysqlActPayload.__new__(MysqlActPayload)
        payload_builder.account = {"monitor_user": "u"}
        payload_builder.cluster = {
            "source_ip": "127.0.0.10",
            "source_port": 20000,
            "source_inner_role": "master",
            "shard_id": 2,
        }
        payload_builder.ticket_data = {
            "bk_biz_id": 21,
            "source_cluster_id": 100,
            "immute_domain": "src.db.com",
            "db_patterns": ["db_a", ""],
            "ignore_dbs": ["tmp"],
            "table_patterns": ["*"],
            "ignore_tables": [],
            "runtime_hour": 48,
            "repl_table": "checksum_999",
        }
        result = payload_builder.sync_to_spider_checksum_payload()
        extend = result["payload"]["extend"]
        self.assertEqual(extend["cluster_id"], 100)
        self.assertEqual(extend["slaves"], [])
        self.assertEqual(extend["db_patterns"], ["db_a_2"])
        self.assertEqual(extend["ignore_dbs"], ["tmp_2"])
        self.assertTrue(extend["dts_mode"])


class ResolveChecksumSourceTargetsTest(SimpleTestCase):
    def test_tendbcluster_collects_shards_and_rejects_unhealthy_ejector(self):
        ok_ejector = SimpleNamespace(
            status=InstanceStatus.RUNNING, phase=InstancePhase.ONLINE, ip_port="127.0.0.10:20000"
        )
        cluster = MagicMock(id=100, cluster_type=ClusterType.TenDBCluster.value)
        cluster.tendbclusterstorageset_set.select_related.return_value.order_by.return_value = [
            SimpleNamespace(shard_id=0, storage_instance_tuple=SimpleNamespace(ejector=ok_ejector))
        ]
        self.assertEqual(_resolve_checksum_source_targets(cluster), [(0, ok_ejector)])

        bad_ejector = SimpleNamespace(
            status=InstanceStatus.UNAVAILABLE, phase=InstancePhase.ONLINE, ip_port="127.0.0.11:20000"
        )
        cluster.tendbclusterstorageset_set.select_related.return_value.order_by.return_value = [
            SimpleNamespace(shard_id=1, storage_instance_tuple=SimpleNamespace(ejector=bad_ejector))
        ]
        with self.assertRaises(ValueError):
            _resolve_checksum_source_targets(cluster)


class SpiderDtsExclusiveTicketMapTest(SimpleTestCase):
    def test_sync_to_spider_checksum_parallel_with_tendbcluster_dts_migrate(self):
        path = os.path.join(settings.BASE_DIR, EXCLUSIVE_TICKET_EXCEL_PATH)
        matrix = ExcelHandler.paser_matrix(path)
        label_value_map = {TicketType.get_choice_label(v): v for v in TicketType.get_values()}
        exclusive_map = {}
        for row_label, inner in matrix.items():
            row_key = label_value_map[row_label]
            exclusive_map.setdefault(row_key, {})
            for col_label, value in inner.items():
                exclusive_map[row_key][label_value_map[col_label]] = value == "N"

        checksum = TicketType.SYNC_TO_SPIDER_CHECKSUM.value
        migrates = (
            TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE.value,
            TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME.value,
        )
        for migrate in migrates:
            self.assertFalse(exclusive_map[checksum][migrate])
            self.assertFalse(exclusive_map[migrate][checksum])
        self.assertTrue(exclusive_map[migrates[0]][migrates[1]])
        self.assertFalse(exclusive_map[checksum][checksum])
