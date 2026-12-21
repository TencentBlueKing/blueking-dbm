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
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.components.hcm.client import HCMApi
from backend.components.hcm.constants import SUBZONE_ALL
from backend.flow.plugins.components.collections.common import resource_replenish as replenish_mod
from backend.flow.plugins.components.collections.common.resource_replenish import (
    HCMResourceReplenishService,
    _build_disk_params,
    _get_candidate_device_classes,
)

# __find_candidate_device 为名称改写的私有方法，这里取出未绑定函数直接调用
_find_candidate_device = HCMResourceReplenishService._HCMResourceReplenishService__find_candidate_device


class _FakeService:
    """__find_candidate_device 仅依赖 self.CANDIDATE_DEVICE_NUM，用轻量对象替代真实服务实例"""

    CANDIDATE_DEVICE_NUM = HCMResourceReplenishService.CANDIDATE_DEVICE_NUM


@pytest.fixture
def spec():
    return SimpleNamespace(device_class=["S5.MEDIUM8", "S5.LARGE8", "S5.2XLARGE32"])


class TestFindCandidateDevice:
    def test_subzone_all_skips_capacity_check(self, spec):
        # subzone="all" 跳过单园区容量预检，直接返回当前候选机型下标
        kwargs = {"subzone": SUBZONE_ALL}
        assert _find_candidate_device(_FakeService(), spec, kwargs, 1) == 1

    def test_subzone_all_exhausted(self, spec):
        kwargs = {"subzone": SUBZONE_ALL}
        with pytest.raises(Exception, match="库存容量"):
            _find_candidate_device(_FakeService(), spec, kwargs, 3)

    def test_subzone_all_respects_candidate_num(self):
        # 候选机型超过 CANDIDATE_DEVICE_NUM 时不再继续尝试，避免机型偏离过远
        kwargs = {"subzone": SUBZONE_ALL}
        many_device_spec = SimpleNamespace(
            device_class=[f"S5.{i}" for i in range(_FakeService.CANDIDATE_DEVICE_NUM + 2)]
        )
        with pytest.raises(Exception, match="库存容量"):
            _find_candidate_device(_FakeService(), many_device_spec, kwargs, _FakeService.CANDIDATE_DEVICE_NUM)

    def test_normal_subzone_picks_first_with_capacity(self, spec):
        kwargs = {"subzone": "上海-一区"}
        with patch.object(HCMApi, "get_cvm_device_capacity", side_effect=[0, 5]):
            assert _find_candidate_device(_FakeService(), spec, kwargs, 0) == 1

    def test_normal_subzone_exhausted(self, spec):
        kwargs = {"subzone": "上海-一区"}
        with patch.object(HCMApi, "get_cvm_device_capacity", return_value=0):
            with pytest.raises(Exception, match="库存容量"):
                _find_candidate_device(_FakeService(), spec, kwargs, 0)

    def test_specified_device_class_only_searches_specified(self, spec):
        kwargs = {"subzone": "上海-一区", "device_class": ["S5.LARGE8", "S5.2XLARGE32"]}
        with patch.object(HCMApi, "get_cvm_device_capacity", side_effect=[0, 3]) as capacity_mock:
            assert _find_candidate_device(_FakeService(), spec, kwargs, 0) == 1
        assert [call.args[0] for call in capacity_mock.call_args_list] == ["S5.LARGE8", "S5.2XLARGE32"]

    def test_specified_device_class_no_candidate_num_limit(self):
        # 指定机型时不再受 CANDIDATE_DEVICE_NUM 限制，也不回退到规格内未指定机型
        many_devices = [f"S5.{i}" for i in range(_FakeService.CANDIDATE_DEVICE_NUM + 2)]
        spec = SimpleNamespace(device_class=many_devices)
        kwargs = {"subzone": SUBZONE_ALL, "device_class": many_devices[-2:]}
        assert _find_candidate_device(_FakeService(), spec, kwargs, 1) == 1
        with pytest.raises(Exception, match="库存容量"):
            _find_candidate_device(_FakeService(), spec, kwargs, 2)

    def test_specified_device_class_all_without_capacity_exhausted(self, spec):
        kwargs = {"subzone": "上海-一区", "device_class": ["S5.LARGE8"]}
        with patch.object(HCMApi, "get_cvm_device_capacity", return_value=0):
            with pytest.raises(Exception, match="库存容量"):
                _find_candidate_device(_FakeService(), spec, kwargs, 0)


class TestCandidateDeviceClasses:
    def test_default_uses_spec_device_class(self, spec):
        assert _get_candidate_device_classes(spec, {}) == spec.device_class

    def test_specified_dedup_preserves_order(self, spec):
        kwargs = {"device_class": ["S5.2XLARGE32", "S5.MEDIUM8", "S5.2XLARGE32"]}
        assert _get_candidate_device_classes(spec, kwargs) == ["S5.2XLARGE32", "S5.MEDIUM8"]


class TestBuildDiskParams:
    @pytest.fixture
    def disk_spec(self):
        return SimpleNamespace(
            storage_spec=[
                {"mount_point": "/data", "min": 1000, "max": 3000, "type": "ssd"},
                {"mount_point": "/data1", "min": 100, "max": 500, "type": "hdd"},
            ]
        )

    def test_default_uses_spec_min(self, disk_spec):
        disks = _build_disk_params(disk_spec, {})
        assert disks == [
            {"disk_type": "ssd", "disk_size": 1000},
            {"disk_type": "hdd", "disk_size": 100},
        ]

    def test_specified_overrides_only_selected_mount_point(self, disk_spec):
        kwargs = {"disk_capacities": [{"mount_point": "/data", "size": 2000}]}
        disks = _build_disk_params(disk_spec, kwargs)
        assert disks == [
            {"disk_type": "ssd", "disk_size": 2000},
            {"disk_type": "hdd", "disk_size": 100},
        ]

    def test_legacy_spec_without_min_or_storage_spec(self):
        disk_spec = SimpleNamespace(
            storage_spec=[
                {"mount_point": "/data", "type": "ssd"},
                {"min": 100, "type": "hdd"},
            ]
        )
        assert _build_disk_params(disk_spec, {}) == [{"disk_type": "hdd", "disk_size": 100}]
        assert _build_disk_params(SimpleNamespace(storage_spec=None), {}) == []


class _FakeFlow:
    def __init__(self):
        self.context = {}
        self.details = {}
        self.output_data = None

    def update_context(self, **kwargs):
        self.context.update(kwargs)

    def update_details(self, **kwargs):
        self.details.update(kwargs)


class _FakeData:
    def __init__(self, kwargs):
        self.inputs = {"global_data": {"uid": 1}, "kwargs": kwargs}
        self._outputs = {"apply_id": 1, "apply_count": 1, "device_index": 0}
        self.outputs = SimpleNamespace()

    def get_one_of_inputs(self, key):
        return self.inputs[key]

    def get_one_of_outputs(self, key):
        return self._outputs.get(key)


class _FakeOutputHandler:
    inserted = []

    def __init__(self, slz):
        pass

    def insert_data(self, root_id, hosts):
        type(self).inserted.extend(hosts)


def _run_schedule(hosts, kwargs, exist_hosts=None):
    service = object.__new__(HCMResourceReplenishService)
    service.log_error = lambda msg: None
    service.log_info = lambda msg: None
    service.finish_schedule = lambda: None
    service._runtime_attrs = {"root_pipeline_id": "root"}
    ticket, flow = SimpleNamespace(id=1), _FakeFlow()
    flow.output_data = [{"values": exist_hosts}] if exist_hosts else None
    service._HCMResourceReplenishService__get_ticket_flow = lambda global_data: (ticket, flow)

    apply_hosts = [{"ip": host["ip"]} for host in hosts]
    spec = SimpleNamespace(device_class=["A", "B", "C", "E"])
    _FakeOutputHandler.inserted = []
    with patch.object(replenish_mod, "get_hcm_apply_resource_biz", return_value=2), patch.object(
        replenish_mod.Spec.objects, "get", return_value=spec
    ), patch.object(
        replenish_mod.HCMApi,
        "get_apply_status",
        return_value={"info": [{"stage": "DONE", "suborder_id": 11}]},
    ), patch.object(
        replenish_mod.HCMApi, "get_apply_device", return_value={"info": apply_hosts}
    ), patch.object(
        replenish_mod.ResourceQueryHelper, "query_cc_hosts", return_value={"info": apply_hosts}
    ), patch.object(
        replenish_mod.ResourceHandler, "standardized_resource_host", return_value=hosts
    ), patch.object(
        replenish_mod, "FlowOutputHandler", _FakeOutputHandler
    ):
        result = service._schedule(_FakeData(kwargs), None)
    return result, flow, [host["ip"] for host in _FakeOutputHandler.inserted]


class TestScheduleDeliveredFiltering:
    def test_filters_out_unqualified_hosts(self):
        hosts = [
            {"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "E"},
            {"ip": "1.1.1.2", "bk_host_id": 2, "device_class": "E"},
            {"ip": "1.1.1.3", "bk_host_id": 3, "device_class": "A"},
        ]
        kwargs = {"spec_id": 1, "subzone": "上海-一区", "device_class": ["E"]}
        result, flow, inserted = _run_schedule(hosts, kwargs)
        assert result is True
        assert inserted == ["1.1.1.1", "1.1.1.2"]
        assert [(h["ip"], h["bk_host_id"]) for h in flow.details["filtered_hosts"]] == [("1.1.1.3", 3)]

    def test_no_conditions_keeps_all_hosts(self):
        hosts = [{"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "A"}]
        assert _run_schedule(hosts, {"spec_id": 1, "subzone": "上海-一区"})[2] == ["1.1.1.1"]

    def test_disk_capacities_does_not_filter_delivered_hosts(self):
        # 交付阶段不以交付侧磁盘详情做容量过滤，指定容量由提单参数保证
        hosts = [{"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "A"}]
        kwargs = {
            "spec_id": 1,
            "subzone": "上海-一区",
            "disk_capacities": [{"mount_point": "/data", "size": 2000}],
        }
        result, flow, inserted = _run_schedule(hosts, kwargs)
        assert result is True
        assert inserted == ["1.1.1.1"]
        assert "filtered_hosts" not in flow.details

    def test_all_filtered_fails_and_records_hosts(self):
        hosts = [
            {"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "B"},
            {"ip": "1.1.1.2", "bk_host_id": 2, "device_class": "A"},
        ]
        kwargs = {"spec_id": 1, "subzone": "上海-一区", "device_class": ["E"]}
        result, flow, inserted = _run_schedule(hosts, kwargs)
        assert result is False
        assert inserted == []
        assert [(h["ip"], h["bk_host_id"]) for h in flow.details["filtered_hosts"]] == [
            ("1.1.1.1", 1),
            ("1.1.1.2", 2),
        ]

    def test_filter_only_new_hosts_when_exist_hosts_delivered(self):
        exist_hosts = [{"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "E"}]
        hosts = [
            {"ip": "1.1.1.1", "bk_host_id": 1, "device_class": "E"},
            {"ip": "1.1.1.2", "bk_host_id": 2, "device_class": "A"},
        ]
        kwargs = {"spec_id": 1, "subzone": "上海-一区", "device_class": ["E"]}
        result, flow, inserted = _run_schedule(hosts, kwargs, exist_hosts)
        assert result is False
        assert inserted == []
        assert [h["ip"] for h in flow.details["filtered_hosts"]] == ["1.1.1.2"]


class TestExecuteRetry:
    @staticmethod
    def _run(stage, flow_context, missing_suborder_id=False):
        service = object.__new__(HCMResourceReplenishService)
        service.log_error = lambda msg: None
        service.log_info = lambda msg: None
        flow = _FakeFlow()
        flow.context = flow_context
        flow.output_data = [{"values": [{"bk_host_id": 0}]}]
        service._HCMResourceReplenishService__get_ticket_flow = lambda global_data: (
            SimpleNamespace(id=1, creator="admin"),
            flow,
        )
        spec = SimpleNamespace(spec_id=1, spec_name="spec", device_class=["E"], storage_spec=[])
        kwargs = {"spec_id": 1, "count": 2, "city": "上海", "subzone": "上海-一区", "os_name": "linux"}
        data = _FakeData(kwargs)

        def get_apply_status(params, **kwargs):
            if params["order_id"] == 99:
                return {"info": [{"stage": "UNCOMMIT", "suborder_id": 22}]}
            if missing_suborder_id:
                return {"info": [{"stage": stage}]}
            return {"info": [{"stage": stage, "suborder_id": 11}]}

        with patch.object(replenish_mod, "get_hcm_apply_resource_biz", return_value=2), patch.object(
            replenish_mod.Spec.objects, "get", return_value=spec
        ), patch.object(replenish_mod.HCMApi, "get_apply_status", side_effect=get_apply_status), patch.object(
            replenish_mod.HCMApi, "get_cvm_device_capacity", return_value=1
        ), patch.object(
            replenish_mod.HCMApi, "create_apply", return_value=99
        ) as create_mock, patch.object(
            replenish_mod.HCMApi, "modify_apply", return_value=0
        ) as modify_mock:
            assert service._execute(data, None) is True
        return create_mock, modify_mock, flow, data

    def test_done_apply_recreates_and_updates_context(self):
        create_mock, modify_mock, flow, data = self._run("DONE", {"apply_id": 1, "suborder_id": 11})
        assert create_mock.called
        assert not modify_mock.called
        assert flow.context == {"apply_id": 99, "suborder_id": 22}
        assert data.outputs.apply_id == 99

    def test_terminate_apply_recreates_and_updates_context(self):
        create_mock, modify_mock, flow, data = self._run("TERMINATE", {"apply_id": 1, "suborder_id": 11})
        assert create_mock.called
        assert not modify_mock.called
        assert flow.context == {"apply_id": 99, "suborder_id": 22}
        assert data.outputs.apply_id == 99

    def test_suspend_apply_modifies(self):
        create_mock, modify_mock, flow, data = self._run("SUSPEND", {"apply_id": 1, "suborder_id": 11})
        assert not create_mock.called
        assert modify_mock.called
        assert flow.context == {"apply_id": 1, "suborder_id": 11}
        assert data.outputs.apply_id == 1

    def test_suspend_apply_falls_back_to_context_suborder_id(self):
        create_mock, modify_mock, flow, data = self._run(
            "SUSPEND", {"apply_id": 1, "suborder_id": 11}, missing_suborder_id=True
        )
        assert not create_mock.called
        assert modify_mock.call_args.kwargs["suborder_id"] == 11
        assert flow.context == {"apply_id": 1, "suborder_id": 11}

    def test_new_apply_persists_context_before_status_query(self):
        # 新单创建成功后先落新单号，即使紧随的状态查询失败，重试也不会再读到旧单终态而重复建单
        service = object.__new__(HCMResourceReplenishService)
        service.log_error = lambda msg: None
        service.log_info = lambda msg: None
        flow = _FakeFlow()
        flow.context = {"apply_id": 1, "suborder_id": 11}
        flow.output_data = [{"values": [{"bk_host_id": 0}]}]
        service._HCMResourceReplenishService__get_ticket_flow = lambda global_data: (
            SimpleNamespace(id=1, creator="admin"),
            flow,
        )
        spec = SimpleNamespace(spec_id=1, spec_name="spec", device_class=["E"], storage_spec=[])
        kwargs = {"spec_id": 1, "count": 2, "city": "上海", "subzone": "上海-一区", "os_name": "linux"}

        def get_apply_status(params, **kwargs):
            if params["order_id"] == 99:
                raise Exception("query status failed")
            return {"info": [{"stage": "DONE", "suborder_id": 11}]}

        with patch.object(replenish_mod, "get_hcm_apply_resource_biz", return_value=2), patch.object(
            replenish_mod.Spec.objects, "get", return_value=spec
        ), patch.object(replenish_mod.HCMApi, "get_apply_status", side_effect=get_apply_status), patch.object(
            replenish_mod.HCMApi, "get_cvm_device_capacity", return_value=1
        ), patch.object(
            replenish_mod.HCMApi, "create_apply", return_value=99
        ):
            with pytest.raises(Exception, match="query status failed"):
                service._execute(_FakeData(kwargs), None)
        assert flow.context == {"apply_id": 99, "suborder_id": None}

    @pytest.mark.parametrize("stage", ["UNCOMMIT", "AUDIT", "RUNNING"])
    def test_in_progress_apply_continues_polling_without_new_order(self, stage):
        create_mock, modify_mock, flow, data = self._run(stage, {"apply_id": 1, "suborder_id": 11})
        assert not create_mock.called
        assert not modify_mock.called
        assert flow.context == {"apply_id": 1, "suborder_id": 11}
        assert data.outputs.apply_id == 1
