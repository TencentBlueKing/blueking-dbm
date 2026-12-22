# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Unit tests for dbmon_conf: bash snippet, YAML parsing/comparison rules, host consolidation,
on-demand dbconfig queries, error handling, and end-to-end evaluation.
"""
import json
import os
import subprocess
from contextlib import ExitStack
from unittest.mock import patch

import pytest
import yaml

from backend import env as _env
from backend.db_meta.enums import ClusterType
from backend.flow.plugins.components.collections.redis.conf_check.components import (
    CONFCHK_PATTERN,
    _build_host_map,
    _build_target_infos,
    _evaluate_and_report,
    _target_to_info,
)
from backend.flow.plugins.components.collections.redis.conf_check.dbmon_conf_checker import (
    DBMON_CTX_KEY,
    DbmonClusterContext,
    DbmonConfChecker,
)
from backend.flow.plugins.components.collections.redis.conf_check.dbmon_conf_parse import (
    DEFAULT_BASE_CONFIG,
    DEFAULT_FIELD_RULES,
    DbmonHostData,
    ExpectedServerItem,
    active_dbconfig_files,
    compare_dbmon_global,
    compare_dbmon_global_findings,
    compare_dbmon_servers,
    compare_dbmon_servers_findings,
    evaluate_runtime,
    evaluate_runtime_findings,
    merge_field_rules,
    needs_bkm_report,
    needs_orphan_domains,
    needs_server_shards,
    normalize_scalar,
    parse_dbmon_host_block,
    resolve_expected_dbmon_global,
    resolve_item_severity,
)
from backend.flow.plugins.components.collections.redis.conf_check.registry import CHECKER_REGISTRY
from backend.flow.plugins.components.collections.redis.conf_check.script_templates import (
    CONF_CHECK_SCRIPT_HEADER,
    build_dbmon_conf_check_snippet,
)
from backend.flow.plugins.components.collections.redis.conf_check.storage_conf_checker import StorageConfChecker

from .helpers import (
    ABNORMAL,
    COMPONENTS,
    HOST_TOOLS_AVAILABLE,
    NORMAL,
    SYSTEM_BASH,
    WARNING,
    decode_section,
    encode_section,
    make_fake_cluster,
    make_fake_storage,
)

_DBMON_CONF_MOD = "backend.flow.plugins.components.collections.redis.conf_check.dbmon_conf_checker"


def _dbmon_block(yaml_dict=None, yaml_text=None, proc_alive=1, proc_start_ts=200, conf_mtime=100, **overrides) -> dict:
    if yaml_text is None and yaml_dict is not None:
        yaml_text = yaml.safe_dump(yaml_dict)
    return {
        "conf_path": "/home/mysql/bk-dbmon/dbmon-config.yaml",
        "conf": encode_section(yaml_text) if yaml_text is not None else "",
        "conf_err": "",
        "proc_alive": proc_alive,
        "proc_start_ts": proc_start_ts,
        "conf_mtime": conf_mtime,
        **overrides,
    }


def _srv_entry(domain, ip, port, role, cluster_type=ClusterType.TendisRedisInstance.value, **extra):
    return {
        "cluster_domain": domain,
        "bk_biz_id": "100",
        "bk_cloud_id": 0,
        "cluster_name": domain.split(".")[0],
        "cluster_type": cluster_type,
        "meta_role": role,
        "server_ip": ip,
        "server_ports": [port] if isinstance(port, int) else port,
        "server_shards": {},
        "cache_backup_mode": "aof",
        **extra,
    }


@pytest.mark.skipif(not HOST_TOOLS_AVAILABLE, reason="bash/gzip/base64 required")
class TestDbmonConfBashSnippet:
    @staticmethod
    def _run(tmp_path, script: str):
        path = tmp_path / "dbmon_job.sh"
        path.write_text(script)
        proc = subprocess.run([SYSTEM_BASH, str(path)], cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
        output = proc.stdout + proc.stderr
        matches = [
            (m.group("checker"), int(m.group("port")), json.loads(m.group("body")))
            for m in CONFCHK_PATTERN.finditer(output)
        ]
        return output, matches

    @staticmethod
    def _write_ps(tmp_path, alive: bool = True, etimes: int = 120) -> str:
        stub = tmp_path / "ps"
        if alive:
            stub.write_text(
                "#!/bin/bash\n"
                'if [ "$1" = "aux" ]; then\n'
                '  echo "mysql 987654 0.1 0.1 1 1 ? Sl 10:00 0:01 ./bk-dbmon --config=dbmon-config.yaml"\n'
                'elif [ "$1" = "-p" ]; then echo "{}"; fi\n'.format(etimes)
            )
        else:
            stub.write_text("#!/bin/bash\nexit 0\n")
        stub.chmod(0o755)
        return str(stub)

    def test_strips_inline_and_multiline_tokens_and_emits_metadata(self, tmp_path):
        conf = tmp_path / "dbmon-config.yaml"
        conf.write_text(
            "redis_monitor:\n"
            "  bkmonitor_event_data_id: 542898\n"
            '  bkmonitor_event_token: "EVT_SECRET_123"\n'
            "  bkmonitor_metric_token: |\n"
            "    BLOCK_SECRET_1\n"
            "\n"
            "    BLOCK_SECRET_2\n"
            "  bkmonitor_metirc_token:\n"
            '    "NEXT_LINE_SECRET"\n'
            '  # bkmonitor_token: "COMMENT_SECRET"\n'
            '  cron: "@every 1m"\n'
            "redis_maxmemory_set:\n"
            "  enable: true\n"
        )
        os.utime(conf, (1700000200, 1700000200))
        script = CONF_CHECK_SCRIPT_HEADER + build_dbmon_conf_check_snippet(
            conf_path=str(conf), ps_bin=self._write_ps(tmp_path, alive=True)
        )
        output, matches = self._run(tmp_path, script)

        secrets = ("EVT_SECRET_123", "BLOCK_SECRET_1", "BLOCK_SECRET_2", "NEXT_LINE_SECRET", "COMMENT_SECRET")
        assert all(s not in output for s in secrets)
        assert len(matches) == 1
        checker, port, body = matches[0]
        assert (checker, port, body["conf_err"], body["proc_alive"], body["conf_mtime"]) == (
            "dbmon_conf",
            6677,
            "",
            1,
            1700000200,
        )
        assert body["proc_start_ts"] > 1000000000
        decoded = decode_section(body["conf"])
        assert all(s not in decoded for s in secrets)
        assert yaml.safe_load(decoded) == {
            "redis_monitor": {"bkmonitor_event_data_id": 542898, "cron": "@every 1m"},
            "redis_maxmemory_set": {"enable": True},
        }

    def test_missing_unreadable_and_single_emission_guard(self, tmp_path):
        _out, matches = self._run(
            tmp_path,
            CONF_CHECK_SCRIPT_HEADER
            + build_dbmon_conf_check_snippet(
                conf_path=str(tmp_path / "missing.yaml"), ps_bin=self._write_ps(tmp_path, alive=False)
            ),
        )
        assert (matches[0][2]["conf_err"], matches[0][2]["conf"], matches[0][2]["proc_alive"]) == (
            "conf_not_found",
            "",
            0,
        )

        conf = tmp_path / "dbmon-config.yaml"
        conf.write_text("report_left_day: 15\n")
        snippet = build_dbmon_conf_check_snippet(conf_path=str(conf), ps_bin=self._write_ps(tmp_path, alive=True))
        _out, dup = self._run(tmp_path, CONF_CHECK_SCRIPT_HEADER + snippet + '\n__dbm_dcc_collect "6677"\n')
        assert len(dup) == 1

        if not (hasattr(os, "geteuid") and os.geteuid() == 0):
            conf.chmod(0o000)
            try:
                _out, unreadable = self._run(tmp_path, CONF_CHECK_SCRIPT_HEADER + snippet)
            finally:
                conf.chmod(0o644)
            assert (unreadable[0][2]["conf_err"], unreadable[0][2]["proc_alive"]) == ("conf_unreadable", 1)


class TestDbmonConfParse:
    def test_parse_host_block_errors(self):
        parsed = parse_dbmon_host_block(_dbmon_block({"report_left_day": 15}, proc_start_ts=300, conf_mtime=200))
        assert (parsed.collection_error, parsed.conf_error, parsed.yaml_conf, parsed.proc_alive) == (
            "",
            "",
            {"report_left_day": 15},
            True,
        )
        assert parse_dbmon_host_block(None).collection_error == "no_host_data"
        assert parse_dbmon_host_block({"error": "job_failed"}).collection_error == "job_failed"
        assert parse_dbmon_host_block(_dbmon_block(None, conf_err="conf_not_found")).conf_error == "conf_not_found"
        assert parse_dbmon_host_block(_dbmon_block(None, conf="!!!bad!!!")).conf_error == "decode_failed"
        assert parse_dbmon_host_block(_dbmon_block(yaml_text=":\n  - [\ninvalid")).conf_error == "yaml_parse_failed"

    def test_global_compare_normalization_and_allow_absent(self):
        assert normalize_scalar(True) == "true" and normalize_scalar(" 2 ") == "2"
        assert normalize_scalar('[ { "k" : 1 } ]', "redis_keylife.bigkey_conf.keymod_spec") == '[{"k":1}]'
        assert DEFAULT_FIELD_RULES["redis_fullbackup.full_backup_tag"]["allow_absent"] == "REDIS_FULL"

        cfg = {"whitelist": ["redis_fullbackup", "redis_maxmemory_set"]}
        expected = resolve_expected_dbmon_global(
            {
                "fullbackup": {"old_file_left_day": "2", "tar_split": "true", "full_backup_tag": "REDIS_FULL"},
                "maxmemory_set": {"enable": "true"},
            },
            checker_config=cfg,
        )
        # Missing full_backup_tag matches built-in allow_absent default "REDIS_FULL"
        disk = {
            "redis_fullbackup": {"old_file_left_day": 2, "tar_split": True},
            "redis_maxmemory_set": {"enable": True},
        }
        assert compare_dbmon_global(expected, disk) == []
        # Drift + strict field_rules override
        assert compare_dbmon_global(
            expected,
            {**disk, "redis_maxmemory_set": {"enable": False}},
            field_rules={"redis_fullbackup.full_backup_tag": {"allow_absent": False}},
        ) == [
            "redis_fullbackup.full_backup_tag(expected=REDIS_FULL, disk=<absent>)",
            "redis_maxmemory_set.enable(expected=true, disk=false)",
        ]
        # Non-default expected value is not exempted when absent
        exp_custom = resolve_expected_dbmon_global(
            {"fullbackup": {"full_backup_tag": "REDIS_FULL_7D"}}, checker_config={"whitelist": ["redis_fullbackup"]}
        )
        assert compare_dbmon_global(exp_custom, {"redis_fullbackup": {}}) == [
            "redis_fullbackup.full_backup_tag(expected=REDIS_FULL_7D, disk=<absent>)"
        ]

    def test_whitelist_exclude_and_active_dbconfig_files(self):
        assert active_dbconfig_files() == {
            "fullbackup",
            "binlogbackup",
            "heartbeat",
            "monitor",
            "keymod",
            "maxmemory_set",
        }
        narrow = {"whitelist": ["redis_maxmemory_set", "servers.meta_role"]}
        assert active_dbconfig_files(narrow) == {"maxmemory_set"}
        assert not needs_bkm_report(narrow) and not needs_server_shards(narrow) and not needs_orphan_domains(narrow)
        assert active_dbconfig_files({"whitelist": ["servers.cache_backup_mode"]}) == {"fullbackup"}

        expected = resolve_expected_dbmon_global(
            {"keymod": {"cron": "0 8 * * *", "hotkey.top_count": "10"}},
            checker_config={
                "whitelist": ["redis_keylife"],
                "exclude": ["redis_keylife.cron", "redis_keylife.stat_dir"],
            },
        )
        assert "redis_keylife.cron" not in expected and expected["redis_keylife.hotkey_conf.top_count"] == "10"

    def test_runtime_liveness_and_restart_pending(self):
        dead = DbmonHostData(proc_alive=False, proc_start_ts=0, conf_mtime=1700000200)
        stale = DbmonHostData(proc_alive=True, proc_start_ts=1700000100, conf_mtime=1700000200)

        assert "not running" in evaluate_runtime(dead)[0]
        stale_msg = evaluate_runtime(stale)[0]
        assert "restart_pending" in stale_msg and "mtime(2023-11-15 06:16:40+08:00)" in stale_msg
        assert "start_time(2023-11-15 06:15:00+08:00)" in stale_msg
        assert evaluate_runtime(stale, {"exclude": ["runtime.restart_pending"]}) == []
        assert evaluate_runtime(dead, {"check_runtime": False}) == []

    def test_servers_comparison_orphans_and_ambiguous_ip(self):
        ctype = ClusterType.TendisTwemproxyRedisInstance.value
        expected = ExpectedServerItem(
            cluster_domain="cache1.test.db",
            bk_biz_id="100",
            bk_cloud_id=0,
            cluster_name="cache1",
            cluster_type=ctype,
            meta_role="redis_master",
            server_ip="1.1.1.1",
            server_ports=[30000, 30001],
            server_shards={"1.1.1.1:30000": "0-209999", "1.1.1.1:30001": "210000-419999"},
            cache_backup_mode="aof",
        )
        ok_entry = _srv_entry(
            "cache1.test.db",
            "1.1.1.1",
            [30001, 30000],
            "redis_master",
            cluster_type=ctype,
            server_shards={"1.1.1.1:30000": "0-209999", "1.1.1.1:30001": "210000-419999"},
        )
        assert compare_dbmon_servers({"servers": [ok_entry]}, expected, host_expected_domains={"cache1.test.db"}) == []

        drifted = {
            "servers": [
                {
                    **ok_entry,
                    "meta_role": "redis_slave",
                    "server_ports": [30000],
                    "server_shards": {"1.1.1.1:30000": "0-209999"},
                    "cache_backup_mode": "rdb",
                },
                {"cluster_domain": "orphan.test.db", "server_ip": "1.1.1.1", "server_ports": [30002]},
            ]
        }
        issues = compare_dbmon_servers(drifted, expected, host_expected_domains={"cache1.test.db"})
        assert "meta_role(expected=redis_master, disk=redis_slave)" in issues
        assert "server_ports(expected=[30000, 30001], disk=[30000])" in issues
        assert any(i.startswith("server_shards(") for i in issues)
        assert "cache_backup_mode(expected=aof, disk=rdb)" in issues
        assert "orphan_cluster_domains=['orphan.test.db']" in issues
        assert compare_dbmon_servers(drifted, expected, checker_config={"whitelist": ["servers.meta_role"]}) == [
            "meta_role(expected=redis_master, disk=redis_slave)"
        ]

        # Multiple rows sharing cluster_domain must not fall back to another host's row
        wrong_ip_rows = {
            "servers": [
                {**ok_entry, "server_ip": "2.2.2.2"},
                {**ok_entry, "server_ip": "3.3.3.3"},
            ]
        }
        assert compare_dbmon_servers(wrong_ip_rows, expected) == [
            "server_ip_mismatch(expected=1.1.1.1, disk=['2.2.2.2', '3.3.3.3'])"
        ]
        dup_ip_rows = {"servers": [ok_entry, ok_entry]}
        assert compare_dbmon_servers(dup_ip_rows, expected) == [
            "duplicate_cluster_domain=cache1.test.db(server_ip=1.1.1.1, count=2)"
        ]


class TestDbmonConfChecker:
    def test_collect_targets_and_single_host_consolidation(self):
        assert "dbmon_conf" in [c.name for c in CHECKER_REGISTRY]
        checker = DbmonConfChecker()
        assert set(checker.cluster_types) == set(StorageConfChecker().cluster_types)

        storages = [
            make_fake_storage("1.1.1.1", 30001, "redis_master"),
            make_fake_storage("1.1.1.1", 30000, "redis_master"),
            make_fake_storage("2.2.2.2", 30000, "redis_slave", status="unavailable"),
        ]
        targets = checker.collect_targets(make_fake_cluster(1, storages, domain="cache1.test.db"))
        assert [(t.ip, t.port, t.extra["server_ports"]) for t in targets] == [("1.1.1.1", 6677, [30000, 30001])]

        clusters = {
            cid: make_fake_cluster(
                cid, [make_fake_storage("1.1.1.1", 30000 + cid, "redis_master")], domain="r{}.test.db".format(cid)
            )
            for cid in (1, 2, 3)
        }
        with patch(COMPONENTS + "._load_batch_clusters", return_value=clusters):
            target_infos, _ = _build_target_infos([{"cluster_id": cid, "bk_cloud_id": 0} for cid in (1, 2, 3)])
        entry = _build_host_map(target_infos)[(0, "1.1.1.1")]
        assert "\n".join(entry["snippets"]).count('__dbm_dcc_collect "6677"') == 1
        assert sorted(ct["cluster_id"] for ct in entry["conf_targets"] if ct["checker"] == "dbmon_conf") == [1, 2, 3]

    def test_on_demand_queries_skipped_under_narrow_whitelist(self):
        c1 = make_fake_cluster(1, [make_fake_storage("1.1.1.1", 30000)], domain="c1.test.db")
        targets = DbmonConfChecker().collect_targets(c1)
        with ExitStack() as stack:
            stack.enter_context(patch(_DBMON_CONF_MOD + ".Cluster")).objects.filter.return_value = [c1]
            dbconf_api = stack.enter_context(
                patch(_DBMON_CONF_MOD + ".DBConfigApi.query_conf_item", return_value={"content": {"enable": "true"}})
            )
            sys_settings = stack.enter_context(patch(_DBMON_CONF_MOD + ".SystemSettings.get_setting_value"))
            shards_fn = stack.enter_context(patch(_DBMON_CONF_MOD + ".get_twemproxy_cluster_server_shards"))
            storage_model = stack.enter_context(patch(_DBMON_CONF_MOD + ".StorageInstance"))
            DbmonConfChecker().prepare_evaluation(
                targets, checker_config={"whitelist": ["redis_maxmemory_set", "servers.meta_role"]}
            )
        assert [c.kwargs["params"]["conf_file"] for c in dbconf_api.call_args_list] == ["maxmemory_set"]
        sys_settings.assert_not_called()
        shards_fn.assert_not_called()
        storage_model.objects.filter.assert_not_called()

    @patch(COMPONENTS + ".ingest_daily_cluster_rows")
    @patch(COMPONENTS + ".RedisReportWriter")
    def test_end_to_end_evaluate_and_report(self, writer_cls, _ingest):
        c1 = make_fake_cluster(
            1,
            [make_fake_storage("1.1.1.1", 30000, "redis_master"), make_fake_storage("2.2.2.2", 30000, "redis_slave")],
            domain="cache1.test.db",
        )
        c2 = make_fake_cluster(
            2,
            [make_fake_storage("1.1.1.1", 30001, "redis_master"), make_fake_storage("2.2.2.2", 30001, "redis_master")],
            domain="cache2.test.db",
        )
        checker = DbmonConfChecker()
        target_infos = [_target_to_info(c, checker, t) for c in (c1, c2) for t in checker.collect_targets(c)]

        dbconfigs = {
            "fullbackup": {"cache_backup_mode": "aof", "cron": "0 5 * * *"},
            "binlogbackup": {"cron": "@every 10m"},
            "heartbeat": {"cron": "@every 10s"},
            "monitor": {"cron": "@every 1m"},
            "keymod": {"cron": "0 8 * * *"},
            "maxmemory_set": {"enable": "true"},
        }
        base_yaml = {
            **DEFAULT_BASE_CONFIG,
            "agent_address": _env.MYSQL_CROND_AGENT_ADDRESS,
            "beat_path": _env.MYSQL_CROND_BEAT_PATH,
            "redis_fullbackup": {"cron": "0 5 * * *"},
            "redis_binlogbackup": {"cron": "@every 10m"},
            "redis_heartbeat": {"cron": "@every 10s"},
            "redis_monitor": {
                "cron": "@every 1m",
                "bkmonitor_event_data_id": 542898,
                "bkmonitor_metric_data_id": 542899,
            },
            "redis_keylife": {"stat_dir": "/data/dbbak/keylifecycle", "cron": "0 8 * * *"},
            "redis_maxmemory_set": {"enable": True},
        }
        host_conf_data = {
            ("dbmon_conf", "1.1.1.1", 6677): _dbmon_block(
                {
                    **base_yaml,
                    "servers": [
                        _srv_entry("cache1.test.db", "1.1.1.1", 30000, "redis_master"),
                        _srv_entry("cache2.test.db", "1.1.1.1", 30001, "redis_master"),
                        _srv_entry("sibling.test.db", "1.1.1.1", 30002, "redis_master"),
                    ],
                }
            ),
            ("dbmon_conf", "2.2.2.2", 6677): _dbmon_block(
                {
                    **base_yaml,
                    "servers": [
                        _srv_entry("cache1.test.db", "2.2.2.2", 30000, "redis_slave"),
                        _srv_entry("cache2.test.db", "2.2.2.2", 30001, "redis_slave"),
                    ],
                }
            ),
        }

        with ExitStack() as stack:
            stack.enter_context(patch(_DBMON_CONF_MOD + ".Cluster")).objects.filter.return_value = [c1, c2]
            stack.enter_context(
                patch(
                    _DBMON_CONF_MOD + ".DBConfigApi.query_conf_item",
                    side_effect=lambda params: {"content": dict(dbconfigs[params["conf_file"]])},
                )
            )
            stack.enter_context(
                patch(
                    _DBMON_CONF_MOD + ".SystemSettings.get_setting_value",
                    return_value={"event": {"data_id": 542898}, "metric": {"data_id": 542899}},
                )
            )
            stack.enter_context(
                patch(_DBMON_CONF_MOD + ".StorageInstance")
            ).objects.filter.return_value.values_list.return_value = [
                (0, "1.1.1.1", "cache1.test.db"),
                (0, "1.1.1.1", "cache2.test.db"),
                (0, "1.1.1.1", "sibling.test.db"),
                (0, "2.2.2.2", "cache1.test.db"),
                (0, "2.2.2.2", "cache2.test.db"),
            ]
            stack.enter_context(
                patch(_DBMON_CONF_MOD + ".ProxyInstance")
            ).objects.filter.return_value.values_list.return_value = []
            ok, abnormal = _evaluate_and_report([], host_conf_data, "system", target_infos=target_infos)

        assert (ok, abnormal) == (1, 1)
        assert all(DBMON_CTX_KEY not in info["extra"] for info in target_infos)
        by_cluster = {row["cluster_id"]: row for row in writer_cls.return_value.write_redis_reports.call_args.args[0]}
        assert (by_cluster[1]["state"], by_cluster[1]["instance"]) == (NORMAL, "all")
        assert (by_cluster[2]["state"], by_cluster[2]["instance"]) == (ABNORMAL, "2.2.2.2:6677")
        assert "[servers] meta_role(expected=redis_master, disk=redis_slave)" in by_cluster[2]["msg"]

    @patch(COMPONENTS + ".ingest_daily_cluster_rows")
    @patch(COMPONENTS + ".RedisReportWriter")
    def test_error_paths_collect_orphan_query_and_prepare_failure(self, writer_cls, _ingest):
        checker = DbmonConfChecker()
        c1 = make_fake_cluster(1, [make_fake_storage("1.1.1.1", 30000, "redis_master")], domain="c1.test.db")
        t1 = checker.collect_targets(c1)[0]

        # 1. Host collection / conf_not_found + dead proc
        assert checker.evaluate(t1, None, {"error": "no_confchk_output"})[0].state == ABNORMAL
        res_missing = checker.evaluate(t1, None, _dbmon_block(None, conf_err="conf_not_found", proc_alive=0))[0]
        assert res_missing.state == ABNORMAL and "[collect] conf=conf_not_found" in res_missing.msg

        # 2. _load_host_expected_domains failure emits [servers] finding instead of silently skipping orphan check
        with ExitStack() as stack:
            stack.enter_context(patch(_DBMON_CONF_MOD + ".Cluster")).objects.filter.return_value = [c1]
            stack.enter_context(
                patch(_DBMON_CONF_MOD + "._load_host_expected_domains", side_effect=RuntimeError("meta down"))
            )
            checker.prepare_evaluation([t1], checker_config={"whitelist": ["servers.orphan"]})
        res_orphan_err = checker.evaluate(
            t1,
            None,
            _dbmon_block({"servers": [_srv_entry("c1.test.db", "1.1.1.1", 30000, "redis_master")]}),
            checker_config={"whitelist": ["servers.orphan"]},
        )[0]
        assert res_orphan_err.state == ABNORMAL and "meta down" in res_orphan_err.msg

        # 3. Batch prepare_evaluation exception under narrow whitelist must not report NORMAL
        target_infos = [_target_to_info(c1, checker, checker.collect_targets(c1)[0])]
        block = _dbmon_block({"servers": [_srv_entry("c1.test.db", "1.1.1.1", 30000, "redis_master")]})
        with patch(_DBMON_CONF_MOD + ".Cluster") as cluster_model:
            cluster_model.objects.filter.side_effect = RuntimeError("db down")
            ok, abnormal = _evaluate_and_report(
                [],
                {("dbmon_conf", "1.1.1.1", 6677): block},
                "system",
                target_infos=target_infos,
                checker_customized={"dbmon_conf": {"whitelist": ["servers.meta_role"]}},
            )
        assert (ok, abnormal) == (0, 1)
        assert (
            "prepare_evaluation_failed[dbmon_conf]"
            in writer_cls.return_value.write_redis_reports.call_args.args[0][0]["msg"]
        )


class TestDbmonSeverityParse:
    def test_resolve_item_severity_precedence(self):
        rules = merge_field_rules(
            {
                "redis_keylife": {"severity": "warning"},
                "redis_keylife.bigkey_conf.enable": {"severity": "abnormal"},
                "servers.orphan_domains": {"severity": "warn"},
            }
        )
        assert resolve_item_severity("redis_keylife.cron", rules) == WARNING
        assert resolve_item_severity("redis_keylife.hotkey_conf.enable", rules) == WARNING
        assert resolve_item_severity("redis_keylife.bigkey_conf.enable", rules) == ABNORMAL
        assert resolve_item_severity("servers.orphan", rules) == WARNING
        assert resolve_item_severity("redis_fullbackup.cron", rules) == ABNORMAL

    def test_findings_carry_severities_and_structural_errors_stay_abnormal(self):
        stale = DbmonHostData(proc_alive=True, proc_start_ts=1700000000, conf_mtime=1700000100)
        assert (
            evaluate_runtime_findings(stale, {"field_rules": {"runtime.restart_pending": {"severity": "warn"}}})[0][0]
            == WARNING
        )

        global_findings = compare_dbmon_global_findings(
            {"redis_keylife.cron": "0 8 * * *", "redis_keylife.bigkey_conf.enable": "true"},
            {"redis_keylife": {"cron": "0 9 * * *", "bigkey_conf": {"enable": False}}},
            field_rules={
                "redis_keylife": {"severity": "warning"},
                "redis_keylife.bigkey_conf.enable": {"severity": "abnormal"},
            },
        )
        assert [sev for sev, _msg in global_findings] == [ABNORMAL, WARNING]

        expected = ExpectedServerItem(
            cluster_domain="cache1.test.db",
            bk_biz_id="100",
            bk_cloud_id=0,
            cluster_name="cache1",
            cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
            meta_role="redis_master",
            server_ip="1.1.1.1",
            server_ports=[30000],
        )
        # Structural error stays ABNORMAL even when servers section is configured as warning
        missing_res = compare_dbmon_servers_findings(
            {"servers": []},
            expected,
            checker_config={"field_rules": {"servers": {"severity": "warning"}}},
        )
        assert missing_res == [(ABNORMAL, "missing_cluster_domain=cache1.test.db")]

    def test_checker_evaluate_warning_and_mixed_escalation(self):
        checker = DbmonConfChecker()
        c1 = make_fake_cluster(1, [make_fake_storage("1.1.1.1", 30000, "redis_master")], domain="c1.test.db")
        t1 = checker.collect_targets(c1)[0]
        t1.extra[DBMON_CTX_KEY] = DbmonClusterContext(
            cluster_id=1,
            cluster_domain="c1.test.db",
            cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
            bk_biz_id=100,
            bk_cloud_id=0,
            cluster_name="c1",
            dbconfigs={"keymod": {"cron": "0 8 * * *", "bigkey.enable": "true"}},
        )

        # 1. Global field warning only
        res_global_warn = checker.evaluate(
            t1,
            None,
            _dbmon_block({"redis_keylife": {"cron": "0 9 * * *", "bigkey_conf": {"enable": True}}}),
            checker_config={
                "whitelist": ["redis_keylife.cron", "redis_keylife.bigkey_conf.enable"],
                "check_runtime": False,
                "check_servers": False,
                "field_rules": {"redis_keylife.cron": {"severity": "warning"}},
            },
        )[0]
        assert res_global_warn.state == WARNING
        assert "bk-dbmon配置预警" in res_global_warn.msg and "redis_keylife.cron" in res_global_warn.msg

        # 2. Runtime restart_pending warning only
        res_rt_warn = checker.evaluate(
            t1,
            None,
            _dbmon_block({}, proc_alive=1, proc_start_ts=1700000000, conf_mtime=1700000100),
            checker_config={
                "whitelist": ["runtime.restart_pending"],
                "check_servers": False,
                "field_rules": {"runtime.restart_pending": {"severity": "warn"}},
            },
        )[0]
        assert res_rt_warn.state == WARNING
        assert "bk-dbmon配置预警" in res_rt_warn.msg and "[runtime]" in res_rt_warn.msg

        # 3. Section-level warning with child abnormal override
        section_cfg = {
            "whitelist": ["redis_keylife.cron", "redis_keylife.bigkey_conf.enable"],
            "check_runtime": False,
            "check_servers": False,
            "field_rules": {
                "redis_keylife": {"severity": "warning"},
                "redis_keylife.bigkey_conf.enable": {"severity": "abnormal"},
            },
        }
        res_section_warn = checker.evaluate(
            t1,
            None,
            _dbmon_block({"redis_keylife": {"cron": "0 9 * * *", "bigkey_conf": {"enable": True}}}),
            checker_config=section_cfg,
        )[0]
        assert res_section_warn.state == WARNING

        res_child_abn = checker.evaluate(
            t1,
            None,
            _dbmon_block({"redis_keylife": {"cron": "0 9 * * *", "bigkey_conf": {"enable": False}}}),
            checker_config=section_cfg,
        )[0]
        assert res_child_abn.state == ABNORMAL
        assert "[conf] redis_keylife.bigkey_conf.enable" in res_child_abn.msg
        assert "[warn][conf] redis_keylife.cron" in res_child_abn.msg

        # 4. Mixed runtime warning + servers abnormal -> single ABNORMAL row
        res_mixed = checker.evaluate(
            t1,
            None,
            _dbmon_block(
                {"servers": [_srv_entry("c1.test.db", "1.1.1.1", 30000, "redis_slave")]},
                proc_alive=1,
                proc_start_ts=1700000000,
                conf_mtime=1700000100,
            ),
            checker_config={
                "whitelist": ["runtime.restart_pending", "servers.meta_role"],
                "field_rules": {"runtime.restart_pending": {"severity": "warn"}},
            },
        )[0]
        assert res_mixed.state == ABNORMAL
        assert "[warn][runtime]" in res_mixed.msg and "[servers] meta_role" in res_mixed.msg
