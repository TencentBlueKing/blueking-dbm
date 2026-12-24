# -*- coding: utf-8 -*-
"""DTS Job shell：deploy_path / 节点名须 quote，且路径限制在 /data/dts 下。"""
import os
import shlex
import subprocess
import tempfile

from django.test import SimpleTestCase

from backend.flow.utils.mysql.dts.constants import (
    get_default_deploy_path,
    validate_dts_cluster_name,
    validate_dts_deploy_path,
)
from backend.flow.utils.mysql.dts.script_template import (
    _LINK_DMCTL_GLOBAL,
    _START_DAEMON_HELPER,
    render_clean_data_dir_script,
    render_reinstall_master_script,
    render_reinstall_worker_script,
    render_start_master_script,
    render_start_worker_script,
    render_stop_process_script,
)
from backend.ticket.builders.mysql.dts.mysql_dts_tickets import DtsDeploySerializer


class DtsDeployPathGuardTest(SimpleTestCase):
    def test_accepts_path_under_data_dts(self):
        self.assertEqual(validate_dts_deploy_path("/data/dts/dts-make-test"), "/data/dts/dts-make-test")

    def test_rejects_quote_breakout(self):
        with self.assertRaises(ValueError):
            validate_dts_deploy_path('/data/dts/x"; id')

    def test_rejects_parent_dir(self):
        with self.assertRaises(ValueError):
            validate_dts_deploy_path("/data/dts/foo/../../etc")

    def test_rejects_outside_base(self):
        with self.assertRaises(ValueError):
            validate_dts_deploy_path("/tmp/dts")

    def test_cluster_name_rejects_meta(self):
        with self.assertRaises(ValueError):
            validate_dts_cluster_name('foo"; rm -rf /')
        with self.assertRaises(ValueError):
            get_default_deploy_path("foo/bar")


class DtsJobShellQuoteTest(SimpleTestCase):
    def test_stop_script_quotes_injectable_path(self):
        evil = '/data/dts/x"; id; echo "'
        script = render_stop_process_script(evil)
        assign = [line for line in script.splitlines() if line.startswith("DEPLOY_PATH=")][0]
        self.assertEqual(assign, "DEPLOY_PATH=" + shlex.quote(evil))
        self.assertNotIn('pkill -f "/data/dts/x"', script)
        self.assertIn('pkill -f "${DEPLOY_PATH}/bin/dm-worker"', script)

    def test_clean_script_uses_quoted_assignment(self):
        script = render_clean_data_dir_script("/data/dts/safe")
        self.assertIn("DEPLOY_PATH=" + shlex.quote("/data/dts/safe"), script)
        self.assertIn('rm -rf -- "${DEPLOY_PATH}"', script)
        self.assertNotIn('rm -rf "/data/dts/safe"', script)
        self.assertIn(
            'if [[ -L /usr/local/bin/dmctl ]] && [[ "$(readlink /usr/local/bin/dmctl)" == "${DEPLOY_PATH%/}/bin/dmctl" ]]; then',
            script,
        )

    def test_all_role_scripts_link_dmctl_globally(self):
        """所有部署与重装脚本均在进程就绪检查之后软链全局 dmctl。"""
        renderers = (
            (render_start_master_script, "started dm-master"),
            (render_start_worker_script, "started dm-worker"),
            (render_reinstall_master_script, "reinstalled dm-master"),
            (render_reinstall_worker_script, "reinstalled dm-worker"),
        )
        for renderer, ready_marker in renderers:
            script = renderer(
                deploy_path="/data/dts/demo",
                pkg_name="mysql-dts-v0.0.1.tar.gz",
                config_file="dm-node-1.toml",
                dts_node_name="dm-node-1",
            )
            link_stmt = 'ln -sfn "${BIN_DIR}/dmctl" /usr/local/bin/dmctl'
            self.assertIn(link_stmt, script)
            self.assertGreater(script.index(link_stmt), script.index(ready_marker))

    def test_dmctl_symlink_create_and_safe_cleanup(self):
        """校验 dmctl 软链创建，以及清理（含尾斜杠路径）时仅移除指向当前 deploy_path 的软链。"""
        with tempfile.TemporaryDirectory() as tmp:
            deploy_a = os.path.join(tmp, "dts-a")
            deploy_b = os.path.join(tmp, "dts-b")
            link_dir = os.path.join(tmp, "usr-local-bin")
            link_path = os.path.join(link_dir, "dmctl")
            os.makedirs(os.path.join(deploy_a, "bin"))
            os.makedirs(os.path.join(deploy_b, "bin"))
            dmctl_a = os.path.join(deploy_a, "bin", "dmctl")
            dmctl_b = os.path.join(deploy_b, "bin", "dmctl")
            for p in (dmctl_a, dmctl_b):
                with open(p, "w", encoding="utf-8") as fp:
                    fp.write("#!/bin/sh\necho ok\n")

            link_script = _LINK_DMCTL_GLOBAL.replace("/usr/local/bin", link_dir)
            subprocess.run(
                ["bash", "-euo", "pipefail", "-c", f'BIN_DIR={shlex.quote(deploy_a + "/bin")}\n{link_script}'],
                check=True,
            )
            self.assertTrue(os.path.islink(link_path))
            self.assertEqual(os.readlink(link_path), dmctl_a)

            # 清理其他集群不应误删指向 dts-a 的软链
            clean_b = render_clean_data_dir_script(deploy_b).replace("/usr/local/bin/dmctl", link_path)
            subprocess.run(["bash", "-c", clean_b], check=True)
            self.assertTrue(os.path.islink(link_path))
            self.assertEqual(os.readlink(link_path), dmctl_a)

            # 清理 dts-a（即便带尾斜杠）时应移除软链
            clean_a = render_clean_data_dir_script(deploy_a + "/").replace("/usr/local/bin/dmctl", link_path)
            subprocess.run(["bash", "-c", clean_a], check=True)
            self.assertFalse(os.path.lexists(link_path))

    def test_start_script_quotes_node_name_and_path(self):
        script = render_start_master_script(
            deploy_path="/data/dts/demo",
            pkg_name="mysql-dts-v0.0.1.tar.gz",
            config_file="dm-master-1.toml",
            dts_node_name="dm-master-1",
        )
        self.assertIn("DEPLOY_PATH=" + shlex.quote("/data/dts/demo"), script)
        self.assertIn("DTS_NODE_NAME=" + shlex.quote("dm-master-1"), script)
        self.assertIn('start_daemon "${BIN_DIR}/dm-master" "${CONF_DIR}/${CONFIG_FILE}"', script)
        self.assertIn("mkdir -p /data/dts", script)
        self.assertIn("chown mysql:mysql /data/dts", script)
        self.assertIn('chown -R mysql:mysql "${DEPLOY_PATH}"', script)
        self.assertIn("su - mysql -c", script)
        self.assertIn("${qbin}", script)
        self.assertNotIn("%q", script)
        self.assertNotIn('setsid -f "${bin}"', script)
        self.assertIn(
            'su - mysql -c "setsid ${qbin} -config ${qconf} > ${qout} 2>&1 < /dev/null &"',
            script,
        )

    def test_shell_quote_uses_single_quotes(self):
        """单引号转义交给 bash 再拆词，空格和引号留在参数里，不执行注入。"""
        probe = r"""
mkdir() { return 0; }
chown() { return 0; }
setsid() {
  if [ "$1" = "-f" ] && [ "$2" = "true" ]; then
    return 0
  fi
  return 0
}
su() { printf '%s\n' "$4"; }
DEPLOY_PATH=/data/dts/demo
"""
        probe += _START_DAEMON_HELPER
        probe += r"""
cmd=$(start_daemon "/data/dts/demo/bin/dm-master" "/data/dts/a b/conf/x.toml" "/data/dts/demo/log/n\"; id.output")
printf '%s\n' "$cmd"
prefix=${cmd%% > *}
eval "set -- $prefix"
printf 'bin=%s\n' "$3"
printf 'conf=%s\n' "$5"
"""
        result = subprocess.run(["bash", "-c", probe], check=True, capture_output=True, text=True)
        lines = result.stdout.splitlines()
        self.assertIn("'/data/dts/a b/conf/x.toml'", lines[0])
        self.assertIn("""'/data/dts/demo/log/n"; id.output'""", lines[0])
        self.assertNotIn('setsid -f "', lines[0])
        self.assertEqual(lines[1], "bin=/data/dts/demo/bin/dm-master")
        self.assertEqual(lines[2], "conf=/data/dts/a b/conf/x.toml")

    def test_start_script_quotes_injectable_node_name(self):
        evil_name = 'dm-master-1"; id; echo "'
        script = render_start_master_script(
            deploy_path="/data/dts/demo",
            pkg_name="mysql-dts-v0.0.1.tar.gz",
            config_file="dm-master-1.toml",
            dts_node_name=evil_name,
        )
        assign = [line for line in script.splitlines() if line.startswith("DTS_NODE_NAME=")][0]
        self.assertEqual(assign, "DTS_NODE_NAME=" + shlex.quote(evil_name))
        self.assertNotIn('DTS_NODE_NAME=dm-master-1"; id', script)


class DtsDeploySerializerPathTest(SimpleTestCase):
    def _data(self, **overrides):
        data = {
            "cluster_name": "dts-test",
            "bk_cloud_id": 0,
            "master_hosts": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            "worker_hosts": [{"ip": "127.0.0.3", "bk_cloud_id": 0}],
        }
        data.update(overrides)
        return data

    def test_ticket_rejects_unquoted_shell_path(self):
        slz = DtsDeploySerializer(data=self._data(deploy_path='/data/dts/x"; id'))
        self.assertFalse(slz.is_valid())
        self.assertIn("deploy_path", slz.errors)

    def test_ticket_accepts_data_dts_path(self):
        slz = DtsDeploySerializer(data=self._data(deploy_path="/data/dts/dts-make-test"))
        self.assertTrue(slz.is_valid(), slz.errors)
