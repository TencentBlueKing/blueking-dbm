# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import pytest

import backend.flow.engine.bamboo.scene.redis.atom_jobs.redis_makesync as makesync_mod
from backend.db_meta.enums import ClusterType
from backend.flow.consts import SyncType
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs
from backend.ticket.constants import TicketType


class _RecorderSubBuilder:
    def __init__(self, root_id=None, data=None):
        self.root_id = root_id
        self.data = data
        self.acts = []
        self.sub_name = None

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.acts.append({"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs, **extra})

    def build_sub_process(self, sub_name):
        self.sub_name = sub_name
        return self


@pytest.mark.parametrize(
    "cluster_type,expected",
    [
        (ClusterType.TendisPredixyTendisplusInstance.value, True),
        (ClusterType.TendisTwemproxyRedisInstance.value, False),
        (ClusterType.TendisRedisInstance.value, False),
        (ClusterType.TendisPredixyTendisplusCluster.value, False),
        (ClusterType.TwemproxyTendisSSDInstance.value, False),
    ],
)
def test_need_clean_before_replicate(cluster_type, expected):
    act_kwargs = ActKwargs()
    act_kwargs.cluster = {"cluster_type": cluster_type}
    assert makesync_mod._need_clean_before_replicate(act_kwargs) is expected


class _StubGetFileList:
    def __init__(self, *args, **kwargs):
        pass

    def redis_actuator(self):
        return ["dbactuator_redis"]


@pytest.mark.parametrize(
    "cluster_type,ticket_type,sync_type,expected_is_clean",
    [
        (
            ClusterType.TendisPredixyTendisplusInstance.value,
            TicketType.REDIS_CLUSTER_ADD_SLAVE.value,
            SyncType.SYNC_MS.value,
            True,
        ),
        (
            ClusterType.TendisPredixyTendisplusInstance.value,
            TicketType.REDIS_CLUSTER_AUTOFIX.value,
            SyncType.SYNC_MS.value,
            True,
        ),
        (
            ClusterType.TendisPredixyTendisplusInstance.value,
            TicketType.REDIS_CLUSTER_CUTOFF.value,
            SyncType.SYNC_MMS.value,
            True,
        ),
        (
            ClusterType.TendisTwemproxyRedisInstance.value,
            TicketType.REDIS_CLUSTER_ADD_SLAVE.value,
            SyncType.SYNC_MS.value,
            False,
        ),
        (
            ClusterType.TendisRedisInstance.value,
            TicketType.REDIS_CLUSTER_CUTOFF.value,
            SyncType.SYNC_MMS.value,
            False,
        ),
    ],
)
def test_makesync_sets_is_clean_on_ms_link(monkeypatch, cluster_type, ticket_type, sync_type, expected_is_clean):
    monkeypatch.setattr(makesync_mod, "SubBuilder", _RecorderSubBuilder)
    monkeypatch.setattr(makesync_mod.AppCache, "get_app_attr", lambda bk_biz_id, attr: "test_app")
    monkeypatch.setattr(makesync_mod, "GetFileList", _StubGetFileList)

    sub_kwargs = ActKwargs()
    sub_kwargs.cluster = {
        "bk_biz_id": 1,
        "bk_cloud_id": 0,
        "cluster_name": "demo",
        "cluster_type": cluster_type,
        "immute_domain": "tendisplus.demo.dbm.db",
    }
    params = {
        "sync_type": sync_type,
        "origin_1": "1.1.1.1",
        "origin_2": "1.1.1.2",
        "sync_dst1": "2.2.2.2",
        "sync_dst2": "3.3.3.3",
        "ins_link": [
            {"origin_1": "30000", "origin_2": "30000", "sync_dst1": "30000", "sync_dst2": "30000"},
            {"origin_1": "30001", "origin_2": "30001", "sync_dst1": "30001", "sync_dst2": "30001"},
        ],
    }

    sub_proc = makesync_mod.RedisMakeSyncAtomJob(
        root_id="root-1",
        ticket_data={"ticket_type": ticket_type},
        sub_kwargs=sub_kwargs,
        params=params,
    )

    replica_acts = [
        act
        for act in sub_proc.acts
        if act["kwargs"].get("get_redis_payload_func") == RedisActPayload.get_redis_batch_replicate.__name__
    ]
    expected_act_count = 2 if sync_type in (SyncType.SYNC_MMS.value, SyncType.SYNC_SMS.value) else 1
    assert len(replica_acts) == expected_act_count
    for act in replica_acts:
        ms_link = act["kwargs"]["cluster"]["ms_link"]
        assert len(ms_link) == 2
        assert all(pair["is_clean"] is expected_is_clean for pair in ms_link)
