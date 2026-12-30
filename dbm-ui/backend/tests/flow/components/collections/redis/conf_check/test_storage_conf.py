# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Unit tests for storage_conf: bash snippet, include expansion, parser, comparison rules,
StorageConfChecker, and cluster context loading.
"""
import json
import os
import subprocess
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.db_meta.enums import ClusterType
from backend.flow.plugins.components.collections.redis.conf_check.base import CheckTarget
from backend.flow.plugins.components.collections.redis.conf_check.components import (
    CONFCHK_PATTERN,
    _evaluate_and_report,
    _load_batch_clusters,
)
from backend.flow.plugins.components.collections.redis.conf_check.script_templates import (
    CONF_CHECK_SCRIPT_HEADER,
    build_storage_conf_check_snippet,
)
from backend.flow.plugins.components.collections.redis.conf_check.storage_conf_checker import (
    CLUSTER_CTX_KEY,
    StorageClusterContext,
    StorageConfChecker,
    load_cluster_contexts,
)
from backend.flow.plugins.components.collections.redis.conf_check.storage_conf_parse import (
    DEFAULT_DIRECTIVE_RULES,
    DEFAULT_STORAGE_CONF_WHITELIST,
    SEVERITY_ABNORMAL,
    SEVERITY_NORMAL,
    SEVERITY_WARNING,
    compare_directives,
    in_whitelist,
    join_directive_values,
    loads_b2_module,
    merge_directive_rules,
    normalize_directive_name,
    normalize_severity,
    normalize_whitelist,
    parse_config_pairs,
    parse_disk_conf,
    parse_info,
    parse_mem_bytes,
    parse_storage_host_block,
    parse_store_masters,
    resolve_expected_conf,
    resolve_row_severity,
    resolve_subcheck_severity,
    same_conf_value,
    same_conf_value_for,
    split_dbconfig_entries,
)

from .helpers import (
    ABNORMAL,
    COMPONENTS,
    FAKE_PASSWORD,
    HOST_TOOLS_AVAILABLE,
    NORMAL,
    SYSTEM_BASH,
    WARNING,
    assert_msg,
    decode_section,
    encode_section,
    make_fake_cluster,
    make_fake_storage,
    table,
)

_STORAGE_CONF_MOD = "backend.flow.plugins.components.collections.redis.conf_check.storage_conf_checker"

# Mimics direct redis-cli invocation: parses -h/-p/-a and positional command args,
# optionally verifies exact password bytes, and answers from per-port fixture files.
_STUB_REDIS_CLI = r"""#!/bin/bash
host=""
port=""
has_auth=0
has_raw=0
pass=""
while [ $# -gt 0 ]; do
    case "$1" in
        --raw) has_raw=1; shift ;;
        -h) host="$2"; shift 2 ;;
        -p) port="$2"; shift 2 ;;
        -a) has_auth=1; pass="$2"; shift 2 ;;
        *) break ;;
    esac
done
if [ "$has_raw" -ne 1 ]; then
    echo "ERR missing --raw flag"
    exit 1
fi
cmd="$*"
printf '%s|%s\n' "$port" "$cmd" >> "$STUB_DIR/calls.log"
printf '%s|%s|%s\n' "$host" "$port" "$cmd" >> "$STUB_DIR/host_calls.log"
printf '%s\n' "$#" >> "$STUB_DIR/argc.log"
d="$STUB_DIR/$port"
if [ -f "$d/echo_cmd" ]; then
    echo "/usr/local/redis/bin/redis-cli -a ${pass:-FakePass_For_Test_Only} -h $host -p $port"
fi
if [ -f "$d/warning" ]; then
    echo "Warning: Using a password with '-a' or '-u' option on the command line interface may not be safe." >&2
fi
if [ -f "$d/require_pass" ]; then
    expected=$(cat "$d/require_pass"; echo x)
    expected="${expected%x}"
    if [ -z "$expected" ]; then
        if [ "$has_auth" -eq 1 ]; then
            echo "ERR Client sent AUTH, but no password is set"
            exit 0
        fi
    else
        if [ "$has_auth" -eq 0 ]; then
            echo "NOAUTH Authentication required."
            exit 0
        fi
        if [ "$pass" != "$expected" ]; then
            echo "WRONGPASS invalid username-password pair or user is disabled."
            exit 0
        fi
    fi
fi
if [ "$#" -eq 2 ] && [ "$1" = "info" ] && [ "$2" = "replication" ]; then
    f=info
elif [ "$#" -eq 3 ] && [ "$2" = "get" ] && [ "$3" = "*" ]; then
    case "$1" in
        confxx) f=confxx ;;
        config) f=config ;;
        *) echo "ERR unexpected command"; exit 0 ;;
    esac
else
    echo "ERR unexpected command"
    exit 0
fi
[ -f "$d/$f.out" ] && cat "$d/$f.out"
if [ -f "$d/$f.rc" ]; then exit "$(cat "$d/$f.rc")"; fi
exit 0
"""

# Host samples with IPs and passwords replaced by test placeholders.
REDIS_MASTER_INFO = (
    "# Replication\r\nrole:master\r\nconnected_slaves:1\r\n"
    "slave0:ip=2.2.2.2,port=30000,state=online,offset=1089500468,lag=0\r\n"
    "master_failover_state:no-failover\r\n"
)
REDIS_CONFIG = "rdbchecksum\nyes\ndaemonize\nyes\nio-threads-do-reads\nyes\ntimeout\n300\n"
TENDISSSD_SLAVE_CONFIG = (
    "dbfilename\ndump.rdb\nrequirepass\n{pwd}\nmasterauth\n{pwd}\nunixsocket\n\ntimeout\n300\n".format(
        pwd=FAKE_PASSWORD
    )
)
REDIS_SLAVE_INFO = (
    "# Replication\r\nrole:slave\r\nmaster_host:1.1.1.1\r\nmaster_port:30000\r\nmaster_link_status:up\r\n"
    "master_last_io_seconds_ago:1\r\nmaster_sync_in_progress:0\r\nslave_repl_offset:2932579419\r\n"
)
TENDISPLUS_MASTER_INFO = (
    "# Replication\r\nrole:master\r\nconnected_slaves:1\r\n"
    "slave0:ip=2.2.2.2,port=30000,state=online,offset=1085641,lag=0,binlog_lag=0\r\n"
    "master_repl_offset:1085641\r\n"
    "rocksdb0_slave0:ip=2.2.2.2,port=30000,dest_store_id=0,state=online,binlog_pos=108564,lag=0,binlog_lag=0\r\n"
)
TENDISPLUS_SLAVE_INFO = (
    "# Replication\r\nrole:slave\r\nmaster_host:1.1.1.1\r\nmaster_port:30000\r\nmaster_link_status:up\r\n"
    "master_last_io_seconds_ago:0\r\nmaster_last_binlog_seconds_ago:0\r\nmaster_sync_in_progress:0\r\n"
    "master_repl_offset:1085791\r\n"
    + "".join(
        "rocksdb{i}_master:ip=1.1.1.1,port=30000,src_store_id={i},state=online,fullsync_succ_times=1,"
        "binlog_pos=108579,lag=0\r\n".format(i=i)
        for i in range(10)
    )
)
TENDISPLUS_CONFIG = "allow-cross-slot\nno\naof-enabled\nno\naof-psync-num\n500\n"
TENDISSSD_MASTER_INFO = (
    "# Replication\r\nrole:master\r\nconnected_slaves:1\r\n"
    "slave0:ip=2.2.2.2,port=30000,state=online,offset=0,seq=19916728\r\n"
    "master_repl_offset:0\r\nrepl_backlog_active:0\r\nrepl_backlog_size:1048576\r\n"
)


def _storage_block(disk="port 30000\n", repl=REDIS_MASTER_INFO, mem=REDIS_CONFIG, **overrides) -> dict:
    block = {
        "conf_path": "/data/redis/30000/redis.conf",
        "conf_paths": ["/data/redis/30000/redis.conf"],
        "disk": encode_section(disk) if disk is not None else "",
        "repl": encode_section(repl) if repl is not None else "",
        "mem": encode_section(mem) if mem is not None else "",
        "mem_cmd": "confxx",
        "disk_err": "",
        "repl_err": "",
        "mem_err": "",
    }
    block.update(overrides)
    return block


class _StorageHostSim:
    """Temp config tree + stub redis-cli for running the storage_conf snippet under bash."""

    def __init__(self, root):
        self.root = root
        self.stub_dir = root / "stub"
        self.stub_dir.mkdir()
        self.redis_cli = root / "redis-cli"
        self.redis_cli.write_text(_STUB_REDIS_CLI)
        self.redis_cli.chmod(0o755)
        self.data_dirs = [root / "data1", root / "data"]

    def write_conf(self, data_dir: str, port: int, name: str, content: str):
        conf = self.root / data_dir / "redis" / str(port) / name
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(content)
        return conf

    def require_pass(self, port: int, password: str):
        port_dir = self.stub_dir / str(port)
        port_dir.mkdir(exist_ok=True)
        (port_dir / "require_pass").write_bytes(password.encode())

    def answer(
        self, port: int, kind: str, out: str = "", rc: int = None, warning: bool = False, echo_cmd: bool = False
    ):
        port_dir = self.stub_dir / str(port)
        port_dir.mkdir(exist_ok=True)
        (port_dir / "{}.out".format(kind)).write_bytes(out.encode())
        if rc is not None:
            (port_dir / "{}.rc".format(kind)).write_text(str(rc))
        if warning:
            (port_dir / "warning").write_text("1")
        if echo_cmd:
            (port_dir / "echo_cmd").write_text("1")

    def calls(self):
        log = self.stub_dir / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def host_calls(self):
        log = self.stub_dir / "host_calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def run(self, ports, cwd=None, ip="1.1.1.1", redis_cli=None):
        cli_path = str(self.redis_cli) if redis_cli is None else redis_cli
        script = CONF_CHECK_SCRIPT_HEADER + build_storage_conf_check_snippet(
            ports,
            ip=ip,
            redis_cli=cli_path,
            data_dirs=[str(d) for d in self.data_dirs],
        )
        script_path = self.root / "job.sh"
        script_path.write_text(script)
        env = {k: v for k, v in os.environ.items() if k != "REDIS_DATA_DIR"}
        env["STUB_DIR"] = str(self.stub_dir)
        proc = subprocess.run(
            [SYSTEM_BASH, str(script_path)],
            cwd=str(cwd or self.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        stdout = proc.stdout + proc.stderr
        blocks = {}
        for match in CONFCHK_PATTERN.finditer(stdout):
            assert match.group("checker") == "storage_conf"
            blocks[int(match.group("port"))] = json.loads(match.group("body"))
        return stdout, blocks


@pytest.mark.skipif(not HOST_TOOLS_AVAILABLE, reason="bash/gzip/base64 required")
class TestStorageConfHostSnippet:
    def test_snippet_embeds_numeric_ports_only(self):
        snippet = build_storage_conf_check_snippet([30000, "30001", "bad"], ip="1.1.1.1")
        assert '__dbm_scc_port "30000"' in snippet and '__dbm_scc_port "30001"' in snippet
        assert "__DBM_SCC_HOST_IP=1.1.1.1" in snippet
        assert "redis-cmd.sh" not in snippet and "bad" not in snippet and "python" not in snippet
        assert build_storage_conf_check_snippet([]) == ""

    def test_payload_decodes_with_include_order_and_no_credentials(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf(
            "data", 30000, "redis.conf", "bind 1.1.1.1\ninclude instance.conf\ntimeout 300\n# requirepass old\n"
        )
        sim.write_conf(
            "data",
            30000,
            "instance.conf",
            'timeout 0\nrequirepass "{pwd}"\n  MasterAuth {pwd}\nuser default on >{pwd} ~* +@all\n'
            "rename-command flushall cleanall\n".format(pwd=FAKE_PASSWORD),
        )
        sim.require_pass(30000, FAKE_PASSWORD)
        sim.answer(30000, "info", REDIS_MASTER_INFO, warning=True, echo_cmd=True)
        sim.answer(30000, "confxx", TENDISSSD_SLAVE_CONFIG, warning=True, echo_cmd=True)

        stdout, blocks = sim.run([30000])

        assert FAKE_PASSWORD not in stdout
        assert " -a " not in stdout
        assert "Warning: Using a password" not in stdout
        block = blocks[30000]
        assert block["conf_path"] == str(tmp_path / "data" / "redis" / "30000" / "redis.conf")
        assert block["disk_err"] == block["repl_err"] == block["mem_err"] == ""
        assert block["mem_cmd"] == "confxx"
        assert decode_section(block["disk"]) == "bind 1.1.1.1\ntimeout 0\ntimeout 300\n"
        assert decode_section(block["repl"]) == REDIS_MASTER_INFO
        assert decode_section(block["mem"]).split("\n")[:-1] == [
            "dbfilename",
            "dump.rdb",
            "unixsocket",
            "",
            "timeout",
            "300",
        ]

    def test_wildcard_reaches_wrapper_unexpanded(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        workdir = tmp_path / "cwd"
        workdir.mkdir()
        (workdir / "Changelog").write_text("x")
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n")
        sim.answer(30000, "info", REDIS_MASTER_INFO)
        sim.answer(30000, "confxx", REDIS_CONFIG)

        _stdout, blocks = sim.run([30000], cwd=workdir)

        assert "30000|confxx get *" in sim.calls()
        assert (sim.stub_dir / "argc.log").read_text().splitlines() == ["2", "3"]
        assert decode_section(blocks[30000]["mem"]) == REDIS_CONFIG

    def test_redis_cli_not_found_reports_fixed_token(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n")

        _stdout, blocks = sim.run([30000], redis_cli=str(tmp_path / "missing-redis-cli"))

        assert blocks[30000]["disk_err"] == ""
        assert (blocks[30000]["repl_err"], blocks[30000]["repl"]) == ("redis_cli_not_found", "")
        assert (blocks[30000]["mem_err"], blocks[30000]["mem"]) == ("redis_cli_not_found", "")

    def test_falls_back_to_config_get_only_on_unknown_command(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        for port in (30000, 30001):
            sim.write_conf("data", port, "redis.conf", "port {}\n".format(port))
            sim.answer(port, "info", REDIS_MASTER_INFO)
            sim.answer(port, "config", REDIS_CONFIG)
        sim.answer(30000, "confxx", "ERR unknown command 'confxx', with args beginning with: 'get' '*' \n")
        sim.answer(
            30001, "confxx", "ERR Unknown subcommand or wrong number of arguments for 'get'. Try CONFXX HELP.\n"
        )

        stdout, blocks = sim.run([30000, 30001])

        assert (blocks[30000]["mem_cmd"], blocks[30000]["mem_err"]) == ("config", "")
        assert decode_section(blocks[30000]["mem"]) == REDIS_CONFIG
        assert (blocks[30001]["mem_err"], blocks[30001]["mem"]) == ("redis_cmd_failed", "")
        assert "30001|config get *" not in sim.calls()
        assert "Unknown subcommand" not in stdout

    def test_data_dir_probing_and_missing_conf_skips_cli(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf("data1", 30000, "redis.conf", "port 30000\n")
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n")
        for port in (30000, 30001):
            sim.answer(port, "info", REDIS_MASTER_INFO)
            sim.answer(port, "confxx", REDIS_CONFIG)

        _stdout, blocks = sim.run([30000, 30001])

        assert blocks[30000]["conf_path"] == str(tmp_path / "data1" / "redis" / "30000" / "redis.conf")
        assert len(blocks[30000]["conf_paths"]) == 2
        b_miss = blocks[30001]
        assert (b_miss["disk_err"], b_miss["repl_err"], b_miss["mem_err"]) == (
            "conf_not_found",
            "conf_not_found",
            "conf_not_found",
        )
        assert (b_miss["disk"], b_miss["repl"], b_miss["mem"], b_miss["conf_paths"]) == ("", "", "", [])
        assert not any(c.startswith("30001|") for c in sim.calls())

    def test_symlinked_data_dirs_are_not_ambiguous(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n")
        (tmp_path / "data1").symlink_to(tmp_path / "data")
        sim.answer(30000, "info", REDIS_MASTER_INFO)
        sim.answer(30000, "confxx", REDIS_CONFIG)

        _stdout, blocks = sim.run([30000])
        assert len(blocks[30000]["conf_paths"]) == 1

    def test_failures_yield_only_reason_tokens(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        answers = {
            30000: ("", 124, "redis_cmd_timeout"),
            30001: ("", None, "redis_cmd_empty"),
            30002: ("NOAUTH Authentication required.\n", None, "redis_cmd_failed"),
            30003: ("partial output\n", 1, "redis_cmd_failed"),
        }
        for port, (out, rc, _err) in answers.items():
            sim.write_conf("data", port, "redis.conf", "port {}\n".format(port))
            sim.answer(port, "confxx", REDIS_CONFIG)
            sim.answer(port, "info", out, rc=rc)

        stdout, blocks = sim.run(list(answers))

        for port, (_out, _rc, err) in answers.items():
            assert (blocks[port]["repl_err"], blocks[port]["repl"], blocks[port]["mem_err"]) == (err, "", "")
        assert "Authentication required" not in stdout and "partial output" not in stdout

    @pytest.mark.parametrize(
        "conf_line,expected_password",
        [
            ('requirepass "$70<Fake\'Pass \\"\\\\* ?[a]&>"', "$70<Fake'Pass \"\\* ?[a]&>"),
            ("requirepass 'a\\'b$70<c>d&e*f'", "a'b$70<c>d&e*f"),
            ('requirepass "-lead$70<dash"', "-lead$70<dash"),
            ('requirepass "hex\\x3c\\x3e\\x26pass"', "hex<>&pass"),
            ("requirepass $70<Bare&Pass", "$70<Bare&Pass"),
            ('requirepass "trailing space "', "trailing space "),
            ('requirepass ""', ""),
            ("# requirepass commented_out", ""),
        ],
    )
    def test_special_char_disk_passwords(self, tmp_path, conf_line, expected_password):
        sim = _StorageHostSim(tmp_path)
        workdir = tmp_path / "cwd"
        workdir.mkdir()
        (workdir / "alpha").write_text("x")
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n{}\n".format(conf_line))
        sim.require_pass(30000, expected_password)
        sim.answer(30000, "info", REDIS_MASTER_INFO, warning=bool(expected_password))
        sim.answer(30000, "confxx", REDIS_CONFIG, warning=bool(expected_password))

        stdout, blocks = sim.run([30000], cwd=workdir)

        block = blocks[30000]
        assert (block["disk_err"], block["repl_err"], block["mem_err"]) == ("", "", "")
        if expected_password:
            assert expected_password not in stdout
        assert "Warning: Using a password" not in stdout

    def test_last_requirepass_across_includes_wins(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf("data", 30000, "redis.conf", 'port 30000\ninclude instance.conf\nrequirepass "new$70<pass"\n')
        sim.write_conf("data", 30000, "instance.conf", 'requirepass "oldpass"\n')
        sim.require_pass(30000, "new$70<pass")
        sim.answer(30000, "info", REDIS_MASTER_INFO, warning=True)
        sim.answer(30000, "confxx", REDIS_CONFIG, warning=True)

        stdout, blocks = sim.run([30000])
        assert (blocks[30000]["repl_err"], blocks[30000]["mem_err"]) == ("", "")
        assert "new$70<pass" not in stdout and "oldpass" not in stdout

    def test_host_ip_passed_to_cli_and_defaults_to_loopback(self, tmp_path):
        sim = _StorageHostSim(tmp_path)
        sim.write_conf("data", 30000, "redis.conf", "port 30000\n")
        sim.answer(30000, "info", REDIS_MASTER_INFO)
        sim.answer(30000, "confxx", REDIS_CONFIG)

        _stdout, blocks = sim.run([30000], ip="2.2.2.2")
        assert blocks[30000]["repl_err"] == ""
        assert "2.2.2.2|30000|info replication" in sim.host_calls()

        _stdout, blocks = sim.run([30000], ip="")
        assert blocks[30000]["repl_err"] == ""
        assert "127.0.0.1|30000|info replication" in sim.host_calls()


_GB1, _GB2, _OF2, _P = "maxmemory 1gb\n", "maxmemory 2gb\n", "slaveof 1.1.1.2 30000\n", "port 30000\n"
_NESTED = {"i.conf": _GB1, "n.conf": "include {inst}/i.conf\n" + _OF2}
_CYCLE = {"a.conf": "include b.conf\n", "b.conf": "include a.conf\ntimeout 1\n"}
_DEEP = dict({"c{}.conf".format(i): "include c{}.conf\n".format(i + 1) for i in range(9)}, **{"c9.conf": _P})

_EXPANSION_CASES = [
    ("none", _P + "# include /nowhere.conf\n\n", {}, _P + "# include /nowhere.conf\n\n"),
    (
        "absolute_in_place",
        _P + "include {inst}/i.conf\n" + _GB2,
        {"i.conf": "requirepass p1\n" + _GB1},
        _P + _GB1 + _GB2,
    ),
    ("relative", "include i.conf\n", {"i.conf": _GB1}, _GB1),
    ("quoted", 'INCLUDE "{inst}/i.conf"\n', {"i.conf": _GB1}, _GB1),
    ("nested", _P + "include n.conf\n", _NESTED, _P + _GB1 + _OF2),
    ("no_eol", "include n.conf\n" + _P, {"n.conf": "timeout 0"}, "timeout 0\n" + _P),
    ("before", _GB2 + "include i.conf\n", {"i.conf": _GB1}, _GB2 + _GB1),
]
_EXPANSION_ERROR_CASES = [
    ("cycle", "include a.conf\n", _CYCLE, ["#CONFCHK_ERR include_cycle", "timeout 1"]),
    ("unreadable", "include missing.conf\n" + _P, {}, ["#CONFCHK_ERR include_unreadable {inst}/missing.conf", _P]),
    ("glob", "include /etc/redis/*.conf\n" + _P, {}, ["#CONFCHK_ERR include_glob /etc/redis/*.conf", _P]),
    ("no_path", "include\n" + _P, {}, ["#CONFCHK_ERR include_no_path ", _P]),
    ("too_deep", "include c0.conf\n", _DEEP, ["#CONFCHK_ERR include_too_deep", "!" + _P]),
]


@pytest.mark.skipif(not HOST_TOOLS_AVAILABLE, reason="bash/gzip/base64 required")
class TestStorageConfIncludeExpansion:
    """Ported from dbactuator pkg/redisconf effective_test.go, run through the bash collector."""

    @staticmethod
    def _disk(tmp_path, main: str, extra_files) -> str:
        inst = tmp_path / "data" / "redis" / "30000"
        sim = _StorageHostSim(tmp_path)
        for name, content in extra_files.items():
            sim.write_conf("data", 30000, name, content.format(inst=inst))
        sim.write_conf("data", 30000, "redis.conf", main.format(inst=inst))
        sim.answer(30000, "info", REDIS_MASTER_INFO)
        sim.answer(30000, "confxx", REDIS_CONFIG)
        _stdout, blocks = sim.run([30000])
        return decode_section(blocks[30000]["disk"])

    @pytest.mark.parametrize("main,extra_files,expected", **table(_EXPANSION_CASES))
    def test_expansion(self, tmp_path, main, extra_files, expected):
        assert self._disk(tmp_path, main, extra_files) == expected

    @pytest.mark.parametrize("main,extra_files,expectations", **table(_EXPANSION_ERROR_CASES))
    def test_errors_are_marked(self, tmp_path, main, extra_files, expectations):
        inst = tmp_path / "data" / "redis" / "30000"
        assert_msg(self._disk(tmp_path, main, extra_files), [e.format(inst=inst) for e in expectations])


class TestStorageConfParse:
    def test_disk_directives(self):
        conf = parse_disk_conf(
            "# comment\nbind 1.1.1.1\nsave 900 1\nsave 300 10\ntimeout 0\nTimeout 300\n"
            "loadmodule /data/twemproxy-0.2.4-v29/modules/libredisbloom.so\n"
            'loadmodule "/usr/local/redis/modules/libredisjson.so" arg1\n'
            "#CONFCHK_ERR include_cycle /data/redis/30000/a.conf\n"
        )
        assert conf.directives["save"] == ["900 1", "300 10"]
        assert conf.last_value("timeout") == "300"
        assert conf.last_value("missing") is None
        assert conf.modules == ["libredisbloom.so", "libredisjson.so"]
        assert conf.include_errors == ["include_cycle /data/redis/30000/a.conf"]
        assert "#confchk_err" not in conf.directives

    @pytest.mark.parametrize(
        "disk_text,replication_of",
        [
            ("slaveof 1.1.1.1 30000\nreplicaof 2.2.2.2 30000\n", "2.2.2.2 30000"),
            ("slaveof 1.1.1.1 30000\nslaveof no one\n", ""),
            ("port 30000\n", ""),
        ],
    )
    def test_disk_effective_replication_follows_line_order(self, disk_text, replication_of):
        assert parse_disk_conf(disk_text).replication_of == replication_of

    @pytest.mark.parametrize(
        "info_text,role",
        [
            (REDIS_MASTER_INFO, "master"),
            (REDIS_SLAVE_INFO, "slave"),
            (TENDISPLUS_MASTER_INFO, "master"),
            (TENDISPLUS_SLAVE_INFO, "slave"),
            (TENDISSSD_MASTER_INFO, "master"),
        ],
    )
    def test_info_replication_samples(self, info_text, role):
        info = parse_info(info_text)
        assert info["role"] == role
        if role == "slave":
            assert (info["master_host"], info["master_port"], info["master_link_status"]) == ("1.1.1.1", "30000", "up")
        assert all(not value.endswith("\r") for value in info.values())

    def test_tendisplus_store_masters(self):
        stores = parse_store_masters(parse_info(TENDISPLUS_SLAVE_INFO))
        assert [s.store_id for s in stores] == list(range(10))
        assert {(s.address, s.state) for s in stores} == {("1.1.1.1:30000", "online")}
        assert parse_store_masters(parse_info(TENDISPLUS_MASTER_INFO)) == []
        assert parse_store_masters(parse_info(REDIS_SLAVE_INFO)) == []

    @pytest.mark.parametrize(
        "config_text,expected",
        [
            (REDIS_CONFIG, {"rdbchecksum": "yes", "daemonize": "yes", "io-threads-do-reads": "yes", "timeout": "300"}),
            (TENDISPLUS_CONFIG, {"allow-cross-slot": "no", "aof-enabled": "no", "aof-psync-num": "500"}),
            ("dbfilename\ndump.rdb\nunixsocket\n\n", {"dbfilename": "dump.rdb", "unixsocket": ""}),
            ("dbfilename\ndump.rdb\nunixsocket\n", None),
        ],
    )
    def test_config_pairs_samples(self, config_text, expected):
        assert parse_config_pairs(config_text) == expected

    def test_host_block_round_trip_and_collection_errors(self):
        data = parse_storage_host_block(
            _storage_block(
                disk="port 30000\nslaveof 1.1.1.1 30000\n", repl=TENDISPLUS_SLAVE_INFO, mem=TENDISPLUS_CONFIG
            )
        )
        assert data.section_errors == {}
        assert data.disk.replication_of == "1.1.1.1 30000"
        assert data.repl["role"] == "slave" and len(data.store_masters) == 10
        assert (data.mem["aof-psync-num"], data.mem_cmd) == ("500", "confxx")
        assert parse_storage_host_block({"error": "job_timeout"}).collection_error == "job_timeout"
        assert parse_storage_host_block(None).collection_error == "no_host_data"

    @pytest.mark.parametrize(
        "overrides,section,error",
        [
            ({"disk": None, "disk_err": "conf_not_found"}, "disk", "conf_not_found"),
            ({"disk": None}, "disk", "missing_section"),
            ({"repl": "garbage without role\n"}, "repl", "repl_unparsable"),
            ({"mem": "a\nb\nc\n"}, "mem", "mem_unpaired"),
            ({"raw_mem": "not-base64!!"}, "mem", "decode_failed"),
        ],
    )
    def test_host_block_section_errors(self, overrides, section, error):
        overrides = dict(overrides)
        raw_mem = overrides.pop("raw_mem", None)
        block = _storage_block(**overrides)
        if raw_mem is not None:
            block["mem"] = raw_mem
        data = parse_storage_host_block(block)
        assert data.section_errors == {section: error}
        assert getattr(data, section) is None


def _expected(dbconfig, cluster_enabled=False, check_databases=False):
    return resolve_expected_conf(
        dbconfig, ip="1.1.1.1", port=30000, cluster_enabled=cluster_enabled, check_databases=check_databases
    )


_PATHS_DB = {"dir": "{{redis_data_dir}}/data", "logfile": "{{redis_data_dir}}/redis.log"}
_QUOTED_DISK = 'dir "/data/redis/30000/data"\nlogfile "/data/redis/30000/redis.log"\n'
_QUOTED_MEM = {"dir": "/data/redis/30000/data", "logfile": "/data/redis/30000/redis.log"}
_DATA1_DISK = 'dir "/data1/redis/30000/data"\nlogfile /data1/redis/30000/redis.log\n'
_DATA1_MEM = {"dir": "/data1/redis/30000/data", "logfile": "/data1/redis//30000/redis.log"}
_SPEC_DB = {"repl-backlog-size": "512mb", "slave-priority": "100"}
_SPEC_DISK = "repl-backlog-size 536870912\nreplica-priority 100\n"
_SPEC_MEM = {"repl-backlog-size": "536870912", "replica-priority": "100"}
_COBL_DB = {
    "client-output-buffer-limit": "normal 256mb 512mb 300\nclient-output-buffer-limit slave 2048mb 2048mb 300"
    "\nclient-output-buffer-limit pubsub 32mb 8mb 60",
    "save": "",
}
_COBL_DISK = (
    "client-output-buffer-limit normal 256mb 512mb 300\n"
    "client-output-buffer-limit slave 2048mb 2048mb 300\n"
    "client-output-buffer-limit pubsub 32mb 8mb 60\n"
    'save ""\n'
)
_COBL_MEM = {
    "client-output-buffer-limit": "normal 268435456 536870912 300 slave 2147483648 2147483648 300 "
    "pubsub 33554432 8388608 60",
    "save": "",
}
_COBL_DB_REPLICA = {
    "client-output-buffer-limit": "normal 256mb 512mb 300\nclient-output-buffer-limit replica 2048mb 2048mb 300"
    "\nclient-output-buffer-limit pubsub 32mb 8mb 60",
    "save": "",
}
_COBL_REPLICA_DISK = (
    "client-output-buffer-limit normal 256mb 512mb 300\n"
    "client-output-buffer-limit replica 2gb 2gb 300\n"
    "client-output-buffer-limit pubsub 32mb 8mb 60\n"
    'save ""\n'
)
_T300 = {"timeout": "300"}
_RO = {"slave-read-only": "yes"}
_RO_DRIFT = "slave-read-only(dbconfig=yes, memory=no, disk=no)"
_SAVE_DRIFT = 'save(dbconfig="", memory=3600 1 300 100, disk="")'
_ABSENT_DRIFT = "timeout(dbconfig=300, memory=300, disk=<absent>)"

_COMPARE_CASES = [
    ("quoted_paths", _PATHS_DB, _QUOTED_DISK, _QUOTED_MEM, []),
    ("data1_equals_data", _PATHS_DB, _DATA1_DISK, _DATA1_MEM, []),
    ("bytes", {"hash-max-ziplist-entries": "512mb"}, "hash-max-ziplist-entries 536870912\n", {}, []),
    ("alias_and_bool", _RO, "replica-read-only yes\n", {"replica-read-only": "1"}, []),
    ("alias", {"slave-lazy-flush": "yes"}, "slave-lazy-flush yes\n", {"replica-lazy-flush": "yes"}, []),
    ("spec_bytes_and_priority_alias", _SPEC_DB, _SPEC_DISK, _SPEC_MEM, []),
    ("alias_value_drift", _RO, "replica-read-only no\n", {"replica-read-only": "no"}, [_RO_DRIFT]),
    ("timeout_drift", _T300, "timeout 300\n", {"timeout": "0"}, ["timeout(dbconfig=300, memory=0, disk=300)"]),
    ("disk_last_value_wins", _T300, "timeout 300\ntimeout 0\n", None, ["timeout(dbconfig=300, disk=0)"]),
    ("missing_on_disk", _T300, "port 30000\n", _T300, [_ABSENT_DRIFT]),
    ("startup_only_disk_match", _T300, "timeout 300\n", {}, []),
    ("startup_only_disk_drift", _T300, "timeout 1\n", {}, ["timeout(dbconfig=300, disk=1)"]),
    (
        "extra_ignored",
        {"timeout": "0"},
        "timeout 0\nio-threads 4\n",
        {"timeout": "0", "lua-replicate-commands": "1"},
        [],
    ),
    ("empty_expected_absent", {"unixsocket": ""}, "port 30000\n", {"unixsocket": ""}, []),
    ("unknown_to_both", {"repl-diskless-sync": "no"}, "port 30000\n", {}, []),
    ("multi_entry_match", _COBL_DB, _COBL_DISK, _COBL_MEM, []),
    ("multi_entry_replica_class", _COBL_DB, _COBL_REPLICA_DISK, _COBL_MEM, []),
    ("multi_entry_replica_class_memory", _COBL_DB_REPLICA, _COBL_REPLICA_DISK, _COBL_MEM, []),
    ("rewrite_renamed_lua", {"lua-time-limit": "5000"}, "busy-reply-threshold 5000\n", {"lua-time-limit": "5000"}, []),
    ("rewrite_renamed_cpulist", {"aof_rewrite_cpulist": "0-3"}, "aof-rewrite-cpulist 0-3\n", {}, []),
    ("multi_entry_save_drift", _COBL_DB, _COBL_DISK, dict(_COBL_MEM, save="3600 1 300 100"), [_SAVE_DRIFT]),
]

_TWEM_TYPE = ClusterType.TendisTwemproxyRedisInstance.value
_SSD_TYPE = ClusterType.TwemproxyTendisSSDInstance.value
_PLUS_TYPE = ClusterType.TendisPredixyTendisplusCluster.value
_SINGLE_TYPE = ClusterType.TendisRedisInstance.value
_FULL_DB = {
    "maxmemory-policy": "noeviction",
    "databases": "16",
    "slowlog-log-slower-than": "10000",
    "slowlog-max-len": "256",
    "appendonly": "yes",
    "save": "900 1\nsave 300 10",
    "timeout": "300",
    "tcp-keepalive": "60",
}
_SLOWLOG = {"slowlog-log-slower-than": ["10000"], "slowlog-max-len": ["256"]}
_POLICY = {"maxmemory-policy": ["noeviction"]}
_SAVE_ENTRIES = ["900 1", "300 10"]
_RULE_CASES = [
    ("twem_master", _TWEM_TYPE, "master", False, _FULL_DB, dict(_POLICY, **_SLOWLOG, appendonly=["no"], save=[""])),
    (
        "twem_slave",
        _TWEM_TYPE,
        "slave",
        False,
        dict(_FULL_DB, appendonly="no"),
        dict(_POLICY, **_SLOWLOG, appendonly=["yes"], save=_SAVE_ENTRIES),
    ),
    ("twem_slave_b2", _TWEM_TYPE, "slave", True, {"appendonly": "yes"}, {"appendonly": ["no"]}),
    ("twem_master_literal_without_dbconfig", _TWEM_TYPE, "master", False, {}, {"appendonly": ["no"], "save": [""]}),
    ("twem_slave_save_missing_in_dbconfig", _TWEM_TYPE, "slave", False, {}, {"appendonly": ["yes"]}),
    (
        "single_checks_databases",
        _SINGLE_TYPE,
        "master",
        False,
        {"databases": "16"},
        {"databases": ["16"], "appendonly": ["no"], "save": [""]},
    ),
    ("ssd_skips_policy_and_persistence", _SSD_TYPE, "master", False, _FULL_DB, _SLOWLOG),
    ("plus_skips_persistence", _PLUS_TYPE, "slave", False, _FULL_DB, dict(_POLICY, **_SLOWLOG)),
]

_COMPILED_IN_DB = {
    "maxmemory-policy": "noeviction",
    "slowlog-log-slower-than": "10000",
    "slowlog-max-len": "128",
    "appendonly": "no",
}
_DISK_ABSENT_CASES = [
    ("builtin_defaults_pass", _COMPILED_IN_DB, _P, dict(_COMPILED_IN_DB, appendonly="0"), None, []),
    (
        "non_default_drifts",
        {"maxmemory-policy": "volatile-lru", "slowlog-max-len": "256"},
        _P,
        {"maxmemory-policy": "volatile-lru", "slowlog-max-len": "256"},
        None,
        [
            "maxmemory-policy(dbconfig=volatile-lru, memory=volatile-lru, disk=<absent>)",
            "slowlog-max-len(dbconfig=256, memory=256, disk=<absent>)",
        ],
    ),
    (
        "memory_drift_still_reported",
        {"maxmemory-policy": "volatile-lru"},
        _P,
        {"maxmemory-policy": "noeviction"},
        {"maxmemory-policy": {"allow_disk_absent": "*"}},
        ["maxmemory-policy(dbconfig=volatile-lru, memory=noeviction, disk=<absent>)"],
    ),
    (
        "wildcard_true",
        {"maxmemory-policy": "volatile-lru"},
        _P,
        {"maxmemory-policy": "volatile-lru"},
        {"maxmemory-policy": {"allow_disk_absent": True}},
        [],
    ),
    (
        "wildcard_star_no_memory",
        {"maxmemory-policy": "noeviction"},
        _P,
        None,
        {"maxmemory-policy": {"allow_disk_absent": "*"}},
        [],
    ),
    (
        "value_list_match",
        {"maxmemory-policy": "allkeys-lru"},
        _P,
        {"maxmemory-policy": "allkeys-lru"},
        {"maxmemory-policy": {"allow_disk_absent": ["noeviction", "allkeys-lru"]}},
        [],
    ),
    (
        "value_list_miss",
        {"maxmemory-policy": "volatile-lru"},
        _P,
        {"maxmemory-policy": "volatile-lru"},
        {"maxmemory-policy": {"allow_disk_absent": ["noeviction", "allkeys-lru"]}},
        ["maxmemory-policy(dbconfig=volatile-lru, memory=volatile-lru, disk=<absent>)"],
    ),
    (
        "memory_units_normalized",
        {"repl-backlog-size": "512mb"},
        _P,
        {"repl-backlog-size": "536870912"},
        {"repl-backlog-size": {"allow_disk_absent": "512mb"}},
        [],
    ),
    ("save_strict_by_default", {"save": ""}, _P, {"save": ""}, None, ['save(dbconfig="", memory="", disk=<absent>)']),
    ("save_opt_in_empty_match", {"save": ""}, _P, {"save": ""}, {"save": {"allow_disk_absent": ""}}, []),
    (
        "save_opt_in_nonempty_drift",
        {"save": ""},
        _P,
        {"save": "3600 1"},
        {"save": {"allow_disk_absent": ""}},
        ['save(dbconfig="", memory=3600 1, disk=<absent>)'],
    ),
    (
        "present_wrong_disk_still_drifts",
        {"maxmemory-policy": "noeviction"},
        _P + "maxmemory-policy allkeys-lru\n",
        {"maxmemory-policy": "noeviction"},
        None,
        ["maxmemory-policy(dbconfig=noeviction, memory=noeviction, disk=allkeys-lru)"],
    ),
    (
        "disabled_with_false",
        {"maxmemory-policy": "noeviction"},
        _P,
        {"maxmemory-policy": "noeviction"},
        {"maxmemory-policy": {"allow_disk_absent": False}},
        ["maxmemory-policy(dbconfig=noeviction, memory=noeviction, disk=<absent>)"],
    ),
    (
        "version_alias_default_pass",
        {"commandlog-execution-slower-than": "10000"},
        _P,
        {"commandlog-execution-slower-than": "10000"},
        None,
        [],
    ),
    (
        "version_alias_non_default_drift",
        {"commandlog-execution-slower-than": "20000"},
        _P,
        {"commandlog-execution-slower-than": "20000"},
        None,
        ["commandlog-execution-slower-than(dbconfig=20000, memory=20000, disk=<absent>)"],
    ),
]


class TestStorageConfCompare:
    @pytest.mark.parametrize(
        "a,b,eq",
        [
            ('"/data/redis/30000/data"', "/data/redis/30000/data", True),
            ("yes", "1", True),
            ("no", "0", True),
            ("256mb", "268435456", True),
            ("3600 1 300 100", "3600 1 300 100", True),
            ("normal 256mb 512mb 300", "normal 268435456 536870912 300", True),
            ("10", "20", False),
            ("", '""', True),
        ],
    )
    def test_same_conf_value(self, a, b, eq):
        assert same_conf_value(a, b) is eq

    def test_cobl_rewrite_canonicalization(self):
        assert same_conf_value_for(
            "client-output-buffer-limit",
            "normal 256mb 512mb 300 slave 2048mb 2048mb 300 pubsub 32mb 8mb 60",
            "normal 256mb 512mb 300 replica 2gb 2gb 300 pubsub 32mb 8mb 60",
        )
        assert same_conf_value_for(
            "client-output-buffer-limit", "replica 2048mb 2048mb 300", "slave 2147483648 2147483648 300"
        )
        assert not same_conf_value_for("client-output-buffer-limit", "slave 2048mb 2048mb 300", "replica 1gb 2gb 300")
        assert not same_conf_value_for("timeout", "slave", "replica")

    def test_value_helpers(self):
        assert join_directive_values(["3600 1", "300 100"]) == "3600 1 300 100"
        assert join_directive_values(['"xxxxpasswd"']) == "xxxxpasswd"
        assert [parse_mem_bytes(v) for v in ("1kb", "1.5k", "100", "abc")] == [1024, 1536, 100, None]
        assert split_dbconfig_entries("save", "900 1\nsave 300 10") == ["900 1", "300 10"]
        assert split_dbconfig_entries("save", "") == [""]
        assert split_dbconfig_entries("timeout", "0") == ["0"]

    @pytest.mark.parametrize("dbconfig,disk_text,memory,drifts", **table(_COMPARE_CASES))
    def test_compare_directives(self, dbconfig, disk_text, memory, drifts):
        result = compare_directives(_expected(dbconfig), parse_disk_conf(disk_text), memory)
        assert [d.render() for d in result] == drifts

    @pytest.mark.parametrize("dbconfig,disk_text,memory,rules,drifts", **table(_DISK_ABSENT_CASES))
    def test_disk_absent_policy(self, dbconfig, disk_text, memory, rules, drifts):
        result = compare_directives(_expected(dbconfig), parse_disk_conf(disk_text), memory, directive_rules=rules)
        assert [d.render() for d in result] == drifts

    def test_placeholders_and_excluded_directives(self):
        expected = _expected(
            {
                "port": "{{port}}",
                "bind": "{{address}} 127.0.0.1",
                "cluster-enabled": "{{cluster_enabled}}",
                "dir": "{{redis_data_dir}}/data",
                "databases": "{{databases}}",
                "rocks.blockcachemb": "{{rocks_blockcachemb}}",
                "slowlog-max-len": "{{unknown_future_placeholder}}",
                "requirepass": "{{password}}x",
                "masterauth": "abc",
                "masteruser": "def",
                "primaryauth": "abc",
                "primaryuser": "def",
                "rename-command": "config confxx \nrename-command flushdb cleandb",
                "maxmemory": "1gb",
                "netiothreadnum": "4",
                "daemonize": "yes",
                "timeout": "0",
            },
            cluster_enabled=True,
            check_databases=True,
        )
        assert expected == {
            "port": ["30000"],
            "bind": ["1.1.1.1 127.0.0.1"],
            "cluster-enabled": ["yes"],
            "dir": ["/data/redis/30000/data"],
            "timeout": ["0"],
        }
        assert _expected({"databases": "16"}, check_databases=True) == {"databases": ["16"]}
        assert _expected({"appendonly": "yes"}) == {"appendonly": ["yes"]}

    def test_scope_helpers_and_merge_directive_rules(self):
        assert normalize_directive_name(" Slowlog-Log-Lower-Than ") == "slowlog-log-slower-than"
        assert normalize_whitelist(["ROLE", "slowlog-log-lower-than", " ", None]) == frozenset(
            {"role", "slowlog-log-slower-than"}
        )
        assert normalize_whitelist("save, appendonly") == frozenset({"save", "appendonly"})
        wl = normalize_whitelist(DEFAULT_STORAGE_CONF_WHITELIST)
        assert in_whitelist("commandlog-execution-slower-than", wl)
        assert not in_whitelist("timeout", wl) and not in_whitelist("loadmodule", wl)
        assert in_whitelist("timeout", frozenset({"*"}))
        assert loads_b2_module(["x.so"], ["libB2RedisModule_linux64_service30000.so"])
        assert not loads_b2_module(["redisbloom-2.6.13.so"], [], None)

        rules = merge_directive_rules(
            {
                "slowlog-log-lower-than": {"expected": "20000"},
                "appendonly": {"by_role": {"redis_slave": "no"}},
                "maxmemory-policy": {"allow_disk_absent": False},
                "timeout": {"cluster_types": ["TendisRedisInstance", "TendisCache"]},
            }
        )
        assert rules["slowlog-log-slower-than"] == {"allow_disk_absent": "10000", "expected": "20000"}
        assert "slowlog-log-lower-than" not in rules
        assert rules["appendonly"]["cluster_types"] == DEFAULT_DIRECTIVE_RULES["appendonly"]["cluster_types"]
        assert rules["appendonly"]["by_role"] == {"master": "no", "slave": "no"}
        assert rules["maxmemory-policy"]["allow_disk_absent"] is False
        assert rules["maxmemory-policy"]["exclude_cluster_types"] == ["TwemproxyTendisSSDInstance"]
        assert rules["timeout"]["cluster_types"] == [ClusterType.TendisRedisInstance.value, "TendisCache"]
        assert DEFAULT_DIRECTIVE_RULES["appendonly"]["by_role"] == {"master": "no", "slave": "yes"}

    @pytest.mark.parametrize("cluster_type,role,has_b2,dbconfig,expected", **table(_RULE_CASES))
    def test_resolve_expected_conf_rules(self, cluster_type, role, has_b2, dbconfig, expected):
        result = resolve_expected_conf(
            dbconfig,
            ip="1.1.1.1",
            port=30000,
            cluster_enabled=False,
            cluster_type=cluster_type,
            role=role,
            has_b2_module=has_b2,
            whitelist=DEFAULT_STORAGE_CONF_WHITELIST,
        )
        assert result == expected

    def test_resolve_expected_conf_custom_rules_and_aliases(self):
        kwargs = dict(ip="1.1.1.1", port=30000, cluster_enabled=False, cluster_type=_TWEM_TYPE)
        custom = {"whitelist": ["timeout"], "directive_rules": {"timeout": {"by_role": {"master": "300"}}}}
        dbconfig = {"timeout": "0", "maxmemory-policy": "noeviction"}
        assert (
            resolve_expected_conf(dbconfig, role="master", **kwargs, **custom),
            resolve_expected_conf(dbconfig, role="redis_slave", **kwargs, **custom),
        ) == ({"timeout": ["300"]}, {"timeout": ["0"]})

        # Version alias custom rule is not shadowed by canonical default key
        for db_name in ("slowlog-log-slower-than", "commandlog-execution-slower-than"):
            result = resolve_expected_conf(
                {db_name: "10000"},
                whitelist=["slowlog-log-slower-than"],
                directive_rules={"commandlog-execution-slower-than": {"expected": "20000"}},
                **kwargs,
            )
            assert result == {db_name: ["20000"]}

        # Partial by_role override keeps the other role's built-in default
        partial = dict(whitelist=["appendonly"], directive_rules={"appendonly": {"by_role": {"redis_slave": "no"}}})
        assert resolve_expected_conf({"appendonly": "yes"}, role="master", **kwargs, **partial) == {
            "appendonly": ["no"]
        }
        assert resolve_expected_conf({"appendonly": "yes"}, role="slave", **kwargs, **partial) == {
            "appendonly": ["no"]
        }

        # Whitelist misspelling and alias resolution
        assert resolve_expected_conf(
            {"commandlog-execution-slower-than": "10000", "slowlog-max-len": "{{x}}"},
            whitelist=["slowlog-log-lower-than", "slowlog-max-len"],
            **kwargs,
        ) == {"commandlog-execution-slower-than": ["10000"]}


def _cluster_ctx(
    dbconfig=None,
    cluster_type=ClusterType.TendisPredixyRedisCluster.value,
    modules=(),
    unresolved=(),
    dbconfig_error="",
):
    return StorageClusterContext(
        cluster_type=cluster_type,
        major_version="Redis-7",
        dbconfig=None if dbconfig_error else ({"port": "{{port}}"} if dbconfig is None else dbconfig),
        dbconfig_error=dbconfig_error,
        expected_modules=set(modules),
        unresolved_modules=list(unresolved),
    )


def _mem(**pairs) -> str:
    return "port\n30000\n" + "".join("{}\n{}\n".format(k.replace("_", "-"), v) for k, v in pairs.items())


_BLOOM_SO, _CELL_SO = "redisbloom-2.6.13.so", "libredis_cell_0.3.1.so"
_B2_SO = "libB2RedisModule_linux64_service30000.so"
_SLAVE_DISK = _P + "slaveof 1.1.1.1 30000\n"
_OF3_DISK = _P + "slaveof 3.3.3.3 30000\n"
_BLOOM_DISK = _P + "loadmodule /usr/local/redis/modules/" + _BLOOM_SO + "\n"
_CELL_DISK = _P + "loadmodule /usr/local/redis/modules/" + _CELL_SO + "\n"
_B2_SLAVE_BLOCK = {
    "disk": _SLAVE_DISK + "appendonly no\nloadmodule /home/mysql/redis_modules/" + _B2_SO + "\n",
    "mem": _mem(appendonly="no"),
}
_LINK_DOWN = REDIS_SLAVE_INFO.replace("master_link_status:up", "master_link_status:down")
_STORE3_DOWN = TENDISPLUS_SLAVE_INFO.replace("src_store_id=3,state=online", "src_store_id=3,state=connecting")
_MODULE_MSGS = ["missing_on_disk=['" + _BLOOM_SO + "']", "unexpected_on_disk=['" + _CELL_SO + "']"]
_POLICY_MSG = "[conf] maxmemory-policy(dbconfig=noeviction, memory=allkeys-lru, disk=noeviction)"
_BOTH_PATHS = ["/data1/redis/30000/redis.conf", "/data/redis/30000/redis.conf"]
_CYCLE_ERR = "include_cycle /data/redis/30000/a.conf"
_MANY = ["x-directive-{:02d}".format(i) for i in range(25)]
_MANY_DISK = _P + "".join("{} no\n".format(name) for name in _MANY)
_PLUS = {"cluster_type": _PLUS_TYPE}
_TWEM = {"cluster_type": _TWEM_TYPE}
_POLICY_CTX = {"dbconfig": {"port": "{{port}}", "maxmemory-policy": "noeviction"}}
_POLICY_BLOCK = {"disk": _P + "maxmemory-policy noeviction\n", "mem": "port\n30000\nmaxmemory-policy\nallkeys-lru\n"}

_CHECKER_CASES = [
    ("master_ok", "master", {}, {}, NORMAL, ["1.1.1.1:30000"]),
    (
        "master_running_as_slave",
        "master",
        {},
        {"repl": REDIS_SLAVE_INFO},
        ABNORMAL,
        ["meta=redis_master, actual=slave"],
    ),
    (
        "slave_of_wrong_master",
        "slave",
        {},
        {"master": "3.3.3.3:30000", "disk": _OF3_DISK},
        ABNORMAL,
        ["expected_master=3.3.3.3:30000, memory_master=1.1.1.1:30000"],
    ),
    ("slave_link_down", "slave", {}, {"repl": _LINK_DOWN}, ABNORMAL, ["master_link_status=down"]),
    ("slave_without_meta_master", "slave", {}, {"master": ""}, ABNORMAL, ["StorageInstanceTuple"]),
    ("plus_stores_online", "slave", _PLUS, {"disk": _P, "repl": TENDISPLUS_SLAVE_INFO}, NORMAL, []),
    (
        "plus_store_down",
        "slave",
        _PLUS,
        {"disk": _P, "repl": _STORE3_DOWN},
        ABNORMAL,
        ["rocksdb3_master=1.1.1.1:30000(state=connecting)", "!rocksdb2_master"],
    ),
    ("master_with_disk_slaveof", "master", {}, {"disk": _OF3_DISK}, ABNORMAL, ["[repl-disk]", "3.3.3.3:30000"]),
    ("master_slaveof_no_one", "master", {}, {"disk": _P + "slaveof no one\n"}, NORMAL, []),
    ("twem_slave_slaveof", "slave", _TWEM, {}, NORMAL, []),
    ("twem_slave_replicaof", "slave", _TWEM, {"disk": _P + "replicaof 1.1.1.1 30000\n"}, NORMAL, []),
    ("twem_slave_replicaof_quoted", "slave", _TWEM, {"disk": _P + 'replicaof "1.1.1.1" 30000\n'}, NORMAL, []),
    ("twem_slave_disk_absent", "slave", _TWEM, {"disk": _P}, ABNORMAL, ["disk_master=<absent>"]),
    ("twem_slave_disk_wrong", "slave", _TWEM, {"disk": _OF3_DISK}, ABNORMAL, ["disk_master=3.3.3.3:30000"]),
    ("cluster_slave_skips_disk", "slave", {}, {"disk": _P}, NORMAL, []),
    (
        "modules_match",
        "master",
        {"dbconfig": {"port": "{{port}}", "loadmodule": "redisbloom"}, "modules": [_BLOOM_SO]},
        {"disk": _BLOOM_DISK},
        NORMAL,
        [],
    ),
    (
        "module_missing_and_unexpected",
        "master",
        {"modules": [_BLOOM_SO]},
        {"disk": _CELL_DISK},
        ABNORMAL,
        _MODULE_MSGS,
    ),
    ("module_unresolved", "master", {"unresolved": ["unknown_mod"]}, {}, ABNORMAL, ["unknown_mod"]),
    ("conf_drift", "master", _POLICY_CTX, _POLICY_BLOCK, ABNORMAL, [_POLICY_MSG]),
    (
        "several_failures_capped",
        "slave",
        dict(_TWEM, dbconfig=dict({name: "yes" for name in _MANY}, port="{{port}}"), modules=["m.so"]),
        {"disk": _MANY_DISK},
        ABNORMAL,
        ["[repl-disk]", "[module] missing_on_disk=['m.so']", "x-directive-19(", "!x-directive-20(", "... and 5 more"],
    ),
    ("no_host_data", "master", {}, None, ABNORMAL, ["no_host_data", "![conf]"]),
    (
        "repl_timeout_keeps_disk",
        "master",
        {"dbconfig": {"port": "{{port}}", "timeout": "300"}},
        {"disk": _P + "timeout 0\n", "repl": None, "repl_err": "redis_cmd_timeout"},
        ABNORMAL,
        ["[collect] repl=redis_cmd_timeout", "timeout(dbconfig=300"],
    ),
    (
        "redis_cli_not_found",
        "master",
        {},
        {"repl": None, "mem": None, "repl_err": "redis_cli_not_found", "mem_err": "redis_cli_not_found"},
        ABNORMAL,
        ["[collect] mem=redis_cli_not_found; [collect] repl=redis_cli_not_found"],
    ),
    ("conf_in_both_data_dirs", "master", {}, {"conf_paths": _BOTH_PATHS}, ABNORMAL, _BOTH_PATHS),
    ("include_error", "master", {}, {"disk": _P + "#CONFCHK_ERR " + _CYCLE_ERR + "\n"}, ABNORMAL, [_CYCLE_ERR]),
    ("dbconfig_unavailable", "master", {"dbconfig_error": "dbconfig timeout"}, {}, ABNORMAL, ["dbconfig timeout"]),
    ("missing_cluster_context", "master", "missing", {}, ABNORMAL, ["[conf]"]),
]

# Focused evaluate-layer scope wiring & allow_disk_absent smoke cases (rule matrix lives in TestStorageConfCompare)
_SCOPE_CASES = [
    (
        "default_skips_non_whitelisted",
        "master",
        {"dbconfig": {"port": "{{port}}", "timeout": "300", "tcp-keepalive": "60"}},
        {"disk": _P + "timeout 0\ntcp-keepalive 0\n", "mem": _mem(timeout=0, tcp_keepalive=0)},
        None,
        NORMAL,
        ["![conf]"],
    ),
    (
        "default_skips_loadmodule",
        "master",
        {"modules": [_BLOOM_SO]},
        {"disk": _CELL_DISK},
        None,
        NORMAL,
        ["![module]"],
    ),
    (
        "default_checks_role",
        "master",
        {},
        {"repl": REDIS_SLAVE_INFO},
        None,
        ABNORMAL,
        ["meta=redis_master, actual=slave"],
    ),
    ("policy_checked_on_twem", "master", dict(_TWEM, **_POLICY_CTX), _POLICY_BLOCK, None, ABNORMAL, [_POLICY_MSG]),
    (
        "cache_slave_b2_from_disk",
        "slave",
        dict(_TWEM, dbconfig={"port": "{{port}}", "appendonly": "yes"}),
        _B2_SLAVE_BLOCK,
        None,
        NORMAL,
        ["![module]"],
    ),
    (
        "custom_rule_and_no_role",
        "master",
        {"dbconfig": {"port": "{{port}}", "timeout": "0"}},
        {"disk": _P + "timeout 0\n", "mem": _mem(timeout=0), "repl": REDIS_SLAVE_INFO},
        {"whitelist": ["timeout"], "directive_rules": {"timeout": {"by_role": {"master": "300"}}}},
        ABNORMAL,
        ["timeout(dbconfig=300, memory=0, disk=0)", "![role]"],
    ),
    ("check_role_false", "master", {}, {"repl": REDIS_SLAVE_INFO}, {"check_role": False}, NORMAL, ["![role]"]),
    (
        "check_loadmodule_true",
        "master",
        {"modules": [_BLOOM_SO]},
        {"disk": _CELL_DISK},
        {"check_loadmodule": True},
        ABNORMAL,
        _MODULE_MSGS,
    ),
    (
        "whitelisted_loadmodule",
        "master",
        {"modules": [_BLOOM_SO]},
        {"disk": _CELL_DISK},
        {"whitelist": ["role", "loadmodule"]},
        ABNORMAL,
        _MODULE_MSGS,
    ),
    (
        "disk_absent_builtin_default_smoke",
        "master",
        _POLICY_CTX,
        {"mem": _mem(maxmemory_policy="noeviction")},
        None,
        NORMAL,
        [],
    ),
    (
        "disk_absent_disabled_smoke",
        "master",
        _POLICY_CTX,
        {"mem": _mem(maxmemory_policy="noeviction")},
        {"directive_rules": {"maxmemory-policy": {"allow_disk_absent": False}}},
        ABNORMAL,
        ["maxmemory-policy(dbconfig=noeviction, memory=noeviction, disk=<absent>)"],
    ),
    (
        "disk_absent_save_strict_smoke",
        "master",
        dict(_TWEM, dbconfig={"port": "{{port}}", "save": "900 1"}),
        {"mem": _mem(save="")},
        None,
        ABNORMAL,
        ['save(dbconfig="", memory="", disk=<absent>)'],
    ),
    (
        "io_threads_warning_only",
        "master",
        {"dbconfig": {"port": "{{port}}", "io-threads": "4"}},
        {"disk": _P + "io-threads 2\n", "mem": _mem(**{"io-threads": 2})},
        {"whitelist": ["role", "io-threads"], "directive_rules": {"io-threads": {"severity": "warn"}}},
        WARNING,
        ["配置预警", "[conf] io-threads(dbconfig=4, memory=2, disk=2)", "![warn]"],
    ),
    (
        "mixed_warning_and_abnormal_escalates",
        "master",
        dict(_TWEM, dbconfig={"port": "{{port}}", "io-threads": "4", "appendonly": "no"}),
        {"disk": _P + "io-threads 2\nappendonly yes\n", "mem": _mem(**{"io-threads": 2, "appendonly": "yes"})},
        {
            "whitelist": ["role", "io-threads", "appendonly"],
            "directive_rules": {"io-threads": {"severity": "warning"}},
        },
        ABNORMAL,
        [
            "配置异常",
            "[conf] appendonly(dbconfig=no, memory=yes, disk=yes)",
            "[warn][conf] io-threads(dbconfig=4, memory=2, disk=2)",
        ],
    ),
    (
        "loadmodule_warning_only",
        "master",
        {"modules": [_BLOOM_SO]},
        {"disk": _CELL_DISK},
        {"whitelist": ["role", "loadmodule"], "directive_rules": {"loadmodule": {"severity": "warning"}}},
        WARNING,
        ["配置预警", "[module]"],
    ),
    (
        "role_warning_only",
        "master",
        {"dbconfig": {"port": "{{port}}"}},
        {"repl": REDIS_SLAVE_INFO},
        {"whitelist": ["role"], "directive_rules": {"role": {"severity": "warn"}}},
        WARNING,
        ["配置预警", "[role]"],
    ),
    (
        "collection_error_overrides_warning_directives",
        "master",
        {"dbconfig": {"port": "{{port}}", "io-threads": "4"}},
        {"disk_err": "conf_not_found"},
        {"whitelist": ["io-threads"], "directive_rules": {"io-threads": {"severity": "warning"}}},
        ABNORMAL,
        ["配置异常", "[collect]"],
    ),
    (
        "invalid_severity_defaults_abnormal",
        "master",
        {"dbconfig": {"port": "{{port}}", "io-threads": "4"}},
        {"disk": _P + "io-threads 2\n", "mem": _mem(**{"io-threads": 2})},
        {"whitelist": ["io-threads"], "directive_rules": {"io-threads": {"severity": "info"}}},
        ABNORMAL,
        ["配置异常", "io-threads(dbconfig=4, memory=2, disk=2)"],
    ),
]


def _evaluate_storage(role, ctx, block, checker_config=None):
    is_slave = role == "slave"
    block = None if block is None else dict(block)
    master = (block or {}).pop("master", "1.1.1.1:30000")
    extra = {"meta_role": "redis_" + role, "expected_master": master if is_slave else ""}
    if ctx != "missing":
        extra[CLUSTER_CTX_KEY] = _cluster_ctx(**ctx)
    target = CheckTarget(cluster_id=1, bk_cloud_id=0, ip="2.2.2.2" if is_slave else "1.1.1.1", port=30000, extra=extra)
    if block is not None:
        block.setdefault("mem", "port\n30000\n")
        if is_slave:
            block.setdefault("disk", _SLAVE_DISK)
            block.setdefault("repl", REDIS_SLAVE_INFO)
        block = _storage_block(**block)
    return StorageConfChecker().evaluate(target, None, block, checker_config=checker_config)


class TestStorageConfChecker:
    @pytest.mark.parametrize("role,ctx,block,state,expectations", **table(_CHECKER_CASES))
    def test_evaluate(self, role, ctx, block, state, expectations):
        results = _evaluate_storage(role, ctx, block, checker_config={"whitelist": ["*"]})
        assert [r.state for r in results] == [state]
        assert_msg(results[0].msg, expectations)

    @pytest.mark.parametrize("role,ctx,block,checker_config,state,expectations", **table(_SCOPE_CASES))
    def test_evaluate_scope(self, role, ctx, block, checker_config, state, expectations):
        results = _evaluate_storage(role, ctx, block, checker_config=checker_config)
        assert [r.state for r in results] == [state]
        assert_msg(results[0].msg, expectations)

    def test_collect_targets_running_with_prefetched_master(self):
        storages = [
            make_fake_storage("1.1.1.1", 30000, "redis_master", inst_id=1),
            make_fake_storage("2.2.2.2", 30000, "redis_slave", inst_id=2, master=("1.1.1.1", 30000)),
            make_fake_storage(
                "3.3.3.3", 30000, "redis_slave", status="unavailable", inst_id=3, master=("1.1.1.1", 30000)
            ),
        ]
        with patch(_STORAGE_CONF_MOD + ".StorageInstanceTuple") as tuple_model:
            targets = StorageConfChecker().collect_targets(make_fake_cluster(1, storages))
        tuple_model.objects.filter.assert_not_called()
        assert [(t.ip, t.extra["meta_role"], t.extra["expected_master"]) for t in targets] == [
            ("1.1.1.1", "redis_master", ""),
            ("2.2.2.2", "redis_slave", "1.1.1.1:30000"),
        ]

    def test_collect_targets_queries_tuples_when_not_prefetched(self):
        storages = [
            make_fake_storage("1.1.1.1", 30000, "redis_master", inst_id=1, master=False),
            make_fake_storage("2.2.2.2", 30000, "redis_slave", inst_id=2, master=False),
        ]
        with patch(_STORAGE_CONF_MOD + ".StorageInstanceTuple") as tuple_model:
            tuple_model.objects.filter.return_value.values.return_value = [
                {"receiver_id": 2, "ejector__machine__ip": "1.1.1.1", "ejector__port": 30000}
            ]
            targets = StorageConfChecker().collect_targets(make_fake_cluster(1, storages))
        tuple_model.objects.filter.assert_called_once_with(receiver_id__in=[1, 2])
        assert targets[1].extra["expected_master"] == "1.1.1.1:30000"


class TestStorageConfClusterContext:
    @staticmethod
    def _target_info(cluster_id, ip):
        return {
            "cluster_id": cluster_id,
            "cluster": "cache{}.test.db".format(cluster_id),
            "cluster_type": ClusterType.TendisPredixyRedisCluster.value,
            "bk_biz_id": 1,
            "bk_cloud_id": 0,
            "checker": "storage_conf",
            "ip": ip,
            "port": 30000,
            "extra": {"meta_role": "redis_master", "expected_master": ""},
        }

    @staticmethod
    def _patch_meta(stack, dbconfig, module_rows=()):
        def meta_clusters(id__in):
            return [
                SimpleNamespace(
                    id=cid,
                    bk_biz_id=1,
                    immute_domain="cache{}.test.db".format(cid),
                    cluster_type=ClusterType.TendisPredixyRedisCluster.value,
                    major_version="Redis-7",
                )
                for cid in sorted(id__in)
            ]

        stack.enter_context(patch(_STORAGE_CONF_MOD + ".Cluster")).objects.filter.side_effect = meta_clusters
        module_model = stack.enter_context(patch(_STORAGE_CONF_MOD + ".TbRedisModuleSupport"))
        module_model.objects.filter.return_value.values_list.return_value = list(module_rows)
        query = stack.enter_context(patch(_STORAGE_CONF_MOD + ".query_cluster_dbconf_map"))
        query.side_effect = dbconfig if callable(dbconfig) else (lambda **_kw: dict(dbconfig))
        return query, module_model

    @patch(COMPONENTS + ".ingest_daily_cluster_rows")
    @patch(COMPONENTS + ".RedisReportWriter")
    def test_evaluate_loads_dbconfig_once_per_cluster(self, writer_cls, _ingest):
        target_infos = [self._target_info(cid, ip) for cid in (1, 2) for ip in ("1.1.1.1", "2.2.2.2", "3.3.3.3")]
        host_conf_data = {
            ("storage_conf", info["ip"], 30000): _storage_block(disk=_BLOOM_DISK, mem="port\n30000\n")
            for info in target_infos
        }
        with ExitStack() as stack:
            query, module_model = self._patch_meta(
                stack,
                {"port": "{{port}}", "loadmodule": "redisbloom"},
                module_rows=[("Redis-7", "redisbloom", "redisbloom-2.6.13.so")],
            )
            ok, abnormal = _evaluate_and_report([], host_conf_data, "system", target_infos=target_infos)

        assert sorted(call.kwargs["level_value"] for call in query.call_args_list) == [
            "cache1.test.db",
            "cache2.test.db",
        ]
        module_model.objects.filter.assert_called_once()
        assert (ok, abnormal) == (2, 0)
        assert all(CLUSTER_CTX_KEY not in info["extra"] for info in target_infos)
        rows = writer_cls.return_value.write_redis_reports.call_args.args[0]
        assert {row["instance"] for row in rows} == {"all"}

    @patch(COMPONENTS + ".ingest_daily_cluster_rows")
    @patch(COMPONENTS + ".RedisReportWriter")
    def test_prepare_failure_marks_targets_abnormal(self, writer_cls, _ingest):
        with patch(_STORAGE_CONF_MOD + ".Cluster") as cluster_model:
            cluster_model.objects.filter.side_effect = RuntimeError("db down")
            ok, abnormal = _evaluate_and_report(
                [],
                {("storage_conf", "1.1.1.1", 30000): _storage_block(mem="port\n30000\n")},
                "system",
                target_infos=[self._target_info(1, "1.1.1.1")],
            )
        assert (ok, abnormal) == (0, 1)
        assert "[conf]" in writer_cls.return_value.write_redis_reports.call_args.args[0][0]["msg"]

    def test_load_cluster_contexts_resolves_modules_and_errors(self):
        def dbconfig(**kwargs):
            if kwargs["level_value"] == "cache2.test.db":
                raise RuntimeError("dbconfig timeout")
            return {"loadmodule": "redisbloom, unknown_mod"}

        with ExitStack() as stack:
            self._patch_meta(stack, dbconfig, module_rows=[("Redis-7", "redisbloom", "redisbloom-2.6.13.so")])
            contexts = load_cluster_contexts({1, 2})

        assert (contexts[1].expected_modules, contexts[1].unresolved_modules) == (
            {"redisbloom-2.6.13.so"},
            ["unknown_mod"],
        )
        assert contexts[2].dbconfig is None and "dbconfig timeout" in contexts[2].dbconfig_error

    def test_load_batch_clusters_prefetches_replication_pairs(self):
        with patch(COMPONENTS + ".Cluster") as cluster_model:
            cluster_model.objects.filter.return_value.prefetch_related.return_value = []
            _load_batch_clusters([{"cluster_id": 1}])
        prefetches = cluster_model.objects.filter.return_value.prefetch_related.call_args.args
        storage = next(p for p in prefetches if p.prefetch_through == "storageinstance_set")
        nested = [getattr(lookup, "prefetch_through", lookup) for lookup in storage.queryset._prefetch_related_lookups]
        assert "as_receiver" in nested


class TestSeverityHelpers:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("warn", SEVERITY_WARNING),
            ("WARN", SEVERITY_WARNING),
            (" warning ", SEVERITY_WARNING),
            ("Warning", SEVERITY_WARNING),
            ("abnormal", SEVERITY_ABNORMAL),
            ("ABNORMAL", SEVERITY_ABNORMAL),
            (None, SEVERITY_ABNORMAL),
            ("", SEVERITY_ABNORMAL),
            ("   ", SEVERITY_ABNORMAL),
        ],
    )
    def test_normalize_severity_valid_and_empty(self, raw, expected):
        with patch(
            "backend.flow.plugins.components.collections.redis.conf_check.storage_conf_parse.logger"
        ) as mock_log:
            assert normalize_severity(raw) == expected
            mock_log.warning.assert_not_called()

    def test_normalize_severity_unrecognized_logs_and_defaults_abnormal(self):
        with patch(
            "backend.flow.plugins.components.collections.redis.conf_check.storage_conf_parse.logger"
        ) as mock_log:
            assert normalize_severity("info") == SEVERITY_ABNORMAL
            mock_log.warning.assert_called_once()
            assert "unrecognized severity" in mock_log.warning.call_args.args[0]

    @pytest.mark.parametrize(
        "severities,expected",
        [
            ([], SEVERITY_NORMAL),
            ([SEVERITY_NORMAL], SEVERITY_NORMAL),
            ([SEVERITY_WARNING], SEVERITY_WARNING),
            ([SEVERITY_WARNING, "warn"], SEVERITY_WARNING),
            ([SEVERITY_WARNING, SEVERITY_ABNORMAL], SEVERITY_ABNORMAL),
            ([SEVERITY_ABNORMAL, SEVERITY_WARNING], SEVERITY_ABNORMAL),
            ([SEVERITY_NORMAL, SEVERITY_WARNING], SEVERITY_WARNING),
        ],
    )
    def test_resolve_row_severity(self, severities, expected):
        assert resolve_row_severity(severities) == expected

    def test_compare_directives_severity_and_alias(self):
        expected = resolve_expected_conf(
            {"io-threads": "4", "slowlog-log-slower-than": "10000", "timeout": "300"},
            ip="1.1.1.1",
            port=30000,
            cluster_enabled=False,
            whitelist=["io-threads", "slowlog-log-slower-than", "timeout"],
        )
        rules = {
            "io-threads": {"severity": "warn"},
            "commandlog-execution-slower-than": {"severity": "warning"},
        }
        drifts = compare_directives(
            expected,
            parse_disk_conf("io-threads 2\ncommandlog-execution-slower-than 5000\ntimeout 0\n"),
            {"io-threads": "2", "commandlog-execution-slower-than": "5000", "timeout": "0"},
            directive_rules=rules,
        )
        by_name = {d.name: d.severity for d in drifts}
        assert by_name == {
            "io-threads": SEVERITY_WARNING,
            "slowlog-log-slower-than": SEVERITY_WARNING,
            "timeout": SEVERITY_ABNORMAL,
        }

    def test_resolve_expected_conf_skips_role_in_directive_rules(self):
        expected = resolve_expected_conf(
            {"io-threads": "4"},
            ip="1.1.1.1",
            port=30000,
            cluster_enabled=False,
            whitelist=["*"],
            directive_rules={
                "role": {"severity": "warning", "expected": "master"},
                "loadmodule": {"severity": "warn"},
            },
        )
        assert "role" not in expected
        assert "loadmodule" not in expected
        assert expected == {"io-threads": ["4"]}

    def test_resolve_subcheck_severity(self):
        rules = {"role": {"severity": "warn"}, "loadmodule": {"severity": "WARNING"}}
        assert resolve_subcheck_severity("role", rules) == SEVERITY_WARNING
        assert resolve_subcheck_severity("loadmodule", rules) == SEVERITY_WARNING
        assert resolve_subcheck_severity("role", None) == SEVERITY_ABNORMAL
