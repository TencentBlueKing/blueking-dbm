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
"""Unit tests for receiver kafka and mysql sink tuning default injection."""

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import yaml  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_configs import (  # noqa: E402
    _PLACEHOLDER_RE,
    _RECEIVER_TUNING_DEFAULTS,
    apply_receiver_tuning_defaults,
    find_missing_placeholders,
    load_rc,
)

_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLE_RC = _ROOT / "etc" / "dbha-v2.server.rc.example"
_TEMPLATE_DIR = _ROOT / "etc" / "templates"
_BLOCK_KEYS = {
    "RECEIVER_SOURCE_PROBE_BLOCK",
    "RECEIVER_SOURCE_KAFKA_BLOCK",
    "RECEIVER_SINK_MYSQL_BLOCK",
}
_OTHER_RECEIVER_DEFAULTS = {
    "RECEIVER_APM_LISTEN_ADDRESS",
    "RECEIVER_SOURCE_PROBE_ENDPOINT",
    "RECEIVER_SINK_MYSQL_BINLOG_MODE",
}
_PROBE_DEAD_FIELDS = (
    "netDialTimeout",
    "netReadTimeout",
    "netWriteTimeout",
    "user",
    "password",
    "mechanism",
    "topics",
)


class TestReceiverTuningDefaults(unittest.TestCase):
    def _apply(self, values: dict) -> str:
        buf = io.StringIO()
        with redirect_stderr(buf):
            apply_receiver_tuning_defaults(values)
        return buf.getvalue()

    def test_injects_when_keys_missing(self) -> None:
        values: dict = {}
        stderr = self._apply(values)
        self.assertEqual(values, dict(_RECEIVER_TUNING_DEFAULTS))
        self.assertEqual(stderr, "")

    def test_injects_when_values_blank(self) -> None:
        values = {key: "  " for key in _RECEIVER_TUNING_DEFAULTS}
        stderr = self._apply(values)
        self.assertEqual(values, dict(_RECEIVER_TUNING_DEFAULTS))
        self.assertEqual(stderr, "")

    def test_keeps_explicit_overrides(self) -> None:
        values = dict(_RECEIVER_TUNING_DEFAULTS)
        values["RECEIVER_SINK_MYSQL_OMIT_DATA_DB_TYPES"] = "[]"
        values["RECEIVER_SOURCE_KAFKA_MAX_MESSAGE_AGE"] = "-1s"
        values["RECEIVER_SINK_MYSQL_INTERPOLATE_PARAMS"] = "false"
        stderr = self._apply(values)
        self.assertEqual(values["RECEIVER_SINK_MYSQL_OMIT_DATA_DB_TYPES"], "[]")
        self.assertEqual(values["RECEIVER_SOURCE_KAFKA_MAX_MESSAGE_AGE"], "-1s")
        self.assertEqual(values["RECEIVER_SINK_MYSQL_INTERPOLATE_PARAMS"], "false")
        self.assertEqual(stderr, "")

    def test_example_rc_renders_tuning_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rendered = self._render(_EXAMPLE_RC, Path(tmp))
        self._assert_tuning(rendered)
        self._assert_probe_has_no_dead_fields(rendered)

    def test_old_rc_without_tuning_keys_renders_defaults(self) -> None:
        old_rc = _ROOT / "etc" / "dbha-v2.server.rc.tuning-test"
        kept = []
        for line in _EXAMPLE_RC.read_text(encoding="utf-8").splitlines(True):
            key = line.split("=", 1)[0].strip()
            if key in _RECEIVER_TUNING_DEFAULTS:
                continue
            kept.append(line)
        old_rc.write_text("".join(kept), encoding="utf-8")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                rendered = self._render(old_rc, Path(tmp))
        finally:
            old_rc.unlink(missing_ok=True)
        self._assert_tuning(rendered)

    def test_receiver_placeholders_are_backed(self) -> None:
        rc_keys = set(load_rc(_EXAMPLE_RC))
        backed = rc_keys | set(_RECEIVER_TUNING_DEFAULTS) | _OTHER_RECEIVER_DEFAULTS
        paths = [
            _TEMPLATE_DIR / "receiver.yaml",
            _TEMPLATE_DIR / "snippets" / "receiver_source_probe.yaml",
            _TEMPLATE_DIR / "snippets" / "receiver_source_kafka.yaml",
            _TEMPLATE_DIR / "snippets" / "receiver_sink_mysql.yaml",
        ]
        missing = []
        for path in paths:
            for key in _PLACEHOLDER_RE.findall(path.read_text(encoding="utf-8")):
                if key in _BLOCK_KEYS or key in backed:
                    continue
                missing.append("{}: {}".format(path.name, key))
        self.assertEqual(missing, [])

    def _render(self, rc: Path, out_dir: Path) -> dict:
        proc = subprocess.run(
            [
                sys.executable,
                str(_ROOT / "scripts" / "render_configs.py"),
                "--module",
                "server",
                "--rc",
                str(rc),
                "--template-dir",
                str(_TEMPLATE_DIR),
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
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (out_dir / "receiver.yaml").read_text(encoding="utf-8")
        self.assertEqual(find_missing_placeholders(text), [])
        loaded = yaml.safe_load(text)
        self.assertIsInstance(loaded, dict)
        return loaded

    def _assert_tuning(self, rendered: dict) -> None:
        sources = rendered["service"]["source"]
        kafka = next(item for item in sources if item["name"] == "kafka")
        sink = rendered["service"]["sink"][0]
        self.assertEqual(kafka["maxMessageAge"], "1m")
        self.assertEqual(kafka["batchSize"], 500)
        self.assertEqual(kafka["batchMaxBytes"], 4194304)
        self.assertEqual(kafka["batchLinger"], "0s")
        self.assertEqual(kafka["channelBufferSize"], 256)
        self.assertEqual(kafka["maxProcessingTime"], "1s")
        self.assertEqual(sink["omitDataDbTypes"], ["mysql"])
        self.assertEqual(sink["batchChunkSize"], 200)
        self.assertEqual(sink["chunkMaxBytes"], 1048576)
        self.assertEqual(sink["writeRetryTimeout"], "30s")
        self.assertIs(sink["interpolateParams"], True)
        self.assertEqual(sink["maxOpenConns"], 0)
        self.assertEqual(sink["maxIdleConns"], 16)
        self.assertEqual(sink["connMaxLifetime"], "5m")

    def _assert_probe_has_no_dead_fields(self, rendered: dict) -> None:
        probe = next(item for item in rendered["service"]["source"] if item["name"] == "probe")
        for field in _PROBE_DEAD_FIELDS:
            self.assertNotIn(field, probe)


if __name__ == "__main__":
    unittest.main()
