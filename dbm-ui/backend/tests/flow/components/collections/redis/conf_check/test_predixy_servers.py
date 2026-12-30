# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Unit tests for PredixyServersChecker and <CONFCHK> snippet/tag helpers.
"""
import subprocess
from types import SimpleNamespace

import pytest

from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.flow.plugins.components.collections.redis.conf_check.base import CheckTarget
from backend.flow.plugins.components.collections.redis.conf_check.components import CONFCHK_PATTERN
from backend.flow.plugins.components.collections.redis.conf_check.predixy_servers_checker import PredixyServersChecker
from backend.flow.plugins.components.collections.redis.conf_check.script_templates import (
    CONF_CHECK_SCRIPT_HEADER,
    build_predixy_conf_check_snippet,
)

from .helpers import ABNORMAL, NORMAL


def _proxy_target(meta_servers=None) -> CheckTarget:
    return CheckTarget(
        cluster_id=1,
        bk_cloud_id=0,
        ip="1.1.1.9",
        port=50000,
        extra={"meta_servers": meta_servers or ["1.1.1.1:30000", "2.2.2.2:30000"]},
    )


def _predixy_info_servers(entries) -> str:
    """Render a predixy `INFO Servers` reply. entries: [(server, current_is_fail), ...]."""
    blocks = [
        "Server:{}\nRole:master\nGroup:g1\nCurrentIsFail:{}\nConnections:1".format(server, current_is_fail)
        for server, current_is_fail in entries
    ]
    return "# Servers\n" + "\n\n".join(blocks) + "\n\n"


class TestPredixyServersChecker:
    def setup_method(self):
        self.checker = PredixyServersChecker()

    def test_healthy_no_fail_no_drift(self):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0), ("2.2.2.2:30000", 0)])
        results = self.checker.evaluate(_proxy_target(), drs, {"servers": ["1.1.1.1:30000", "2.2.2.2:30000"]})
        assert [(r.state,) for r in results] == [(NORMAL,)]

    @pytest.mark.parametrize(
        "conf_servers,expected_tag",
        [
            (["1.1.1.1:30000"], "failed_in_memory"),
            (["1.1.1.1:30000", "2.2.2.2:30000"], "failed_in_conf"),
        ],
    )
    def test_current_is_fail_flagged(self, conf_servers, expected_tag):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0), ("2.2.2.2:30000", 1)])
        results = self.checker.evaluate(_proxy_target(), drs, {"servers": conf_servers})
        assert len(results) == 1
        assert results[0].state == ABNORMAL
        assert expected_tag in results[0].msg
        assert "2.2.2.2:30000" in results[0].msg

    def test_conf_drift_detected(self):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0), ("2.2.2.2:30000", 0)])
        results = self.checker.evaluate(_proxy_target(), drs, {"servers": ["1.1.1.1:30000", "3.3.3.3:30000"]})
        assert results[0].state == ABNORMAL
        assert "servers_mismatch" in results[0].msg
        assert "2.2.2.2:30000" in results[0].msg
        assert "3.3.3.3:30000" in results[0].msg

    @pytest.mark.parametrize(
        "drs_entries,conf_servers,meta_servers,expected_tag,expected_server",
        [
            (
                [("1.1.1.1:30000", 0)],
                ["1.1.1.1:30000"],
                ["1.1.1.1:30000", "2.2.2.2:30000"],
                "only_in_meta",
                "2.2.2.2:30000",
            ),
            (
                [("1.1.1.1:30000", 0), ("3.3.3.3:30000", 0)],
                ["1.1.1.1:30000", "3.3.3.3:30000"],
                ["1.1.1.1:30000"],
                "not_in_meta",
                "3.3.3.3:30000",
            ),
        ],
    )
    def test_meta_drift_detected(self, drs_entries, conf_servers, meta_servers, expected_tag, expected_server):
        drs = _predixy_info_servers(drs_entries)
        results = self.checker.evaluate(_proxy_target(meta_servers=meta_servers), drs, {"servers": conf_servers})
        assert results[0].state == ABNORMAL
        assert expected_tag in results[0].msg
        assert expected_server in results[0].msg

    @pytest.mark.parametrize(
        "drs_output,drs_error,expected_substr",
        [
            (None, None, "查询失败"),
            (None, "drs_rpc_error: connection refused", "drs_rpc_error: connection refused"),
            ("# Servers\n\n", None, "empty_drs_snapshot"),
        ],
    )
    def test_drs_errors_and_empty_snapshot(self, drs_output, drs_error, expected_substr):
        results = self.checker.evaluate(
            _proxy_target(), drs_output, {"servers": ["1.1.1.1:30000"]}, drs_error=drs_error
        )
        assert results[0].state == ABNORMAL
        assert expected_substr in results[0].msg

    def test_host_collection_error_vs_conf_not_found(self):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0)])
        for err, expected in (
            ("job_failed", "主机配置采集失败"),
            ("bad_json", "主机配置采集失败"),
            ("conf_not_found", "predixy.conf"),
        ):
            res = self.checker.evaluate(_proxy_target(), drs, {"error": err})
            assert res[0].state == ABNORMAL
            assert expected in res[0].msg and err in res[0].msg

    def test_question_ip_in_memory_flagged_by_default(self):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0), ("?:30000", 0)])
        results = self.checker.evaluate(_proxy_target(), drs, {"servers": ["1.1.1.1:30000"]})
        assert results[0].state == ABNORMAL
        assert "?:30000" in results[0].msg

    @pytest.mark.parametrize("is_fail", [0, 1])
    def test_question_ip_in_memory_ignored_when_configured(self, is_fail):
        drs = _predixy_info_servers([("1.1.1.1:30000", 0), ("?:30000", is_fail)])
        results = self.checker.evaluate(
            _proxy_target(meta_servers=["1.1.1.1:30000"]),
            drs,
            {"servers": ["1.1.1.1:30000"]},
            checker_config={"ignore_question_ip_in_memory": True},
        )
        assert results[0].state == NORMAL
        assert "failed_in_memory=['" not in results[0].msg

    @pytest.mark.parametrize(
        "cluster_type,expected_meta",
        [
            (ClusterType.TendisPredixyTendisplusInstance.value, ["1.1.1.1:30000"]),
            (ClusterType.TendisPredixyTendisplusCluster.value, ["1.1.1.1:30000", "2.2.2.2:30000"]),
        ],
    )
    def test_collect_targets_meta_servers_by_cluster_type(self, cluster_type, expected_meta):
        storages = [
            SimpleNamespace(
                machine=SimpleNamespace(ip="1.1.1.1"),
                port=30000,
                status=InstanceStatus.RUNNING,
                instance_role=InstanceRole.REDIS_MASTER.value,
            ),
            SimpleNamespace(
                machine=SimpleNamespace(ip="2.2.2.2"),
                port=30000,
                status=InstanceStatus.RUNNING,
                instance_role=InstanceRole.REDIS_SLAVE.value,
            ),
        ]
        proxies = [SimpleNamespace(machine=SimpleNamespace(ip="1.1.1.9"), port=50000, status=InstanceStatus.RUNNING)]
        cluster = SimpleNamespace(
            id=1,
            bk_cloud_id=0,
            cluster_type=cluster_type,
            _prefetched_objects_cache={"storageinstance_set": True, "proxyinstance_set": True},
            storageinstance_set=SimpleNamespace(all=lambda: storages),
            proxyinstance_set=SimpleNamespace(all=lambda: proxies),
        )
        targets = self.checker.collect_targets(cluster)
        assert len(targets) == 1
        assert targets[0].extra["meta_servers"] == expected_meta


class TestPredixyAndConfchkSnippet:
    def test_predixy_snippet_embeds_numeric_ports_only(self):
        snippet = build_predixy_conf_check_snippet([50000, "50001", "bad"])
        assert "__dbm_predixy_conf_servers" in snippet
        assert '__dbm_predixy_conf_servers "50000"' in snippet
        assert '__dbm_predixy_conf_servers "50001"' in snippet
        assert "bad" not in snippet

    def test_confchk_pattern_parses_blocks(self):
        log = (
            "some preamble\n"
            '<CONFCHK checker="predixy_servers" port="50000">{"servers": ["1.1.1.1:30000"]}</CONFCHK>\n'
            "noise\n"
            '<CONFCHK checker="predixy_servers" port="50001">{"error": "conf_not_found"}</CONFCHK>\n'
        )
        matches = list(CONFCHK_PATTERN.finditer(log))
        assert len(matches) == 2
        assert (matches[0].group("checker"), matches[0].group("port")) == ("predixy_servers", "50000")
        assert matches[1].group("body") == '{"error": "conf_not_found"}'

    def test_predixy_snippet_reads_masters_and_skips_comments(self, tmp_path):
        conf_dir = tmp_path / "predixy" / "50000"
        conf_dir.mkdir(parents=True)
        (conf_dir / "predixy.conf").write_text(
            "StandaloneServerPool {\n"
            "Masters {\n"
            "  + 1.1.1.1:30000 0-100 # old 3.3.3.3:30000 }\n"
            "  # + 2.2.2.2:30000 101-200\n"
            "  + 4.4.4.4:30000 101-200\n"
            "}\n"
            "}\n"
        )
        script = CONF_CHECK_SCRIPT_HEADER + f"REDIS_DATA_DIR={tmp_path}\n" + build_predixy_conf_check_snippet([50000])
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        matches = list(CONFCHK_PATTERN.finditer(proc.stdout))
        assert len(matches) == 1
        assert matches[0].group("body") == '{"servers": ["1.1.1.1:30000","4.4.4.4:30000"]}'
