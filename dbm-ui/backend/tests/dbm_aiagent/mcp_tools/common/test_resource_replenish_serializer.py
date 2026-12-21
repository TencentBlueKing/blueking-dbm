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

from backend.db_services.dbresource import serializers as dbresource_serializers
from backend.dbm_aiagent.mcp_tools.common.serializers import resource_replenish as slz_mod
from backend.dbm_aiagent.mcp_tools.common.serializers.resource_replenish import (
    HcmResourceReplenishInputSerializer,
    HcmResourceReplenishItemSerializer,
)


@pytest.fixture(autouse=True)
def mock_hcm_domain():
    with patch.object(dbresource_serializers.env, "HCM_APIGW_DOMAIN", "https://hcm.example.com"):
        yield


@pytest.fixture
def spec():
    data = {
        "spec_id": 1,
        "spec_name": "test_spec",
        "spec_cluster_type": "mysql",
        "device_class": ["A", "B", "C", "E"],
        "storage_spec": [
            {"mount_point": "/data", "min": 1000, "max": 3000, "type": "CLOUD_SSD"},
            {"mount_point": "/data1", "min": 100, "max": 500, "type": "HDD"},
        ],
    }
    item = SimpleNamespace(
        spec_id=1,
        spec_cluster_type="mysql",
        device_class=data["device_class"],
        storage_spec=data["storage_spec"],
        to_dict=lambda: data,
    )
    with patch.object(slz_mod.Spec.objects, "get", return_value=item):
        yield item


def _base_info(**overrides):
    info = {
        "db_type": "mysql",
        "spec_id": 1,
        "city": "上海",
        "subzone": "上海-一区",
        "os_name": "tlinux2.2",
        "count": 5,
    }
    info.update(overrides)
    return info


class TestHcmResourceReplenishItemSerializer:
    def test_no_conditions_keeps_original_fields(self, spec):
        serializer = HcmResourceReplenishItemSerializer(data=_base_info())
        assert serializer.is_valid(), serializer.errors
        assert "device_class" not in serializer.validated_data
        assert "disk_capacities" not in serializer.validated_data
        assert serializer.validated_data["spec"]["spec_id"] == 1
        assert serializer.validated_data["resource_type"] == "mysql"
        assert serializer.validated_data["os_type"] == "Linux"

    def test_only_device_class_valid(self, spec):
        serializer = HcmResourceReplenishItemSerializer(data=_base_info(device_class=["E", "B", "E"]))
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["device_class"] == ["E", "B"]
        assert "disk_capacities" not in serializer.validated_data

    def test_only_disk_capacities_valid_boundary_inclusive(self, spec):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(
                disk_capacities=[
                    {"mount_point": "/data", "size": 1000},
                    {"mount_point": "/data1", "size": 500},
                ]
            )
        )
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["disk_capacities"] == [
            {"mount_point": "/data", "size": 1000},
            {"mount_point": "/data1", "size": 500},
        ]

    def test_both_conditions_valid(self, spec):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(
                device_class=["B", "C"],
                disk_capacities=[{"mount_point": "/data", "size": 2000}],
            )
        )
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["device_class"] == ["B", "C"]
        assert serializer.validated_data["disk_capacities"] == [{"mount_point": "/data", "size": 2000}]

    @pytest.mark.parametrize("device_class", [[], ["A1"], ["A", "X"]])
    def test_invalid_device_class_rejected(self, spec, device_class):
        serializer = HcmResourceReplenishItemSerializer(data=_base_info(device_class=device_class))
        assert not serializer.is_valid()
        assert "device_class" in serializer.errors

    def test_empty_disk_capacities_rejected(self, spec):
        serializer = HcmResourceReplenishItemSerializer(data=_base_info(disk_capacities=[]))
        assert not serializer.is_valid()
        assert "disk_capacities" in serializer.errors

    def test_unknown_mount_point_rejected(self, spec):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(disk_capacities=[{"mount_point": "/data2", "size": 2000}])
        )
        assert not serializer.is_valid()
        assert "未配置在所选规格上" in str(serializer.errors["disk_capacities"])

    def test_duplicate_mount_point_rejected(self, spec):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(
                disk_capacities=[
                    {"mount_point": "/data", "size": 2000},
                    {"mount_point": "/data", "size": 2500},
                ]
            )
        )
        assert not serializer.is_valid()
        assert "重复填写" in str(serializer.errors["disk_capacities"])

    @pytest.mark.parametrize("size", [999, 3001])
    def test_out_of_range_capacity_rejected(self, spec, size):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(disk_capacities=[{"mount_point": "/data", "size": size}])
        )
        assert not serializer.is_valid()
        assert "不在规格范围" in str(serializer.errors["disk_capacities"])

    @pytest.mark.parametrize("size", [1000, 3000])
    def test_boundary_capacity_accepted(self, spec, size):
        serializer = HcmResourceReplenishItemSerializer(
            data=_base_info(disk_capacities=[{"mount_point": "/data", "size": size}])
        )
        assert serializer.is_valid(), serializer.errors

    def test_non_hcm_disk_type_rejected(self):
        item = SimpleNamespace(
            spec_id=1,
            spec_cluster_type="mysql",
            device_class=["E"],
            storage_spec=[{"mount_point": "/data", "min": 1000, "max": 3000, "type": "SSD"}],
        )
        with patch.object(slz_mod.Spec.objects, "get", return_value=item):
            serializer = HcmResourceReplenishItemSerializer(
                data=_base_info(disk_capacities=[{"mount_point": "/data", "size": 2000}])
            )
            assert not serializer.is_valid()
            assert "不支持通过海磊指定容量" in str(serializer.errors["disk_capacities"])

    def test_zero_capacity_rejected(self):
        item = SimpleNamespace(
            spec_id=1,
            spec_cluster_type="mysql",
            device_class=["E"],
            storage_spec=[{"mount_point": "/data", "min": 0, "max": 3000, "type": "CLOUD_SSD"}],
        )
        with patch.object(slz_mod.Spec.objects, "get", return_value=item):
            serializer = HcmResourceReplenishItemSerializer(
                data=_base_info(disk_capacities=[{"mount_point": "/data", "size": 0}])
            )
            assert not serializer.is_valid()
            assert "disk_capacities" in serializer.errors

    def test_spec_not_exist_rejected(self):
        with patch.object(slz_mod.Spec.objects, "get", side_effect=slz_mod.Spec.DoesNotExist):
            serializer = HcmResourceReplenishItemSerializer(data=_base_info())
            assert not serializer.is_valid()
            assert "spec_id" in serializer.errors


class TestHcmResourceReplenishInputSerializerBatchValidation:
    def test_batch_error_reports_failed_item_index_and_keeps_others(self, spec):
        payload = {
            "bk_biz_id": 2,
            "infos": [
                _base_info(device_class=["E"], disk_capacities=[{"mount_point": "/data", "size": 2000}]),
                _base_info(device_class=["X"]),
                _base_info(disk_capacities=[{"mount_point": "/data", "size": 3001}]),
            ],
        }
        serializer = HcmResourceReplenishInputSerializer(data=payload)
        assert not serializer.is_valid()
        errors = serializer.errors["infos"]
        assert isinstance(errors, list)
        assert len(errors) == 3
        assert not errors[0]
        assert "device_class" in errors[1]
        assert "disk_capacities" in errors[2]
