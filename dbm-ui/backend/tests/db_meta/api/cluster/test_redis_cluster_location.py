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
from unittest.mock import MagicMock, patch

from backend.db_meta.api.cluster.nosqlcomm import location


def _mock_machines(zone_ids=(1001,)):
    machines = []
    for zone_id in zone_ids:
        machine = MagicMock()
        machine.bk_sub_zone_id = zone_id
        machine.bk_city.logical_city.name = "南京"
        machines.append(machine)
    return machines


def test_new_location_fields_also_fill_legacy_fields():
    """新口径写入时，region/zone_list 按机器回填，兼容未改造单据"""
    machines = _mock_machines((1001, 1002))
    with patch.object(location.Machine.objects, "filter") as filter_mock:
        filter_mock.return_value.select_related.return_value = machines
        result = location.build_cluster_location(
            0,
            [{"ip": "127.0.0.1", "port": 6379}],
            bk_cloud_region="ap-nanjing",
            cloud_zone_list=["ap-nanjing-1", "ap-nanjing-2"],
        )
    assert result == {
        "bk_cloud_region": "ap-nanjing",
        "cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"],
        "region": "南京",
        "zone_list": [1001, 1002],
    }


def test_random_region_legacy_region_is_default():
    with patch.object(location.Machine.objects, "filter") as filter_mock:
        filter_mock.return_value.select_related.return_value = _mock_machines()
        result = location.build_cluster_location(0, [{"ip": "127.0.0.1", "port": 6379}], bk_cloud_region="default")
    assert result["bk_cloud_region"] == "default"
    assert result["region"] == "default"
    assert result["zone_list"] == []


def test_legacy_values_passed_explicitly_are_kept():
    """导入类接口仍按旧口径传 region/zone_list，不能被覆盖"""
    with patch.object(location.Machine.objects, "filter") as filter_mock:
        result = location.build_cluster_location(
            0,
            [{"ip": "127.0.0.1", "port": 6379}],
            region="sz",
            zone_list=[1],
        )
    filter_mock.assert_not_called()
    assert result == {
        "bk_cloud_region": "",
        "cloud_zone_list": [],
        "region": "sz",
        "zone_list": [1],
    }
