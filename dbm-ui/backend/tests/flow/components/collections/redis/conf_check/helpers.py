# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Shared constants and lightweight fixture factories for REDIS_CONF_CHECK unit tests.
"""
import base64
import gzip
import os
import shutil
from types import SimpleNamespace
from unittest.mock import MagicMock

from backend.db_meta.enums import ClusterType
from backend.db_report.enums import ReportStateType

ABNORMAL = ReportStateType.ABNORMAL.value
WARNING = ReportStateType.WARNING.value
NORMAL = ReportStateType.NORMAL.value
FAKE_PASSWORD = "FakePass_For_Test_Only"
COMPONENTS = "backend.flow.plugins.components.collections.redis.conf_check.components"

# Prefer the system bash (3.2 on macOS) so on-host snippets' bash 3.2 compatibility is exercised.
SYSTEM_BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash")
HOST_TOOLS_AVAILABLE = bool(SYSTEM_BASH and shutil.which("bash") and shutil.which("gzip") and shutil.which("base64"))


def decode_section(value: str) -> str:
    return gzip.decompress(base64.b64decode(value)).decode()


def encode_section(text: str) -> str:
    return base64.b64encode(gzip.compress(text.encode())).decode()


def assert_msg(msg: str, expectations) -> None:
    """Each expectation must be a substring of msg; a leading '!' means it must not be."""
    for text in expectations:
        assert (text[1:] not in msg) if text.startswith("!") else (text in msg), (text, msg)


def table(cases) -> dict:
    """Rows are (id, *values); returns pytest.mark.parametrize kwargs."""
    return {"argvalues": [c[1:] for c in cases], "ids": [c[0] for c in cases]}


def make_fake_storage(
    ip: str,
    port: int = 30000,
    role: str = "redis_master",
    status: str = "running",
    inst_id: int = None,
    master=None,
):
    """Build a lightweight StorageInstance stub.

    ``master``: (ip, port) prefetched pair, None = prefetched empty, False = not prefetched.
    """
    pairs = []
    if master:
        pairs = [SimpleNamespace(ejector=SimpleNamespace(machine=SimpleNamespace(ip=master[0]), port=master[1]))]
    return SimpleNamespace(
        id=port if inst_id is None else inst_id,
        port=port,
        status=status,
        instance_role=role,
        machine=SimpleNamespace(ip=ip),
        as_receiver=SimpleNamespace(all=lambda: pairs),
        _prefetched_objects_cache={} if master is False else {"as_receiver": pairs},
    )


def make_fake_cluster(
    cluster_id: int,
    storages,
    domain: str = "",
    cluster_type: str = None,
    bk_biz_id: int = 100,
    bk_cloud_id: int = 0,
    major_version: str = "Redis-6",
):
    """Build a lightweight Cluster stub with prefetched storage instances."""
    immute_domain = domain or "cache{}.test.db".format(cluster_id)
    return SimpleNamespace(
        id=cluster_id,
        name=immute_domain.split(".")[0],
        immute_domain=immute_domain,
        cluster_type=cluster_type or ClusterType.TendisRedisInstance.value,
        bk_biz_id=bk_biz_id,
        bk_cloud_id=bk_cloud_id,
        major_version=major_version,
        _prefetched_objects_cache={"storageinstance_set": storages, "proxyinstance_set": []},
        storageinstance_set=SimpleNamespace(all=lambda: storages),
        proxyinstance_set=MagicMock(all=MagicMock(return_value=[])),
    )
