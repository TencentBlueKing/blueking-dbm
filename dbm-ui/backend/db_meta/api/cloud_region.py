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
import logging
from typing import List

logger = logging.getLogger("root")


def resolve_logical_city(bk_cloud_region: str, machines=None) -> str:
    """集群元数据里的 region 取值：地域随机就是 default，否则取任意一台部署机器的逻辑城市

    部署时不再有 city 参数，`Cluster.region` 改由这个方法给出。

    @param bk_cloud_region: 部署时选的云地域，选「随机」时是 default
    @param machines: 本次部署的机器，传单个 Machine 或 Machine 列表/查询集都行；
        只取第一台能查到城市的（建议调用方 select_related("bk_city__logical_city")）
    """
    region = str(bk_cloud_region or "").strip()
    if region == "default":
        return "default"

    if machines is None:
        return ""
    # 单个 Machine 也能直接传
    if not hasattr(machines, "__iter__"):
        machines = [machines]

    for machine in machines:
        logical_city = getattr(getattr(machine, "bk_city", None), "logical_city", None)
        if logical_city:
            return logical_city.name

    logger.warning("cannot resolve logical city: bk_cloud_region=%s", region)
    return ""


def resolve_zone_list(machines, cloud_zone_list: List[str] = None) -> List[int]:
    """集群元数据的 zone_list：按申请到的机器回填园区 ID

    - 未限定位置（可用区随机/跨园区）：返回 []，表示不限定园区
    - 只指定一个云可用区（等价于指定园区）：任取一台机器的园区
    - 指定多个云可用区：机器落在哪些园区就记哪些，去重后返回

    @param machines: 申请到的主机，Machine / dict / 列表 / 查询集都行
    @param cloud_zone_list: 部署时选的云可用区，选一个等价于指定园区
    """
    cloud_zones = [zone for zone in (cloud_zone_list or []) if zone]
    if not cloud_zones:
        return []

    if machines is None:
        return []
    # 单个机器（Machine 或 nodes 里的 dict）也能直接传
    if isinstance(machines, dict) or not hasattr(machines, "__iter__"):
        machines = [machines]

    zone_ids = []
    for machine in machines:
        if isinstance(machine, dict):
            zone_id = machine.get("sub_zone_id") or machine.get("bk_sub_zone_id")
        else:
            zone_id = getattr(machine, "bk_sub_zone_id", None)
        if zone_id:
            zone_ids.append(int(zone_id))

    # 只选了一个可用区就等价于指定园区：机器都在该园区，任取一台
    if len(cloud_zones) == 1:
        return zone_ids[:1]
    return list(dict.fromkeys(zone_ids))
