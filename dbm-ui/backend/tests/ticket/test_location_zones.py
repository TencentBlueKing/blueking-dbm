# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

location_spec → 云可用区列表：只认 bk_cloud_zone_list，可用区合法性由资源池校验。
"""
from backend.ticket.builders.common.base import get_location_zones


def test_legacy_sub_zone_ids_are_ignored():
    """园区口径已下线：sub_zone_ids 不再反查，取不到可用区"""
    assert get_location_zones({"sub_zone_ids": [990021, 990023]}) == []


def test_duplicate_zones_are_deduped():
    """同一个可用区重复传入时归一后要去重"""
    assert get_location_zones({"bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-1"]}) == ["ap-nanjing-1"]


def test_cloud_zone_list_passes_through():
    """新协议直接传可用区，原样返回"""
    assert get_location_zones({"bk_cloud_zone_list": ["ap-nanjing-1"]}) == ["ap-nanjing-1"]


def test_cloud_zone_list_has_priority():
    """两个 key 同时存在时以新字段为准"""
    assert get_location_zones({"bk_cloud_zone_list": ["ap-nanjing-2"], "sub_zone_ids": [990021]}) == ["ap-nanjing-2"]


def test_empty_location_spec_returns_empty():
    assert get_location_zones({}) == []
    assert get_location_zones(None) == []
