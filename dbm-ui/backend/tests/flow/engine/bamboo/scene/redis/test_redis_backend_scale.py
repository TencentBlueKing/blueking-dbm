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

import backend.flow.engine.bamboo.scene.redis.atom_jobs.redis_switch as redis_switch_mod
import backend.flow.engine.bamboo.scene.redis.redis_backend_scale as backend_scale_mod
from backend.db_meta.enums import ClusterType
from backend.flow.consts import SwitchType
from backend.flow.engine.bamboo.scene.redis.redis_backend_scale import RedisBackendScaleFlow
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.ticket.constants import TicketType


class _RecorderBuilder:
    """记录 act / sub_pipeline 编排的伪 Builder"""

    created = []

    def __init__(self, root_id=None, data=None):
        self.root_id = root_id
        self.data = data
        self.acts = []
        self.parallel_acts = []
        self.sub_pipelines = []
        self.parallel_sub_pipelines = []
        self.sub_name = None
        _RecorderBuilder.created.append(self)

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.acts.append({"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs, **extra})

    def add_parallel_acts(self, acts_list):
        self.parallel_acts.append(list(acts_list))

    def add_sub_pipeline(self, sub_builder=None, **kwargs):
        sub_flow = sub_builder if sub_builder is not None else kwargs.get("sub_flow")
        self.sub_pipelines.append(sub_flow)

    def add_parallel_sub_pipeline(self, sub_flow_list=None, **kwargs):
        flows = list(sub_flow_list or kwargs.get("sub_flow_list") or [])
        self.parallel_sub_pipelines.append(flows)

    def build_sub_process(self, sub_name, **kwargs):
        self.sub_name = sub_name
        return self

    def run_pipeline_with_sidecar(self, **kwargs):
        return self


def _fake_cluster_info():
    return {
        "cluster_id": 10,
        "immute_domain": "cache.scale.test.db",
        "cluster_name": "test-scale",
        "bk_biz_id": 100,
        "bk_cloud_id": 0,
        "cluster_type": ClusterType.TendisTwemproxyRedisInstance.value,
        "master_ip_ports_map": {"1.1.1.1": [30000, 30001]},
        "ins_pair_map": {
            "1.1.1.1:30000": "1.1.1.2:30000",
            "1.1.1.1:30001": "1.1.1.2:30001",
        },
        "proxy_ips": ["1.1.1.10"],
        "master_slave_map": {"1.1.1.1": "1.1.1.2"},
        "db_version": "Redis-6",
        "origin_db_version": "Redis-6",
        "cluster_shard_num": 2,
        "old_master_list": ["1.1.1.1"],
        "old_slave_list": ["1.1.1.2"],
    }


def _patch_scale_deps(monkeypatch):
    _RecorderBuilder.created = []

    class _FakeGetFileList:
        def __init__(self, db_type):
            self.db_type = db_type

        def redis_base(self):
            return ["redis_base.tar.gz"]

        def redis_dbmon(self):
            return ["bk-dbmon.tar.gz"]

    monkeypatch.setattr(backend_scale_mod, "Builder", _RecorderBuilder)
    monkeypatch.setattr(backend_scale_mod, "SubBuilder", _RecorderBuilder)
    monkeypatch.setattr(redis_switch_mod, "SubBuilder", _RecorderBuilder)
    monkeypatch.setattr(backend_scale_mod, "GetFileList", _FakeGetFileList)
    monkeypatch.setattr(redis_switch_mod, "GetFileList", _FakeGetFileList)
    monkeypatch.setattr(
        RedisBackendScaleFlow,
        "get_cluster_info",
        staticmethod(lambda bk_biz_id, cluster_id, version: _fake_cluster_info()),
    )
    monkeypatch.setattr(RedisBackendScaleFlow, "_RedisBackendScaleFlow__pre_check", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(
        backend_scale_mod,
        "RedisBatchInstallAtomJob",
        lambda *args, **kwargs: _RecorderBuilder().build_sub_process("fake-install"),
    )
    monkeypatch.setattr(
        backend_scale_mod,
        "RedisMakeSyncAtomJob",
        lambda *args, **kwargs: _RecorderBuilder().build_sub_process("fake-makesync"),
    )
    monkeypatch.setattr(
        backend_scale_mod,
        "RedisBatchShutdownAtomJob",
        lambda *args, **kwargs: _RecorderBuilder().build_sub_process("fake-shutdown"),
    )
    monkeypatch.setattr(
        RedisBackendScaleFlow,
        "redis_local_redo_dr",
        lambda self, *args, **kwargs: [_RecorderBuilder().build_sub_process("fake-redo-dr")],
    )


@pytest.mark.parametrize(
    "info_extra, expected_switch_option, expected_pause_count",
    [
        ({"online_switch_type": SwitchType.SWITCH_WITHOUT_CONFIRM.value}, SwitchType.SWITCH_WITHOUT_CONFIRM.value, 0),
        ({"online_switch_type": SwitchType.SWITCH_WITH_CONFIRM.value}, SwitchType.SWITCH_WITH_CONFIRM.value, 2),
        ({}, SwitchType.SWITCH_WITH_CONFIRM.value, 2),
    ],
    ids=["no_confirm", "user_confirm", "default_omitted"],
)
def test_redis_backend_scale_online_switch_type_controls_pause_nodes(
    monkeypatch, info_extra, expected_switch_option, expected_pause_count
):
    _patch_scale_deps(monkeypatch)
    captured_switch_options = []
    origin_switch_job = backend_scale_mod.RedisClusterSwitchAtomJob

    def _spy_switch_job(root_id, data, act_kwargs, sync_params):
        captured_switch_options.append(act_kwargs.cluster.get("switch_option"))
        return origin_switch_job(root_id, data, act_kwargs, sync_params)

    monkeypatch.setattr(backend_scale_mod, "RedisClusterSwitchAtomJob", _spy_switch_job)

    flow_data = {
        "uid": "202612150001",
        "bk_biz_id": 100,
        "created_by": "tester",
        "ticket_type": TicketType.REDIS_SCALE_UPDOWN.value,
        "infos": [
            {
                "cluster_id": 10,
                "bk_cloud_id": 0,
                "shard_num": 2,
                "group_num": 1,
                "db_version": "Redis-6",
                "backend_group": [{"master": {"ip": "2.2.2.1"}, "slave": {"ip": "2.2.2.2"}}],
                "resource_spec": {"slave": {"id": 1}},
                **info_extra,
            }
        ],
    }

    flow = RedisBackendScaleFlow(root_id="root-scale-1", data=flow_data)
    flow.redis_backend_scale_flow()

    assert captured_switch_options == [expected_switch_option]

    pause_acts = [
        act
        for builder in _RecorderBuilder.created
        for act in builder.acts
        if act["act_component_code"] == PauseComponent.code
    ]
    assert len(pause_acts) == expected_pause_count
