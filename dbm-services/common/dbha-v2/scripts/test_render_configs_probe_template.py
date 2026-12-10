# MIT License
#
# Copyright (c) 2023 腾讯蓝鲸
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Unit tests for merged probe.yaml template rendering and shard rejection."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_configs import (  # noqa: E402
    _PLACEHOLDER_RE,
    _PROBE_REDIS_END_MARKER,
    _PROBE_REDIS_START_MARKER,
    find_missing_placeholders,
    load_rc,
)

_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLE_RC = _ROOT / "etc" / "dbha-v2.probe.rc.example"
_SERVER_EXAMPLE_RC = _ROOT / "etc" / "dbha-v2.server.rc.example"
_TEMPLATE_DIR = _ROOT / "etc" / "templates"
_PROBE_SCRIPT_DEFAULTS = {
    "PROBE_REPORTER_LOCAL_SOCKET_PORT",
    "PROBE_ADMIN_ENDPOINTS",
    "PROBE_ADMIN_BK_CLOUD_ID",
    "PROBE_ADMIN_LOCAL_IP",
    "PROBE_ADMIN_SYNC_INTERVAL",
    "PROBE_HEALTH_DISK_WRITE_DIRS",
    "PROBE_COLLECT_TASK_GOROUTINES",
    "PROBE_COLLECT_HOST_METRIC_INTERVAL",
    "PROBE_MYSQL_HEARTBEAT_INTERVAL",
    "PROBE_MYSQL_REPL_DELAY_INTERVAL",
    "PROBE_MYSQL_TIMEOUT",
    "PROBE_MYSQL_EP_CLUSTER_ID",
    "PROBE_MYSQL_EP_USER",
    "PROBE_MYSQL_EP_PASSWORD",
    "PROBE_REDIS_EP_INSTANCE_ROLE",
    "PROBE_REDIS_EP_CLUSTER_ID",
    "PROBE_REDIS_EP_USER",
    "PROBE_REDIS_EP_PASSWORD",
    "PROBE_MYSQL_PROXY_ADMIN_USER",
    "PROBE_MYSQL_PROXY_ADMIN_PASSWORD",
    "PROBE_MYSQL_PROXY_ADMIN_INTERVAL",
    "PROBE_MYSQL_PROXY_ADMIN_HEARTBEAT_INTERVAL",
    "PROBE_MYSQL_PROXY_ADMIN_REPL_DELAY_INTERVAL",
    "PROBE_MYSQL_PROXY_ADMIN_TIMEOUT",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PROTO",
    "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_TYPE",
    "PROBE_MYSQL_PROXY_ADMIN_EP_MACHINE_TYPE",
    "PROBE_MYSQL_PROXY_ADMIN_EP_INSTANCE_ROLE",
    "PROBE_MYSQL_PROXY_ADMIN_EP_ACCESS_LAYER",
    "PROBE_MYSQL_PROXY_ADMIN_EP_IP",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PORTS",
    "PROBE_MYSQL_PROXY_ADMIN_EP_ADMIN_PORTS",
    "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_ID",
    "PROBE_MYSQL_PROXY_ADMIN_EP_USER",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PASSWORD",
}


class TestProbeTemplateRender(unittest.TestCase):
    def test_example_rc_renders_mysql_and_redis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rendered, raw = self._render(_EXAMPLE_RC, Path(tmp))

        self.assertNotIn(_PROBE_REDIS_START_MARKER, raw)
        self.assertNotIn(_PROBE_REDIS_END_MARKER, raw)
        self.assertNotIn("PROBE_MYSQL_SHARD_BLOCK", raw)
        self.assertNotIn("PROBE_REDIS_SHARD_BLOCK", raw)

        self.assertEqual(rendered["collect"]["collectTaskGoroutines"], 8)
        self.assertEqual(rendered["collect"]["hostMetricInterval"], "10s")

        client = rendered["client"]
        self.assertEqual(client["pingTime"], "5s")
        self.assertEqual(client["pingTimeout"], "10s")
        self.assertEqual(client["maxReceiveMessageSize"], 10485760)
        self.assertEqual(client["maxSendMessageSize"], 10485760)
        self.assertNotIn("receiverReconnectInterval", client)
        self.assertNotIn("receiverMaxReconnectAttempts", client)

        mysql = rendered["harvester"]["mysql"]
        self.assertEqual(mysql["user"], "root")
        self.assertEqual(mysql["password"], "root")
        self.assertEqual(mysql["interval"], "20s")
        self.assertEqual(mysql["heartbeatInterval"], "3s")
        self.assertEqual(mysql["replDelayInterval"], "20s")
        self.assertEqual(mysql["timeout"], "10s")
        mysql_ep = mysql["endpoints"][0]
        self.assertEqual(mysql_ep["proto"], "tcp")
        self.assertEqual(mysql_ep["ip"], "127.0.0.1")
        self.assertEqual(mysql_ep["ports"], ["1000-2000", 20003])
        self.assertEqual(mysql_ep["adminPorts"], [])
        self.assertEqual(mysql_ep["clusterID"], 0)
        self.assertEqual(mysql_ep["user"], "")
        self.assertEqual(mysql_ep["password"], "")

        proxy = rendered["harvester"]["mysqlProxyAdmin"]
        self.assertEqual(proxy["user"], "")
        self.assertEqual(proxy["password"], "")
        self.assertEqual(proxy["interval"], "20s")
        self.assertEqual(proxy["heartbeatInterval"], "3s")
        self.assertEqual(proxy["replDelayInterval"], "20s")
        self.assertEqual(proxy["timeout"], "5s")
        proxy_ep = proxy["endpoints"][0]
        self.assertEqual(proxy_ep["ip"], "127.0.0.1")
        self.assertEqual(proxy_ep["clusterID"], 0)
        self.assertEqual(proxy_ep["user"], "")
        self.assertEqual(proxy_ep["password"], "")
        self.assertEqual(proxy_ep["ports"], [])
        self.assertEqual(proxy_ep["adminPorts"], [])

        redis = rendered["harvester"]["redis"]
        self.assertEqual(redis["interval"], "20s")
        self.assertEqual(redis["timeout"], "5s")
        self.assertNotIn("password", redis)
        self.assertNotIn("user", redis)
        redis_ep = redis["endpoints"][0]
        self.assertEqual(redis_ep["proto"], "tcp")
        self.assertEqual(redis_ep["ip"], "127.0.0.1")
        self.assertEqual(redis_ep["instanceRole"], "")
        self.assertEqual(redis_ep["clusterID"], 0)
        self.assertEqual(redis_ep["user"], "")
        self.assertEqual(redis_ep["password"], "")
        self.assertEqual(redis_ep["ports"], [6379, "10000-12000"])
        self.assertNotIn("adminPorts", redis_ep)

    def test_empty_proto_and_ip_render_as_empty_strings(self) -> None:
        overrides = {
            "PROBE_MYSQL_EP_PROTO": '""',
            "PROBE_MYSQL_EP_IP": '""',
            "PROBE_REDIS_EP_PROTO": '""',
            "PROBE_REDIS_EP_IP": '""',
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = self._write_modified_rc(tmp_path / "probe.rc", overrides=overrides)
            rendered, _ = self._render(rc, tmp_path / "out")

        mysql_ep = rendered["harvester"]["mysql"]["endpoints"][0]
        redis_ep = rendered["harvester"]["redis"]["endpoints"][0]
        self.assertEqual(mysql_ep["proto"], "")
        self.assertEqual(mysql_ep["ip"], "")
        self.assertEqual(redis_ep["proto"], "")
        self.assertEqual(redis_ep["ip"], "")

    def test_redis_disabled_omits_redis_and_skips_redis_placeholders(self) -> None:
        for flag in ("0", "false", "FALSE", "no", "off"):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                drop = {
                    key for key in load_rc(_EXAMPLE_RC)
                    if key.startswith("PROBE_REDIS_") and key != "PROBE_REDIS_SHARD_ENABLED"
                }
                rc = self._write_modified_rc(
                    tmp_path / "probe.rc",
                    overrides={"PROBE_REDIS_SHARD_ENABLED": flag},
                    drop_keys=drop,
                )
                rendered, raw = self._render(rc, tmp_path / "out")
                self.assertIn("mysql", rendered["harvester"])
                self.assertIn("mysqlProxyAdmin", rendered["harvester"])
                self.assertNotIn("redis", rendered["harvester"])
                self.assertNotIn(_PROBE_REDIS_START_MARKER, raw)
                self.assertNotIn(_PROBE_REDIS_END_MARKER, raw)
                self.assertNotIn("\n\n\n", raw)

    def test_redis_enabled_aliases_keep_redis_section(self) -> None:
        for flag in ("1", "true", "TRUE", "yes", "on"):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                rc = self._write_modified_rc(
                    tmp_path / "probe.rc",
                    overrides={"PROBE_REDIS_SHARD_ENABLED": flag},
                )
                rendered, _ = self._render(rc, tmp_path / "out")
                self.assertIn("redis", rendered["harvester"])

    def test_invalid_redis_shard_enabled_fails_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = self._write_modified_rc(
                tmp_path / "probe.rc",
                overrides={"PROBE_REDIS_SHARD_ENABLED": "banana"},
            )
            out_dir = tmp_path / "out"
            proc = self._run_render(rc, out_dir)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("invalid rc value for PROBE_REDIS_SHARD_ENABLED", proc.stderr)
            self.assertIn("banana", proc.stderr)
            self.assertEqual(self._written_yamls(out_dir), [])

    def test_blank_redis_placeholder_is_ignored_when_redis_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = self._write_modified_rc(
                tmp_path / "probe.rc",
                overrides={
                    "PROBE_REDIS_SHARD_ENABLED": "0",
                    "PROBE_REDIS_INTERVAL": '""',
                    "PROBE_REDIS_TIMEOUT": "",
                    "PROBE_REDIS_EP_PORTS": "",
                },
            )
            rendered, _ = self._render(rc, tmp_path / "out")
            self.assertNotIn("redis", rendered["harvester"])

    def test_missing_redis_shard_enabled_fails_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = self._write_modified_rc(
                tmp_path / "probe.rc",
                drop_keys={"PROBE_REDIS_SHARD_ENABLED"},
            )
            out_dir = tmp_path / "out"
            proc = self._run_render(rc, out_dir)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("PROBE_REDIS_SHARD_ENABLED", proc.stderr)
            self.assertEqual(self._written_yamls(out_dir), [])

    def test_omitted_harvest_fields_use_script_defaults(self) -> None:
        drop = {
            "PROBE_COLLECT_TASK_GOROUTINES",
            "PROBE_COLLECT_HOST_METRIC_INTERVAL",
            "PROBE_MYSQL_HEARTBEAT_INTERVAL",
            "PROBE_MYSQL_REPL_DELAY_INTERVAL",
            "PROBE_MYSQL_TIMEOUT",
            "PROBE_MYSQL_EP_CLUSTER_ID",
            "PROBE_MYSQL_EP_USER",
            "PROBE_MYSQL_EP_PASSWORD",
            "PROBE_REDIS_EP_INSTANCE_ROLE",
            "PROBE_REDIS_EP_CLUSTER_ID",
            "PROBE_REDIS_EP_USER",
            "PROBE_REDIS_EP_PASSWORD",
            "PROBE_MYSQL_PROXY_ADMIN_USER",
            "PROBE_MYSQL_PROXY_ADMIN_PASSWORD",
            "PROBE_MYSQL_PROXY_ADMIN_INTERVAL",
            "PROBE_MYSQL_PROXY_ADMIN_HEARTBEAT_INTERVAL",
            "PROBE_MYSQL_PROXY_ADMIN_REPL_DELAY_INTERVAL",
            "PROBE_MYSQL_PROXY_ADMIN_TIMEOUT",
            "PROBE_MYSQL_PROXY_ADMIN_EP_PROTO",
            "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_TYPE",
            "PROBE_MYSQL_PROXY_ADMIN_EP_MACHINE_TYPE",
            "PROBE_MYSQL_PROXY_ADMIN_EP_INSTANCE_ROLE",
            "PROBE_MYSQL_PROXY_ADMIN_EP_ACCESS_LAYER",
            "PROBE_MYSQL_PROXY_ADMIN_EP_IP",
            "PROBE_MYSQL_PROXY_ADMIN_EP_PORTS",
            "PROBE_MYSQL_PROXY_ADMIN_EP_ADMIN_PORTS",
            "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_ID",
            "PROBE_MYSQL_PROXY_ADMIN_EP_USER",
            "PROBE_MYSQL_PROXY_ADMIN_EP_PASSWORD",
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = self._write_modified_rc(tmp_path / "probe.rc", drop_keys=drop)
            rendered, _ = self._render(rc, tmp_path / "out")

        self.assertEqual(rendered["collect"]["collectTaskGoroutines"], 8)
        self.assertEqual(rendered["collect"]["hostMetricInterval"], "10s")

        mysql = rendered["harvester"]["mysql"]
        self.assertEqual(mysql["heartbeatInterval"], "3s")
        self.assertEqual(mysql["replDelayInterval"], "20s")
        self.assertEqual(mysql["timeout"], "10s")
        mysql_ep = mysql["endpoints"][0]
        self.assertEqual(mysql_ep["clusterID"], 0)
        self.assertEqual(mysql_ep["user"], "")
        self.assertEqual(mysql_ep["password"], "")

        proxy = rendered["harvester"]["mysqlProxyAdmin"]
        self.assertEqual(proxy["interval"], "20s")
        self.assertEqual(proxy["heartbeatInterval"], "3s")
        self.assertEqual(proxy["replDelayInterval"], "20s")
        self.assertEqual(proxy["timeout"], "5s")
        self.assertEqual(proxy["user"], "")
        self.assertEqual(proxy["password"], "")
        proxy_ep = proxy["endpoints"][0]
        self.assertEqual(proxy_ep["proto"], "tcp")
        self.assertEqual(proxy_ep["ip"], "127.0.0.1")
        self.assertEqual(proxy_ep["ports"], [])
        self.assertEqual(proxy_ep["adminPorts"], [])
        self.assertEqual(proxy_ep["clusterID"], 0)
        self.assertEqual(proxy_ep["user"], "")
        self.assertEqual(proxy_ep["password"], "")

        redis_ep = rendered["harvester"]["redis"]["endpoints"][0]
        self.assertEqual(redis_ep["instanceRole"], "")
        self.assertEqual(redis_ep["clusterID"], 0)
        self.assertEqual(redis_ep["user"], "")
        self.assertEqual(redis_ep["password"], "")

    def test_legacy_pre_merge_probe_rc_renders_defaults(self) -> None:
        legacy_rc = "\n".join(
            [
                "COMMON_VERSION=v2.0.0",
                "COMMON_LOG_LEVEL=debug",
                "COMMON_LOG_FILE_COUNT=10",
                "COMMON_LOG_FILE_SIZE=100",
                "PROBE_NAME=probe",
                'PROBE_SERVICE_ID=""',
                "PROBE_PID_FILE=./pids/probe.pid",
                "PROBE_REPORTER_NAME=gse",
                'PROBE_REPORTER_ENDPOINT=""',
                "PROBE_REPORTER_DATA_ID=0",
                "PROBE_REPORTER_CONN_TIMEOUT=5s",
                "PROBE_REPORTER_BKCLOUD_ID=0",
                "PROBE_REPORTER_LOCAL_SOCKET_PORT=0",
                "PROBE_CLIENT_PING_TIME=5s",
                "PROBE_CLIENT_PING_TIMEOUT=10s",
                "PROBE_CLIENT_MAX_RECEIVE_MESSAGE_SIZE=10485760",
                "PROBE_CLIENT_MAX_SEND_MESSAGE_SIZE=10485760",
                "PROBE_CLIENT_RECEIVER_RECONNECT_INTERVAL=5s",
                "PROBE_CLIENT_RECEIVER_MAX_RECONNECT_ATTEMPTS=10",
                'PROBE_ADMIN_ENDPOINTS=""',
                "PROBE_ADMIN_BK_CLOUD_ID=0",
                'PROBE_ADMIN_LOCAL_IP=""',
                "PROBE_ADMIN_SYNC_INTERVAL=0s",
                "PROBE_MYSQL_USER=root",
                "PROBE_MYSQL_PASSWORD=root",
                "PROBE_MYSQL_INTERVAL=20s",
                "PROBE_MYSQL_EP_PROTO=tcp",
                'PROBE_MYSQL_EP_CLUSTER_TYPE=""',
                'PROBE_MYSQL_EP_MACHINE_TYPE=""',
                'PROBE_MYSQL_EP_INSTANCE_ROLE=""',
                'PROBE_MYSQL_EP_ACCESS_LAYER=""',
                "PROBE_MYSQL_EP_IP=127.0.0.1",
                "PROBE_MYSQL_EP_PORTS=[1000-2000,20003]",
                "PROBE_MYSQL_EP_ADMIN_PORTS=[]",
                "PROBE_REDIS_SHARD_ENABLED=1",
                'PROBE_REDIS_PASSWORD="legacy-unused-block-pwd"',
                "PROBE_REDIS_INTERVAL=20s",
                "PROBE_REDIS_TIMEOUT=5s",
                "PROBE_REDIS_EP_PROTO=tcp",
                'PROBE_REDIS_EP_CLUSTER_TYPE=""',
                'PROBE_REDIS_EP_MACHINE_TYPE=""',
                'PROBE_REDIS_EP_ACCESS_LAYER=""',
                "PROBE_REDIS_EP_IP=127.0.0.1",
                "PROBE_REDIS_EP_PORTS=[3306,10000-12000]",
                "PROBE_REDIS_EP_ADMIN_PORTS=[]",
                "PROBE_HEALTH_DISK_WRITE_DIRS=[]",
                "PROBE_LOG_PATH=./logs/probe.log",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = tmp_path / "probe.rc"
            rc.write_text(legacy_rc, encoding="utf-8")
            rendered, _ = self._render(rc, tmp_path / "out")

        self.assertEqual(rendered["collect"]["collectTaskGoroutines"], 8)
        self.assertEqual(rendered["collect"]["hostMetricInterval"], "10s")
        self.assertNotIn("receiverReconnectInterval", rendered["client"])
        self.assertNotIn("receiverMaxReconnectAttempts", rendered["client"])

        mysql = rendered["harvester"]["mysql"]
        self.assertEqual(mysql["heartbeatInterval"], "3s")
        self.assertEqual(mysql["replDelayInterval"], "20s")
        self.assertEqual(mysql["timeout"], "10s")

        proxy = rendered["harvester"]["mysqlProxyAdmin"]
        self.assertEqual(proxy["endpoints"][0]["ports"], [])
        self.assertEqual(proxy["endpoints"][0]["adminPorts"], [])

        redis = rendered["harvester"]["redis"]
        self.assertNotIn("password", redis)
        redis_ep = redis["endpoints"][0]
        self.assertEqual(redis_ep["instanceRole"], "")
        self.assertEqual(redis_ep["clusterID"], 0)
        self.assertEqual(redis_ep["user"], "")
        self.assertEqual(redis_ep["password"], "")
        self.assertNotIn("adminPorts", redis_ep)

    def test_missing_required_placeholders_fail_without_default_injection(self) -> None:
        keys = (
            "PROBE_MYSQL_INTERVAL",
            "PROBE_MYSQL_EP_PORTS",
            "PROBE_MYSQL_EP_ADMIN_PORTS",
            "PROBE_REDIS_INTERVAL",
            "PROBE_REDIS_TIMEOUT",
            "PROBE_REDIS_EP_PORTS",
        )
        for key in keys:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                rc = self._write_modified_rc(tmp_path / "probe.rc", drop_keys={key})
                out_dir = tmp_path / "out"
                proc = self._run_render(rc, out_dir)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("undefined placeholders", proc.stderr)
                self.assertIn(key, proc.stderr)
                self.assertEqual(self._written_yamls(out_dir), [])

    def test_blank_unquoted_placeholders_fail_before_write(self) -> None:
        cases = (
            ("PROBE_COLLECT_TASK_GOROUTINES", ""),
            ("PROBE_COLLECT_HOST_METRIC_INTERVAL", '""'),
            ("PROBE_MYSQL_INTERVAL", ""),
            ("PROBE_MYSQL_HEARTBEAT_INTERVAL", ""),
            ("PROBE_MYSQL_TIMEOUT", '"   "'),
            ("PROBE_MYSQL_REPL_DELAY_INTERVAL", ""),
            ("PROBE_MYSQL_EP_CLUSTER_ID", ""),
            ("PROBE_MYSQL_EP_PORTS", ""),
            ("PROBE_MYSQL_EP_ADMIN_PORTS", '""'),
            ("PROBE_MYSQL_PROXY_ADMIN_INTERVAL", ""),
            ("PROBE_MYSQL_PROXY_ADMIN_EP_PORTS", ""),
            ("PROBE_MYSQL_PROXY_ADMIN_EP_ADMIN_PORTS", '""'),
            ("PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_ID", '"   "'),
            ("PROBE_REDIS_INTERVAL", ""),
            ("PROBE_REDIS_TIMEOUT", '"   "'),
            ("PROBE_REDIS_EP_CLUSTER_ID", ""),
            ("PROBE_REDIS_EP_PORTS", '""'),
        )
        for key, raw_val in cases:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                rc = self._write_modified_rc(tmp_path / "probe.rc", overrides={key: raw_val})
                out_dir = tmp_path / "out"
                proc = self._run_render(rc, out_dir)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("blank required placeholders", proc.stderr)
                self.assertIn(key, proc.stderr)
                self.assertEqual(self._written_yamls(out_dir), [])

    def test_nonempty_shard_or_snippet_keys_fail_before_write(self) -> None:
        probe_cases = (
            ("PROBE_MYSQL_SHARD_FILE", "templates/snippets/probe_mysql_shard.yaml"),
            ("PROBE_REDIS_SHARD_FILE", "/tmp/custom-probe-redis.yaml"),
            ("CUSTOM_EXTRA_YAML_FILE", "templates/extra.yaml"),
        )
        base = _EXAMPLE_RC.read_text(encoding="utf-8")
        for key, value in probe_cases:
            with self.subTest(module="probe", key=key), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                rc = tmp_path / "probe.rc"
                rc.write_text("{}\n{}={}\n".format(base, key, value), encoding="utf-8")
                out_dir = tmp_path / "out"
                proc = self._run_render(rc, out_dir)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn(key, proc.stderr)
                self.assertEqual(self._written_yamls(out_dir), [])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            server_rc = tmp_path / "server.rc"
            server_rc.write_text(
                "{}\nCUSTOM_SERVER_YAML_FILE=templates/extra.yaml\n".format(
                    _SERVER_EXAMPLE_RC.read_text(encoding="utf-8")
                ),
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"
            proc = self._run_render(server_rc, out_dir, module="server")
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("CUSTOM_SERVER_YAML_FILE", proc.stderr)
            self.assertEqual(self._written_yamls(out_dir), [])

    def test_blank_shard_and_snippet_keys_still_render(self) -> None:
        extra = (
            'PROBE_MYSQL_SHARD_FILE=""\n'
            'PROBE_REDIS_SHARD_FILE="   "\n'
            "CUSTOM_EXTRA_YAML_FILE=\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rc = tmp_path / "probe.rc"
            rc.write_text(_EXAMPLE_RC.read_text(encoding="utf-8") + extra, encoding="utf-8")
            rendered, _ = self._render(rc, tmp_path / "out")
        self.assertIn("mysql", rendered["harvester"])
        self.assertIn("redis", rendered["harvester"])

    def test_probe_template_shard_block_fails_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            template_dir = tmp_path / "templates"
            shutil.copytree(_TEMPLATE_DIR, template_dir)
            probe = template_dir / "probe.yaml"
            probe.write_text(
                "name: {{PROBE_NAME}}\nharvester:\n{{PROBE_MYSQL_SHARD_BLOCK}}\n",
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"
            proc = self._run_render(_EXAMPLE_RC, out_dir, template_dir=template_dir)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("unsupported shard blocks", proc.stderr)
            self.assertIn("PROBE_MYSQL_SHARD_BLOCK", proc.stderr)
            self.assertEqual(self._written_yamls(out_dir), [])

    def test_probe_template_corrupted_redis_markers_fail_before_write(self) -> None:
        original = (_TEMPLATE_DIR / "probe.yaml").read_text(encoding="utf-8")
        cases = (
            ("missing_start", original.replace(_PROBE_REDIS_START_MARKER, "# removed")),
            ("missing_end", original.replace(_PROBE_REDIS_END_MARKER, "# removed")),
            (
                "reversed",
                original.replace(_PROBE_REDIS_START_MARKER, "__TMP__")
                .replace(_PROBE_REDIS_END_MARKER, _PROBE_REDIS_START_MARKER)
                .replace("__TMP__", _PROBE_REDIS_END_MARKER),
            ),
            ("duplicate_start", original + "\n{}\n".format(_PROBE_REDIS_START_MARKER)),
        )
        for name, broken_text in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                template_dir = tmp_path / "templates"
                shutil.copytree(_TEMPLATE_DIR, template_dir)
                (template_dir / "probe.yaml").write_text(broken_text, encoding="utf-8")
                out_dir = tmp_path / "out"
                proc = self._run_render(_EXAMPLE_RC, out_dir, template_dir=template_dir)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("redis harvester markers", proc.stderr)
                self.assertEqual(self._written_yamls(out_dir), [])

    def test_probe_placeholders_are_backed_and_snippets_removed(self) -> None:
        rc_keys = set(load_rc(_EXAMPLE_RC))
        backed = rc_keys | _PROBE_SCRIPT_DEFAULTS
        path = _TEMPLATE_DIR / "probe.yaml"
        missing = [
            "{}: {}".format(path.name, key)
            for key in _PLACEHOLDER_RE.findall(path.read_text(encoding="utf-8"))
            if key not in backed
        ]
        self.assertEqual(missing, [])
        for name in ("probe_mysql_shard.yaml", "probe_redis_shard.yaml"):
            self.assertFalse((_TEMPLATE_DIR / "snippets" / name).exists())
        self.assertFalse((_TEMPLATE_DIR / "snippets").exists())

    def _write_modified_rc(
        self,
        dest: Path,
        overrides: dict = None,
        drop_keys: set = None,
    ) -> Path:
        overrides = overrides or {}
        drop_keys = drop_keys or set()
        lines = []
        seen = set()
        for line in _EXAMPLE_RC.read_text(encoding="utf-8").splitlines(True):
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key in drop_keys:
                    continue
                if key in overrides:
                    lines.append("{}={}\n".format(key, overrides[key]))
                    seen.add(key)
                    continue
            lines.append(line)
        for key, val in overrides.items():
            if key not in seen and key not in drop_keys:
                lines.append("{}={}\n".format(key, val))
        dest.write_text("".join(lines), encoding="utf-8")
        return dest

    def _run_render(
        self,
        rc: Path,
        out_dir: Path,
        template_dir: Path = _TEMPLATE_DIR,
        module: str = "probe",
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                str(_ROOT / "scripts" / "render_configs.py"),
                "--module",
                module,
                "--rc",
                str(rc),
                "--template-dir",
                str(template_dir),
                "--out-dir",
                str(out_dir),
                "--ip-detect-udp-connect-host",
                "127.0.0.1",
            ],
            cwd=str(_ROOT),
            check=False,
            capture_output=True,
            text=True,
        )

    def _render(self, rc: Path, out_dir: Path) -> tuple:
        proc = self._run_render(rc, out_dir)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        raw = (out_dir / "probe.yaml").read_text(encoding="utf-8")
        self.assertEqual(find_missing_placeholders(raw), [])
        loaded = yaml.safe_load(raw)
        self.assertIsInstance(loaded, dict)
        return loaded, raw

    @staticmethod
    def _written_yamls(out_dir: Path) -> list:
        return list(out_dir.glob("*.yaml")) if out_dir.exists() else []


if __name__ == "__main__":
    unittest.main()
