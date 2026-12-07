# MIT License
#
# Copyright (c) 2023 腾讯蓝鲸
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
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
"""Unit tests for RECEIVER_SINK_MYSQL_BINLOG_MODE default injection."""

import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_configs import (  # noqa: E402
    _DEFAULT_RECEIVER_SINK_MYSQL_BINLOG_MODE,
    apply_receiver_sink_mysql_binlog_mode_default,
)

_KEY = "RECEIVER_SINK_MYSQL_BINLOG_MODE"


class TestReceiverSinkMysqlBinlogModeDefault(unittest.TestCase):
    def _apply(self, values: dict) -> str:
        buf = io.StringIO()
        with redirect_stderr(buf):
            apply_receiver_sink_mysql_binlog_mode_default(values)
        return buf.getvalue()

    def test_injects_when_key_missing(self) -> None:
        values: dict = {}
        stderr = self._apply(values)
        self.assertEqual(values[_KEY], _DEFAULT_RECEIVER_SINK_MYSQL_BINLOG_MODE)
        self.assertIn("RECEIVER_SINK_MYSQL_BINLOG_MODE not set, using statement", stderr)

    def test_injects_when_value_blank(self) -> None:
        values = {_KEY: "  "}
        stderr = self._apply(values)
        self.assertEqual(values[_KEY], _DEFAULT_RECEIVER_SINK_MYSQL_BINLOG_MODE)
        self.assertIn("RECEIVER_SINK_MYSQL_BINLOG_MODE not set, using statement", stderr)

    def test_keeps_existing_value(self) -> None:
        values = {_KEY: "server"}
        stderr = self._apply(values)
        self.assertEqual(values[_KEY], "server")
        self.assertEqual(stderr, "")


if __name__ == "__main__":
    unittest.main()
