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
from backend.flow.plugins.components.collections.common.resource_replenish import HCMResourceReplenishService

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

    def test_specified_devices_ignore_unspecified_and_candidate_limit(self):
        spec = SimpleNamespace(device_class=[f"S5.{i}" for i in range(_FakeService.CANDIDATE_DEVICE_NUM + 2)])
        kwargs = {"subzone": SUBZONE_ALL, "device_classes": ["S5.10", "S5.11"]}
        assert _find_candidate_device(_FakeService(), spec, kwargs, 1) == 1
        with pytest.raises(Exception, match="库存容量"):
            _find_candidate_device(_FakeService(), spec, kwargs, 2)

    def test_specified_devices_pick_first_with_capacity(self, spec):
        kwargs = {"subzone": "上海-一区", "device_classes": ["S5.LARGE8", "S5.2XLARGE32"]}
        with patch.object(HCMApi, "get_cvm_device_capacity", side_effect=[0, 3]) as mock_capacity:
            assert _find_candidate_device(_FakeService(), spec, kwargs, 0) == 1
            mock_capacity.assert_any_call("S5.LARGE8", "上海-一区")
            mock_capacity.assert_any_call("S5.2XLARGE32", "上海-一区")


_apply_disks = HCMResourceReplenishService._HCMResourceReplenishService__apply_disks


class TestApplyDisks:
    def test_unspecified_capacity_uses_spec_min(self):
        spec = SimpleNamespace(storage_spec=[{"mount_point": "/data", "min": 1000, "max": 3000, "type": "SSD"}])
        assert _apply_disks(spec, {}) == [{"disk_type": "SSD", "disk_size": 1000}]

    def test_specified_capacity_overrides_mount_point(self):
        spec = SimpleNamespace(
            storage_spec=[
                {"mount_point": "/data", "min": 1000, "max": 3000, "type": "SSD"},
                {"mount_point": "/data1", "min": 500, "max": 800, "type": "SSD"},
            ]
        )
        kwargs = {"disk_capacities": [{"mount_point": "/data", "capacity": 2000}]}
        assert _apply_disks(spec, kwargs) == [
            {"disk_type": "SSD", "disk_size": 2000},
            {"disk_type": "SSD", "disk_size": 500},
        ]
