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

from django.test import SimpleTestCase

from backend.db_meta.enums import ClusterType
from backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck import MysqlDtsPrecheckFlow
from backend.flow.utils.mysql.dts.precheck.collector import PrecheckCollectError


def _data(**overrides):
    data = {
        "bk_biz_id": 1,
        "migrate": {
            "topology": "one_to_one",
            "one_to_one": {
                "source": {
                    "cluster_id": 100,
                    "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]},
                },
                "target": {"cluster_id": 200},
            },
        },
    }
    data.update(overrides)
    return data


class MysqlDtsPrecheckFlowTest(SimpleTestCase):
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.Cluster.objects.filter")
    def test_resolve_pairs_by_biz_and_cluster_id(self, mock_filter):
        mock_filter.return_value = [
            SimpleNamespace(id=100, immute_domain="source.db", cluster_type=ClusterType.TenDBHA.value),
            SimpleNamespace(id=200, immute_domain="target.db", cluster_type=ClusterType.TenDBCluster.value),
        ]
        data = _data()

        pairs = MysqlDtsPrecheckFlow(root_id="root-1", data=data).resolve_pairs()

        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["source_cluster_domain"], "source.db")
        self.assertEqual(pairs[0]["target_cluster_domain"], "target.db")
        self.assertEqual(pairs[0]["source_tables"], [{"db": "db_a", "tables": ["*"]}])
        self.assertEqual(mock_filter.call_args.kwargs["bk_biz_id"], 1)
        self.assertEqual(set(mock_filter.call_args.kwargs["id__in"]), {100, 200})

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.Cluster.objects.filter")
    def test_unknown_cluster_raises_collection_error(self, mock_filter):
        mock_filter.return_value = [
            SimpleNamespace(id=100, immute_domain="source.db", cluster_type=ClusterType.TenDBHA.value),
        ]

        with self.assertRaisesRegex(PrecheckCollectError, "200"):
            MysqlDtsPrecheckFlow(root_id="root-1", data=_data()).resolve_pairs()

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.Cluster.objects.filter")
    def test_unsupported_cluster_type_raises_collection_error(self, mock_filter):
        mock_filter.return_value = [
            SimpleNamespace(id=100, immute_domain="source.db", cluster_type=ClusterType.TenDBHA.value),
            SimpleNamespace(id=200, immute_domain="target.db", cluster_type=ClusterType.RedisInstance.value),
        ]

        with self.assertRaisesRegex(PrecheckCollectError, "不支持 DTS 预检查"):
            MysqlDtsPrecheckFlow(root_id="root-1", data=_data()).resolve_pairs()

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.mysql_dts_precheck_subflow")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.precheck.mysql_dts_precheck.Cluster.objects.filter")
    def test_loose_skips_charset_collation_per_row(self, mock_filter, mock_subflow, _mock_builder):
        mock_filter.return_value = [
            SimpleNamespace(id=100, immute_domain="s1.db", cluster_type=ClusterType.TenDBHA.value),
            SimpleNamespace(id=200, immute_domain="t1.db", cluster_type=ClusterType.TenDBHA.value),
            SimpleNamespace(id=101, immute_domain="s2.db", cluster_type=ClusterType.TenDBHA.value),
            SimpleNamespace(id=201, immute_domain="t2.db", cluster_type=ClusterType.TenDBHA.value),
        ]
        data = {
            "bk_biz_id": 1,
            "task": {"collation_compatible": "loose"},
            "infos": [
                {
                    "migrate": {
                        "topology": "one_to_one",
                        "one_to_one": {
                            "source": {
                                "cluster_id": 100,
                                "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]},
                            },
                            "target": {"cluster_id": 200},
                        },
                    }
                },
                {
                    "migrate": {
                        "topology": "one_to_one",
                        "one_to_one": {
                            "source": {
                                "cluster_id": 101,
                                "sync_scope": {"db_patterns": ["db_b"], "table_patterns": ["*"]},
                            },
                            "target": {"cluster_id": 201},
                        },
                    },
                    "task": {"collation_compatible": "strict"},
                },
            ],
        }

        MysqlDtsPrecheckFlow(root_id="root-1", data=data).run_flow()

        self.assertEqual(mock_subflow.call_count, 2)
        row0_codes = mock_subflow.call_args_list[0].kwargs["enabled_codes"]
        row1_codes = mock_subflow.call_args_list[1].kwargs["enabled_codes"]
        self.assertIsNotNone(row0_codes)
        self.assertNotIn("charset_collation", row0_codes)
        self.assertIsNone(row1_codes)
