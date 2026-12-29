# -*- coding: utf-8 -*-
from unittest import TestCase

from backend.flow.utils.mysql.dts.precheck.base import CheckContext, CheckLevel, get_item, run_item
from backend.flow.utils.mysql.dts.precheck.collector import PrecheckCollectError
from backend.flow.utils.mysql.dts.precheck.items import binlog
from backend.flow.utils.mysql.dts.precheck.scope import SyncScope


class _Collector:
    def __init__(self, variables, version="5.7.44"):
        self.variables = {key.lower(): str(value) for key, value in variables.items()}
        self.version = version
        self.requested = []

    def mysql_version(self):
        if not self.version:
            raise PrecheckCollectError("版本采集失败")
        return self.version

    def global_variables(self, names):
        self.requested = names
        return {name: self.variables[name] for name in names if name in self.variables}


class BinlogTest(TestCase):
    def test_old_source_skips_only_row_image_without_querying_it(self):
        for version in ("5.5.62", "5.5.60-tmysql-2.1.5-log", "5.6.0", "5.6.1-log"):
            with self.subTest(version=version):
                source = _Collector({"log_bin": "ON", "binlog_format": "ROW", "server_id": 1}, version)
                logs = []
                ctx = CheckContext(
                    source=source, target=_Collector({}, "8.0.32"), scope=SyncScope(), log_info=logs.append
                )
                results = {result.code: result for result in binlog.run(ctx)}
                self.assertCountEqual(source.requested, ["log_bin", "binlog_format", "server_id"])
                self.assertTrue(all(result.ok for result in results.values()))
                self.assertTrue(results["binlog.binlog_row_image"].details["skipped"])
                self.assertIn(version, logs[0])
                self.assertNotIn("binlog_row_image", logs[0])

    def test_55_still_requires_row_logging_and_server_id(self):
        source = _Collector({"log_bin": "OFF", "binlog_format": "STATEMENT", "server_id": 0}, "5.5.62")
        results = binlog.run(CheckContext(source=source, target=_Collector({}), scope=SyncScope()))
        self.assertCountEqual(
            [result.code for result in results if not result.ok],
            ["binlog.log_bin", "binlog.binlog_format", "binlog.server_id"],
        )

    def test_row_image_required_unless_source_is_known_legacy_version(self):
        for version in ("5.6", "5.6.2", "5.6.51-log", "5.7.44", "8.0.34", "unknown", "5.5.5-10.6.0-MariaDB"):
            for image in (None, "", "MINIMAL", "NOBLOB", "FULL"):
                with self.subTest(version=version, image=image):
                    variables = {"log_bin": "ON", "binlog_format": "ROW", "server_id": 1}
                    if image is not None:
                        variables["binlog_row_image"] = image
                    source = _Collector(variables, version)
                    ctx = CheckContext(source=source, target=_Collector({}, "5.5.62"), scope=SyncScope())
                    results = {result.code: result for result in binlog.run(ctx)}
                    self.assertIn("binlog_row_image", source.requested)
                    result = results["binlog.binlog_row_image"]
                    self.assertEqual(result.ok, image == "FULL")
                    self.assertEqual(result.level, CheckLevel.FAIL)

    def test_version_collection_failure_is_not_a_skip(self):
        ctx = CheckContext(source=_Collector({}, ""), target=_Collector({}), scope=SyncScope())
        result = run_item(get_item("binlog"), ctx)[0]
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "binlog.collect_error")

    def test_all_rules_pass(self):
        source = _Collector(
            {
                "log_bin": "ON",
                "binlog_format": "ROW",
                "binlog_row_image": "FULL",
                "server_id": "100",
            }
        )
        results = binlog.run(CheckContext(source=source, target=_Collector({}), scope=SyncScope()))
        self.assertTrue(all(result.ok for result in results))

    def test_bad_values_fail(self):
        source = _Collector(
            {
                "log_bin": "OFF",
                "binlog_format": "STATEMENT",
                "binlog_row_image": "MINIMAL",
                "server_id": "0",
            }
        )
        results = {
            result.code: result
            for result in binlog.run(CheckContext(source=source, target=_Collector({}), scope=SyncScope()))
        }
        self.assertFalse(results["binlog.log_bin"].ok)
        self.assertFalse(results["binlog.binlog_format"].ok)
        self.assertFalse(results["binlog.binlog_row_image"].ok)
        self.assertFalse(results["binlog.server_id"].ok)
