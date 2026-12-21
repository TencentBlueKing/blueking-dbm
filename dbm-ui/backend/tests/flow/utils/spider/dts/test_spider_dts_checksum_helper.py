# -*- coding: utf-8 -*-
"""TenDBCluster DTS 数据校验 helper、结果检查纯函数与 subflow 编排单元测试。"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from backend.flow.plugins.components.collections.mysql.dts.migrate.poll_catchup import MysqlDtsPollCatchupComponent
from backend.flow.plugins.components.collections.mysql.mysql_checksum_ticket import MySQLCheckSumTicketComponent
from backend.flow.plugins.components.collections.mysql.mysql_checksum_ticket_status import (
    MySQLCheckSumTicketProbeComponent,
)
from backend.flow.plugins.components.collections.spider.dts.checksum_result import (
    SpiderDtsChecksumResultComponent,
    build_dts_checksum_check_sqls,
    evaluate_dts_checksum_rpc_result,
)
from backend.flow.utils.mysql.dts.context import MysqlDtsChecksumSubflowInput
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskSpec, SourceSpec, SyncScope
from backend.flow.utils.spider.dts.checksum_helper import (
    build_spider_dts_checksum_ticket_info,
    resolve_spider_dts_checksum_target,
)
from backend.ticket.constants import TicketType


def _make_task_spec(*, target_spider=None, sources=None, sync_scope=None):
    scope = sync_scope or SyncScope(table_routes=[{"source_db": "db_a", "source_table": "tb_*", "target_db": "db_b"}])
    if sources is None:
        sources = [
            SourceSpec(cluster_id=100, source_name="src-0", sync_scope=scope, shard_index=0, shard_count=2),
            SourceSpec(cluster_id=100, source_name="src-1", sync_scope=scope, shard_index=1, shard_count=2),
        ]
    return DtsTaskSpec(
        task_name="spider-dts-100-200",
        target_cluster_id=200,
        target_spider=target_spider,
        sources=sources,
    )


class SpiderDtsChecksumHelperTest(SimpleTestCase):
    def test_ticket_info_omits_target_address_and_maps_source_scope(self):
        task_spec = _make_task_spec(target_spider="127.0.0.9:25000")
        info = build_spider_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)

        self.assertEqual(info["ticket_type"], TicketType.SYNC_TO_SPIDER_CHECKSUM)
        self.assertEqual(info["bk_biz_id"], 21)
        self.assertFalse(info["details"]["need_manual_confirm"])
        info0 = info["details"]["infos"][0]
        self.assertEqual(info0["source_cluster_id"], 100)
        self.assertNotIn("target_address", info0)
        self.assertEqual(info0["db_patterns"], ["db_a"])
        self.assertEqual(info0["table_patterns"], ["tb_%"])

    def test_ticket_info_rejects_multiple_source_clusters(self):
        scope = SyncScope(do_dbs=["db_a"])
        task_spec = _make_task_spec(
            sources=[
                SourceSpec(cluster_id=100, source_name="s0", sync_scope=scope, shard_index=0),
                SourceSpec(cluster_id=101, source_name="s1", sync_scope=scope, shard_index=0),
            ]
        )
        with self.assertRaises(ValueError):
            build_spider_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=21)

    @patch("backend.flow.utils.spider.dts.checksum_helper.shard_remote_master")
    @patch("backend.flow.utils.spider.dts.checksum_helper.Cluster")
    def test_resolve_target_uses_explicit_target_spider_and_collects_masters(
        self, mock_cluster_cls, mock_shard_master
    ):
        src_cluster = SimpleNamespace(id=100, bk_cloud_id=0)
        dst_cluster = MagicMock(id=200, bk_cloud_id=3)
        dst_cluster.proxyinstance_set.filter.return_value.exists.return_value = True
        mock_cluster_cls.objects.get.side_effect = [src_cluster, dst_cluster]
        mock_shard_master.side_effect = [
            SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.10"), port=20000),
            SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.11"), port=20001),
        ]

        target = resolve_spider_dts_checksum_target(_make_task_spec(target_spider="127.0.0.9:25000"))

        self.assertEqual(target.source_cluster_id, 100)
        self.assertEqual(target.target_bk_cloud_id, 3)
        self.assertEqual(target.target_address, "127.0.0.9:25000")
        self.assertEqual(target.expected_masters, ["127.0.0.10:20000", "127.0.0.11:20001"])

    @patch("backend.flow.utils.spider.dts.checksum_helper.Cluster")
    def test_resolve_target_rejects_spider_not_in_dst_cluster(self, mock_cluster_cls):
        src_cluster = SimpleNamespace(id=100, bk_cloud_id=0)
        dst_cluster = MagicMock(id=200, bk_cloud_id=0)
        dst_cluster.proxyinstance_set.filter.return_value.exists.return_value = False
        mock_cluster_cls.objects.get.side_effect = [src_cluster, dst_cluster]

        with self.assertRaises(ValueError):
            resolve_spider_dts_checksum_target(_make_task_spec(target_spider="127.0.0.9:25000"))


class EvaluateDtsChecksumRpcResultTest(SimpleTestCase):
    EXPECTED = ["127.0.0.10:20000", "127.0.0.11:20001"]

    def test_build_sqls_contains_null_safe_checks(self):
        sqls = build_dts_checksum_check_sqls("infodba_schema.checksum_99")
        self.assertEqual(len(sqls), 2)
        self.assertIn("DISTINCT master_ip, master_port", sqls[0])
        self.assertIn("this_crc <=> master_crc", sqls[1])
        self.assertIn("this_cnt <=> master_cnt", sqls[1])

    def test_all_shards_finished_with_string_ports_and_no_diff_passes(self):
        rpc_result = [
            {
                "error_msg": "",
                "cmd_results": [
                    {
                        "error_msg": "",
                        "table_data": [
                            {"master_ip": "127.0.0.10", "master_port": "20000"},
                            {"master_ip": "127.0.0.11", "master_port": 20001},
                        ],
                    },
                    {"error_msg": "", "table_data": []},
                ],
            }
        ]
        ok, logs = evaluate_dts_checksum_rpc_result(rpc_result=rpc_result, expected_masters=self.EXPECTED)
        self.assertTrue(ok)
        self.assertTrue(any("consistent" in line.lower() for line in logs))

    def test_missing_shard_end_marker_fails(self):
        rpc_result = [
            {
                "error_msg": "",
                "cmd_results": [
                    {"error_msg": "", "table_data": [{"master_ip": "127.0.0.10", "master_port": 20000}]},
                    {"error_msg": "", "table_data": []},
                ],
            }
        ]
        ok, logs = evaluate_dts_checksum_rpc_result(rpc_result=rpc_result, expected_masters=self.EXPECTED)
        self.assertFalse(ok)
        self.assertIn("127.0.0.11:20001", "\n".join(logs))

    def test_diff_row_fails(self):
        rpc_result = [
            {
                "error_msg": "",
                "cmd_results": [
                    {
                        "error_msg": "",
                        "table_data": [
                            {"master_ip": "127.0.0.10", "master_port": 20000},
                            {"master_ip": "127.0.0.11", "master_port": 20001},
                        ],
                    },
                    {
                        "error_msg": "",
                        "table_data": [
                            {
                                "master_ip": "127.0.0.10",
                                "master_port": 20000,
                                "db_table": "db_a_0.t1",
                                "this_crc": "aaa",
                                "master_crc": None,
                                "this_cnt": 10,
                                "master_cnt": 10,
                            }
                        ],
                    },
                ],
            }
        ]
        ok, logs = evaluate_dts_checksum_rpc_result(rpc_result=rpc_result, expected_masters=self.EXPECTED)
        self.assertFalse(ok)
        self.assertIn("db_a_0.t1", "\n".join(logs))

    def test_sql_level_error_msg_fails(self):
        rpc_result = [
            {
                "error_msg": "",
                "cmd_results": [
                    {
                        "error_msg": "",
                        "table_data": [
                            {"master_ip": "127.0.0.10", "master_port": 20000},
                            {"master_ip": "127.0.0.11", "master_port": 20001},
                        ],
                    },
                    {"error_msg": "Table does not exist", "table_data": []},
                ],
            }
        ]
        ok, logs = evaluate_dts_checksum_rpc_result(rpc_result=rpc_result, expected_masters=self.EXPECTED)
        self.assertFalse(ok)
        self.assertIn("Table does not exist", "\n".join(logs))


class SpiderDtsChecksumSubflowWiringTest(SimpleTestCase):
    def test_subflow_wires_four_acts_with_spider_result_component(self):
        acts = []

        class FakeSub:
            def add_act(self, **kwargs):
                acts.append(kwargs)

        fake_target = SimpleNamespace(
            target_bk_cloud_id=2,
            target_address="127.0.0.9:25000",
            expected_masters=["127.0.0.10:20000"],
        )
        with (
            patch(
                "backend.flow.engine.bamboo.scene.spider.dts.spider_dts_checksum_subflow.build_spider_dts_checksum_ticket_info",
                return_value={"details": {"infos": [{"source_cluster_id": 100}]}},
            ),
            patch(
                "backend.flow.engine.bamboo.scene.spider.dts.spider_dts_checksum_subflow.resolve_spider_dts_checksum_target",
                return_value=fake_target,
            ),
            patch(
                "backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_checksum_subflow.SubBuilder",
                return_value=FakeSub(),
            ),
        ):
            from backend.flow.engine.bamboo.scene.spider.dts.spider_dts_checksum_subflow import (
                spider_dts_checksum_subflow,
            )

            spider_dts_checksum_subflow(
                inp=MysqlDtsChecksumSubflowInput(root_id="r1", bk_biz_id=3, ticket_id=9, master_addr="1.1.1.1:8261"),
                task_spec=_make_task_spec(),
                need_catchup_before_result=True,
            )

        self.assertEqual(
            [a["act_component_code"] for a in acts],
            [
                MySQLCheckSumTicketComponent.code,
                MySQLCheckSumTicketProbeComponent.code,
                MysqlDtsPollCatchupComponent.code,
                SpiderDtsChecksumResultComponent.code,
            ],
        )
        self.assertEqual(acts[3]["kwargs"]["target_address"], "127.0.0.9:25000")
        self.assertEqual(acts[3]["kwargs"]["bk_cloud_id"], 2)
