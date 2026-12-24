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
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums.spec import SpecMachineType
from backend.db_meta.models import Spec
from backend.db_services.dbresource.serializers import (
    CreateResourceReplenishSerializer,
    ResourceHcmReplenishSerializer,
)
from backend.ticket.constants import ReplenishTypeEnum

pytestmark = pytest.mark.django_db


@pytest.fixture
def mysql_spec():
    spec = Spec.objects.create(
        spec_name="replenish_spec",
        spec_cluster_type=DBType.MySQL.value,
        spec_machine_type=SpecMachineType.BACKEND.value,
        cpu={"min": 8, "max": 8},
        mem={"min": 16, "max": 16},
        device_class=["S5.MEDIUM8", "S5.LARGE8", "S5.2XLARGE16"],
        storage_spec=[{"mount_point": "/data", "min": 1000, "max": 3000, "type": "SSD"}],
        enable=True,
    )
    yield spec
    spec.delete()


@pytest.fixture
def replenish_payload(mysql_spec):
    return {
        "db_type": DBType.MySQL.value,
        "spec_id": mysql_spec.spec_id,
        "city": "上海",
        "subzone": "上海-一区",
        "os_name": "TencentOS Server 3.1",
        "count": 5,
    }


@pytest.fixture(autouse=True)
def enable_hcm_domain():
    with patch("backend.db_services.dbresource.serializers.env.HCM_APIGW_DOMAIN", "hcm.example.com"):
        yield


class TestResourceHcmReplenishSerializer:
    def test_optional_fields_omitted_keep_original_payload(self, replenish_payload):
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert slz.is_valid(), slz.errors
        assert "device_classes" not in slz.validated_data
        assert "disk_capacities" not in slz.validated_data

    def test_accept_specified_devices_and_boundary_capacity(self, replenish_payload):
        replenish_payload.update(
            device_classes=["S5.LARGE8", "S5.2XLARGE16"],
            disk_capacities=[{"mount_point": "/data", "capacity": 1000}],
        )
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert slz.is_valid(), slz.errors
        assert slz.validated_data["device_classes"] == ["S5.LARGE8", "S5.2XLARGE16"]
        assert slz.validated_data["disk_capacities"] == [{"mount_point": "/data", "capacity": 1000}]

        replenish_payload["disk_capacities"] = [{"mount_point": "/data", "capacity": 3000}]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert slz.is_valid(), slz.errors

    def test_reject_empty_or_unbound_device_classes(self, replenish_payload):
        replenish_payload["device_classes"] = []
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "device_classes" in slz.errors

        replenish_payload["device_classes"] = ["S5.NOT_IN_SPEC"]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "device_classes" in slz.errors

    def test_reject_invalid_disk_capacities(self, replenish_payload):
        replenish_payload["disk_capacities"] = []
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "disk_capacities" in slz.errors

        replenish_payload["disk_capacities"] = [{"mount_point": "/data1", "capacity": 2000}]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "disk_capacities" in slz.errors

        replenish_payload["disk_capacities"] = [
            {"mount_point": "/data", "capacity": 2000},
            {"mount_point": "/data", "capacity": 2100},
        ]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "disk_capacities" in slz.errors

        replenish_payload["disk_capacities"] = [{"mount_point": "/data", "capacity": 999}]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "disk_capacities" in slz.errors

        replenish_payload["disk_capacities"] = [{"mount_point": "/data", "capacity": 3001}]
        slz = ResourceHcmReplenishSerializer(data=replenish_payload)
        assert not slz.is_valid()
        assert "disk_capacities" in slz.errors

    def test_batch_fails_when_one_info_invalid(self, replenish_payload):
        valid_info = dict(replenish_payload)
        invalid_info = dict(replenish_payload, device_classes=["S5.NOT_IN_SPEC"])
        slz = CreateResourceReplenishSerializer(
            data={
                "bk_biz_id": 1,
                "replenish_type": ReplenishTypeEnum.INCREMENT.value,
                "infos": [valid_info, invalid_info],
            }
        )
        assert not slz.is_valid()
        assert "infos" in slz.errors
        assert slz.errors["infos"][0] == {}
        assert "device_classes" in slz.errors["infos"][1]
