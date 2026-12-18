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
from typing import Dict, List, Optional

from django.db import transaction

from backend.constants import DEFAULT_BK_CLOUD_ID
from backend.db_meta.api.cluster.base.handler import ClusterHandler
from backend.db_meta.api.cluster.nosqlcomm import scan_cluster
from backend.db_meta.api.cluster.nosqlcomm.decommission import (
    decommission_backends,
    decommission_cluster,
    decommission_proxies,
)
from backend.db_meta.api.cluster.nosqlcomm.scale_proxy import add_proxies, delete_proxies
from backend.db_meta.api.cluster.nosqlcomm.scale_tendis import make_sync_mms, redo_slaves, switch_tendis
from backend.db_meta.enums import ClusterType

from .create import create_predixy_tendisplus_ins


class TendisPredixyTendisplusInstanceHandler(ClusterHandler):

    # 「必须」 集群类型
    cluster_type = ClusterType.TendisPredixyTendisplusInstance

    @classmethod
    @transaction.atomic
    def create(
        cls,
        bk_biz_id: int,
        name: str,
        immute_domain: str,
        db_module_id: int,
        alias: str = "",
        major_version: str = "",
        proxies: Optional[List] = None,
        storages: Optional[List] = None,
        creator: str = "",
        bk_cloud_id: int = DEFAULT_BK_CLOUD_ID,
        disaster_tolerance_level: str = "",
        bk_cloud_region: str = "",
        cloud_zone_list: list = None,
        region: str = "",
        zone_list: list = None,
        ip_port_storages: Optional[dict] = None,
    ):
        """「必须」创建集群"""
        create_predixy_tendisplus_ins(
            bk_biz_id=bk_biz_id,
            name=name,
            immute_domain=immute_domain,
            db_module_id=db_module_id,
            alias=alias,
            major_version=major_version,
            proxies=proxies,
            storages=storages,
            creator=creator,
            bk_cloud_id=bk_cloud_id,
            bk_cloud_region=bk_cloud_region,
            region=region,
            disaster_tolerance_level=disaster_tolerance_level,
            cloud_zone_list=cloud_zone_list if cloud_zone_list else [],
            zone_list=zone_list,
            ip_port_storages=ip_port_storages,
        )

    @transaction.atomic
    def decommission(self):
        """「必须」下架集群"""
        return decommission_cluster(self.cluster)

    def decommission_proxies(self, proxies: List[Dict]):
        return decommission_proxies(self.cluster, proxies, False)

    def decommission_tendis(self, tendiss: List[Dict]):
        return decommission_backends(self.cluster, tendiss, False)

    def topo_graph(self):
        """「必须」提供集群关系拓扑图"""
        return scan_cluster(self.cluster).to_dict()

    def add_predixies(self, proxies: List[Dict]):
        return add_proxies(self.cluster, proxies)

    def delete_predixies(self, proxies: List[Dict]):
        return delete_proxies(self.cluster, proxies)

    def redo_slaves(self, tendiss):
        return redo_slaves(self.cluster, tendiss)

    def make_sync(self, tendiss):
        return make_sync_mms(self.cluster, tendiss)

    def switch_tendis(self, tendiss):
        return switch_tendis(self.cluster, tendiss)
