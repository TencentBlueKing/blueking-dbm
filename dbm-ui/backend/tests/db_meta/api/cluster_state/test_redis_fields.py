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
import random

import pytest

from backend.db_meta.api.cluster_state import ClusterStateService
from backend.db_meta.api.cluster_state.fields import ClusterLoadField
from backend.db_meta.api.cluster_state.registry import get_schema
from backend.db_meta.enums import ClusterType
from backend.db_monitor.tasks import sync_cluster_load_state
from backend.tests.db_meta.api.cluster_state.base import StateFieldTestCase, create_cluster

pytestmark = pytest.mark.django_db


class TestRedisSchemas:
    @pytest.mark.parametrize("cluster_type", [ClusterType.RedisInstance.value, ClusterType.RedisCluster.value])
    def test_fields(self, cluster_type):
        assert list(get_schema(cluster_type).get_fields()) == ["phase", "status", "running_ticket", "load_status"]
        assert get_schema(cluster_type).get_field(ClusterLoadField.key) is not None


@pytest.fixture
def bk_biz_id():
    return random.randint(600000, 700000)


@pytest.fixture
def clusters(bk_biz_id):
    return [create_cluster(ClusterType.RedisInstance.value, bk_biz_id) for _ in range(3)]


class TestClusterLoadField(StateFieldTestCase):
    cluster_type = ClusterType.RedisInstance.value

    def test_mark_and_filter(self, clusters):
        cluster_ids = [cluster.id for cluster in clusters]
        ClusterStateService.bulk_mark(
            ClusterLoadField.key,
            {cluster_ids[0]: ("high", None), cluster_ids[1]: ("low", None)},
        )

        states = self.get_states(clusters)
        assert (states[cluster_ids[0]]["load_status"].value, states[cluster_ids[0]]["load_status"].display) == (
            "high",
            "高负载",
        )
        assert (states[cluster_ids[1]]["load_status"].value, states[cluster_ids[1]]["load_status"].display) == (
            "low",
            "低负载",
        )
        assert states[cluster_ids[2]]["load_status"].value is None
        assert self.filter_cluster_ids("state__load_status", "high", clusters) == {cluster_ids[0]}
        assert self.filter_cluster_ids("state__load_status", "low", clusters) == {cluster_ids[1]}

    def test_sync_cluster_load_state(self, clusters, bk_biz_id):
        domains = {cluster.id: cluster.immute_domain for cluster in clusters}
        sync_cluster_load_state(
            bk_biz_id,
            self.cluster_type,
            {
                domains[clusters[0].id]: {"status": "high"},
                domains[clusters[1].id]: {"status": "low"},
                domains[clusters[2].id]: {"status": ""},
            },
        )
        states = self.get_states(clusters)
        assert states[clusters[0].id]["load_status"].value == "high"
        assert states[clusters[1].id]["load_status"].value == "low"
        assert states[clusters[2].id]["load_status"].value is None

        # 重新同步后，不再为高/低负载的集群清除状态
        sync_cluster_load_state(
            bk_biz_id,
            self.cluster_type,
            {domains[clusters[0].id]: {"status": "high"}, domains[clusters[1].id]: {"status": ""}},
        )
        states = self.get_states(clusters)
        assert states[clusters[0].id]["load_status"].value == "high"
        assert states[clusters[1].id]["load_status"].value is None

        # 监控返回空结果时不清除已有状态
        sync_cluster_load_state(bk_biz_id, self.cluster_type, {})
        assert self.get_states(clusters)[clusters[0].id]["load_status"].value == "high"
