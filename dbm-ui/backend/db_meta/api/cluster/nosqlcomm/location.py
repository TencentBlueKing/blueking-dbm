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
from typing import Any, Dict, List, Optional

from backend.db_meta.api.cloud_region import resolve_logical_city, resolve_zone_list
from backend.db_meta.models import Machine


def build_cluster_location(
    bk_cloud_id: int,
    instances: List[Dict],
    bk_cloud_region: str = "",
    cloud_zone_list: Optional[List[str]] = None,
    region: str = "",
    zone_list: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """构造 Cluster.objects.create 里位置相关的字段

    新口径 bk_cloud_region / cloud_zone_list 原样写入；
    旧口径 region / zone_list 显式传了就沿用（导入类接口仍按旧口径），
    没传就按部署机器的实际逻辑城市/园区回填，兼容尚未改造的扩容、替换单据。
    todo 全面改造完之后，旧口径的回填逻辑需要清理

    @param bk_cloud_id: 管控区域
    @param instances: 本次部署涉及的实例，形如 [{"ip": "x.x.x.x", "port": 1}]，用来查部署机器
    """
    cloud_zone_list = cloud_zone_list or []
    legacy_region = region
    legacy_zone_list = zone_list
    if not legacy_region or not legacy_zone_list:
        ips = list({inst["ip"] for inst in instances if inst.get("ip")})
        machines = list(
            Machine.objects.filter(ip__in=ips, bk_cloud_id=bk_cloud_id).select_related("bk_city__logical_city")
        )
        legacy_region = legacy_region or resolve_logical_city(bk_cloud_region, machines)
        legacy_zone_list = legacy_zone_list or resolve_zone_list(machines, cloud_zone_list)

    return {
        "bk_cloud_region": bk_cloud_region or "",
        "cloud_zone_list": cloud_zone_list,
        "region": legacy_region,
        "zone_list": legacy_zone_list,
    }
