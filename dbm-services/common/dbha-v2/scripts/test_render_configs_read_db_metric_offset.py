# MIT License — same as dbha-v2 module
"""Unit tests for workflow.readDbMetricOffsetDuration per-DB-type rendering."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_configs import (  # noqa: E402
    apply_analysis_read_db_metric_offset_defaults,
    find_missing_placeholders,
)

_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLE_RC = _ROOT / "etc" / "dbha-v2.server.rc.example"
_TEMPLATE_DIR = _ROOT / "etc" / "templates"
_COMMON_KEY = "ANALYSIS_WORKFLOW_READ_DB_METRIC_OFFSET_DURATION_COMMON"
_REDIS_KEY = "ANALYSIS_WORKFLOW_READ_DB_METRIC_OFFSET_DURATION_REDIS"


class TestApplyReadDbMetricOffsetDefaults(unittest.TestCase):
    def test_fills_missing_keys(self) -> None:
        values: dict = {}
        apply_analysis_read_db_metric_offset_defaults(values)
        self.assertEqual(values[_COMMON_KEY], "-30s")
        self.assertEqual(values[_REDIS_KEY], "-15s")

    def test_fills_blank_keys(self) -> None:
        values = {_COMMON_KEY: "", _REDIS_KEY: "  "}
        apply_analysis_read_db_metric_offset_defaults(values)
        self.assertEqual(values[_COMMON_KEY], "-30s")
        self.assertEqual(values[_REDIS_KEY], "-15s")

    def test_keeps_explicit_values(self) -> None:
        values = {_COMMON_KEY: "-45s", _REDIS_KEY: "-10s"}
        apply_analysis_read_db_metric_offset_defaults(values)
        self.assertEqual(values[_COMMON_KEY], "-45s")
        self.assertEqual(values[_REDIS_KEY], "-10s")


class TestRenderReadDbMetricOffset(unittest.TestCase):
    def test_example_rc_renders_per_db_type_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rendered = self._render(_EXAMPLE_RC, Path(tmp))
        self.assertEqual(
            rendered["workflow"]["readDbMetricOffsetDuration"],
            {"common": "-30s", "redis": "-15s"},
        )

    def test_rc_without_keys_renders_defaults(self) -> None:
        kept = []
        for line in _EXAMPLE_RC.read_text(encoding="utf-8").splitlines(True):
            key = line.split("=", 1)[0].strip()
            if key in (_COMMON_KEY, _REDIS_KEY):
                continue
            kept.append(line)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_rc = tmp_path / "old.rc"
            old_rc.write_text("".join(kept), encoding="utf-8")
            rendered = self._render(old_rc, tmp_path / "out")
        self.assertEqual(
            rendered["workflow"]["readDbMetricOffsetDuration"],
            {"common": "-30s", "redis": "-15s"},
        )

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
        text = (out_dir / "analysis.yaml").read_text(encoding="utf-8")
        self.assertEqual(find_missing_placeholders(text), [])
        loaded = yaml.safe_load(text)
        self.assertIsInstance(loaded, dict)
        return loaded


if __name__ == "__main__":
    unittest.main()
