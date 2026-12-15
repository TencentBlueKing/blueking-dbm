# -*- coding: utf-8 -*-
import subprocess
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from backend.flow.plugins.components.collections.common.host_data_dir_check import render_host_data_dir_check_script

FORCE_SHUTDOWN_NAME = "force.shutdown.hello_1.2026-01-01-00:00:00"
PASS_TEXT = "通过: 没有未豁免的残留路径"
ENTRY_TEXT = "存在未豁免的项"
RESIDUAL_TEXT = "残留路径仍在"


class HostDataDirResidualCheckScriptTest(SimpleTestCase):
    def _run(self, build):
        script = render_host_data_dir_check_script()
        needle = "SCAN_ROOT=/"
        self.assertEqual(script.count(needle), 1)
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            build(root)
            rendered = script.replace(needle, "SCAN_ROOT={}/".format(root), 1)
            proc = subprocess.run(["bash", "-c", rendered], capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout + proc.stderr

    def test_force_shutdown_dir_file_and_symlink_pass(self):
        def build_dir(root):
            (root / "data" / "dbbak" / FORCE_SHUTDOWN_NAME).mkdir(parents=True)

        def build_file(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            (dbbak / FORCE_SHUTDOWN_NAME).write_text("payload")

        def build_symlink(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            outside = root / "outside-file"
            outside.write_text("payload")
            (dbbak / FORCE_SHUTDOWN_NAME).symlink_to(outside)

        for kind, build in (("dir", build_dir), ("file", build_file), ("symlink", build_symlink)):
            with self.subTest(kind=kind):
                code, output = self._run(build)
                self.assertEqual(code, 0, output)
                self.assertIn(PASS_TEXT, output)
                self.assertNotIn(ENTRY_TEXT, output)

    def test_force_shutdown_broken_symlink_passes(self):
        def build(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            (dbbak / FORCE_SHUTDOWN_NAME).symlink_to(root / "missing-target")

        code, output = self._run(build)
        self.assertEqual(code, 0, output)
        self.assertIn(PASS_TEXT, output)
        self.assertNotIn(ENTRY_TEXT, output)

    def test_non_matching_dbbak_entry_fails(self):
        def build_dir(root):
            (root / "data" / "dbbak" / "hello_1").mkdir(parents=True)

        def build_file(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            (dbbak / "hello_1").write_text("payload")

        def build_symlink(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            outside = root / "outside-file"
            outside.write_text("payload")
            (dbbak / "hello_1").symlink_to(outside)

        for kind, build in (("dir", build_dir), ("file", build_file), ("symlink", build_symlink)):
            with self.subTest(kind=kind):
                code, output = self._run(build)
                self.assertNotEqual(code, 0, output)
                self.assertIn(ENTRY_TEXT, output)
                self.assertIn("/dbbak/hello_1", output)
                self.assertNotIn(PASS_TEXT, output)

    def test_force_shutdown_does_not_hide_other_dbbak_entry(self):
        def build(root):
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir(parents=True)
            (dbbak / FORCE_SHUTDOWN_NAME).write_text("payload")
            (dbbak / "hello_1").mkdir()

        code, output = self._run(build)
        self.assertNotEqual(code, 0, output)
        self.assertIn(ENTRY_TEXT, output)
        self.assertIn("/dbbak/hello_1", output)
        self.assertNotIn(PASS_TEXT, output)

    def test_unrelated_mysqldata_still_fails(self):
        def build(root):
            (root / "data" / "mysqldata").mkdir(parents=True)
            dbbak = root / "data" / "dbbak"
            dbbak.mkdir()
            (dbbak / FORCE_SHUTDOWN_NAME).mkdir()

        code, output = self._run(build)
        self.assertNotEqual(code, 0, output)
        self.assertIn(RESIDUAL_TEXT, output)
        self.assertIn("/mysqldata", output)
        self.assertNotIn(PASS_TEXT, output)
