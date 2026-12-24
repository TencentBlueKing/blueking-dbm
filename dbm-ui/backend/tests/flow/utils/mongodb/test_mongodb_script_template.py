# -*- coding: utf-8 -*-
import json
import shutil
import subprocess

import pytest

from backend.flow.utils.mongodb.mongodb_script_template import mongo_extra_manager_user_create_js_script

RESULT_MARKER = "__RESULT__:"


def _run_extra_user_script(version: str, existing_users=None):
    existing = set(existing_users or [])
    script = (
        mongo_extra_manager_user_create_js_script.replace("{{appdba_pwd}}", "p_appdba")
        .replace("{{monitor_pwd}}", "p_monitor")
        .replace("{{appmonitor_pwd}}", "p_appmonitor")
    )
    harness = f"""
const created = [];
const existing = new Set({json.dumps(sorted(existing))});
let db = {{
  getSiblingDB() {{ return db; }},
  version() {{ return {json.dumps(version)}; }},
  system: {{ users: {{ count(q) {{ return existing.has(q._id) ? 1 : 0; }} }} }},
  createUser(doc) {{ created.push({{ op: 'createUser', doc: JSON.parse(JSON.stringify(doc)) }}); }},
  addUser(doc) {{ created.push({{ op: 'addUser', doc: JSON.parse(JSON.stringify(doc)) }}); }},
}};
{script}
console.log({json.dumps(RESULT_MARKER)} + JSON.stringify(created));
"""
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, f"node failed (rc={proc.returncode}): {proc.stderr}"
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(RESULT_MARKER):
            return json.loads(line[len(RESULT_MARKER) :])
    raise AssertionError(f"result marker not found in stdout: {proc.stdout!r}")


def test_mongo_extra_manager_user_create_script_contains_direct_shard_operations():
    script = mongo_extra_manager_user_create_js_script
    assert "if (float_main >= 8.0)" in script
    assert "{role:'directShardOperations',db:'admin'}" in script
    assert "user:'monitor',pwd:'{{monitor_pwd}}'" in script
    assert "user:'appmonitor',pwd:'{{appmonitor_pwd}}'" in script


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize(
    ("version", "expect_direct_shard_ops"),
    [
        ("4.4.29", False),
        ("7.0.14", False),
        ("8.0.12", True),
        ("8.2.0", True),
    ],
)
def test_mongo_extra_manager_user_create_script_roles_by_version(version, expect_direct_shard_ops):
    calls = _run_extra_user_script(version)
    users = {c["doc"]["user"]: c for c in calls}

    base_monitor_roles = [
        {"role": "backup", "db": "admin"},
        {"role": "clusterMonitor", "db": "admin"},
        {"role": "readAnyDatabase", "db": "admin"},
        {"role": "hostManager", "db": "admin"},
    ]
    expected_monitor_roles = list(base_monitor_roles)
    if expect_direct_shard_ops:
        expected_monitor_roles.append({"role": "directShardOperations", "db": "admin"})

    assert users["monitor"]["op"] == "createUser"
    assert users["monitor"]["doc"]["roles"] == expected_monitor_roles
    assert users["appmonitor"]["op"] == "createUser"
    assert users["appmonitor"]["doc"]["roles"] == expected_monitor_roles
    assert {"role": "directShardOperations", "db": "admin"} not in users["appdba"]["doc"]["roles"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_mongo_extra_manager_user_create_script_skips_existing_users():
    calls = _run_extra_user_script("8.0.12", existing_users=["admin.monitor", "admin.appmonitor"])
    created_users = [c["doc"]["user"] for c in calls]
    assert created_users == ["appdba"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_mongo_extra_manager_user_create_script_legacy_add_user():
    calls = _run_extra_user_script("2.4.14")
    users = {c["doc"]["user"]: c for c in calls}
    assert users["monitor"]["op"] == "addUser"
    assert users["appmonitor"]["op"] == "addUser"
    assert "directShardOperations" not in users["monitor"]["doc"]["roles"]
    assert "directShardOperations" not in users["appmonitor"]["doc"]["roles"]
