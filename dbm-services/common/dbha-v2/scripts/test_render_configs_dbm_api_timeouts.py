# MIT License — same as dbha-v2 module
"""Unit tests for per-API DBM timeout defaults in render_configs."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_configs import (  # noqa: E402
    _DBM_API_TIMEOUT_DEFAULTS,
    apply_dbm_api_timeout_defaults,
)


class TestApplyDbmApiTimeoutDefaults(unittest.TestCase):
    def test_fills_missing_and_blank_with_30s(self) -> None:
        values = {
            "COMMON_DBM_API_SWAP_MYSQL_ROLE_TIMEOUT": "45s",
            "COMMON_DBM_API_DOMAIN_GET_TIMEOUT": "  ",
        }
        apply_dbm_api_timeout_defaults(values)

        self.assertEqual(values["COMMON_DBM_API_SWAP_MYSQL_ROLE_TIMEOUT"], "45s")
        for key, default in _DBM_API_TIMEOUT_DEFAULTS.items():
            if key == "COMMON_DBM_API_SWAP_MYSQL_ROLE_TIMEOUT":
                continue
            with self.subTest(key=key):
                self.assertEqual(values[key], default)
                self.assertEqual(default, "30s")


if __name__ == "__main__":
    unittest.main()
