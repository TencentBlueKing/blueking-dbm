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
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.db import connections
from django.db.models import Q
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from backend.configuration.constants import DBType
from backend.configuration.models import DBAdministrator
from backend.db_meta.enums import ClusterType
from backend.db_report.counters import _can_merge_queryset, _where_to_q, calc_report_count
from backend.db_report.enums import MetaCheckSubType, ReportStateType
from backend.db_report.models import MetaCheckReport


class TestCalcReportCount(TestCase):
    """验证 calc_report_count 的合并聚合口径、剪枝与查询次数收敛。"""

    databases = {"default", "report_db"}

    def setUp(self):
        self.user = "tester"
        # mysql: 1001 为主 DBA，1002 为协助 DBA，1003 被排除
        DBAdministrator.objects.create(bk_biz_id=1001, db_type=DBType.MySQL, users=[self.user, "other"])
        DBAdministrator.objects.create(bk_biz_id=1002, db_type=DBType.MySQL, users=["owner", self.user])
        DBAdministrator.objects.create(bk_biz_id=1003, db_type=DBType.MySQL, users=[self.user])
        # redis: 1002 为主 DBA
        DBAdministrator.objects.create(bk_biz_id=1002, db_type=DBType.Redis, users=[self.user])
        # tendbcluster: 不给该用户配置，验证空业务剪枝

        now = timezone.now()
        old = now - timedelta(days=3)

        # MySQL 主 DBA 异常记录
        MetaCheckReport.objects.create(
            bk_biz_id=1001,
            cluster="c1.db",
            cluster_type=ClusterType.TenDBHA.value,
            state=ReportStateType.ABNORMAL,
        )
        # MySQL 主 DBA 正常记录（不计入）
        MetaCheckReport.objects.create(
            bk_biz_id=1001,
            cluster="c2.db",
            cluster_type=ClusterType.TenDBHA.value,
            state=ReportStateType.NORMAL,
        )
        # MySQL 协助 DBA 预警记录
        MetaCheckReport.objects.create(
            bk_biz_id=1002,
            cluster="c3.db",
            cluster_type=ClusterType.TenDBHA.value,
            state=ReportStateType.WARNING,
        )
        # 全局排除业务（不计入）
        MetaCheckReport.objects.create(
            bk_biz_id=1003,
            cluster="c4.db",
            cluster_type=ClusterType.TenDBHA.value,
            state=ReportStateType.ABNORMAL,
        )
        # Redis 两个不同 subtype 的异常记录
        MetaCheckReport.objects.create(
            bk_biz_id=1002,
            cluster="r1.db",
            subtype=MetaCheckSubType.AloneInstance.value,
            state=ReportStateType.ABNORMAL,
        )
        MetaCheckReport.objects.create(
            bk_biz_id=1002,
            cluster="r2.db",
            subtype=MetaCheckSubType.StatusAbnormal.value,
            state=ReportStateType.WARNING,
        )
        # 超过 1 天窗口的旧记录（time_range="now -1d" 不计入）
        old_obj = MetaCheckReport.objects.create(
            bk_biz_id=1001,
            cluster="old.db",
            cluster_type=ClusterType.TenDBHA.value,
            state=ReportStateType.ABNORMAL,
        )
        MetaCheckReport.objects.filter(pk=old_obj.pk).update(create_at=old)

        self.fake_report_maps = {
            DBType.MySQL: [
                SimpleNamespace(
                    report_type="mysql_meta",
                    queryset=MetaCheckReport.objects.filter(cluster_type__in=[ClusterType.TenDBHA.value]).order_by(
                        "-create_at"
                    ),
                ),
            ],
            DBType.Redis: [
                SimpleNamespace(
                    report_type="redis_alone",
                    queryset=MetaCheckReport.objects.filter(subtype=MetaCheckSubType.AloneInstance.value),
                ),
                SimpleNamespace(
                    report_type="redis_status",
                    queryset=MetaCheckReport.objects.filter(subtype=MetaCheckSubType.StatusAbnormal.value),
                ),
            ],
            DBType.TenDBCluster: [
                SimpleNamespace(
                    report_type="tc_meta",
                    queryset=MetaCheckReport.objects.filter(cluster_type=ClusterType.TenDBCluster.value),
                ),
            ],
        }

    def test_merged_count_and_query_reduction(self):
        """同表 3 个有效视图应合并为 1 条聚合 SQL，DBA 仅 1 次查询，且空业务组件返回 0。"""
        with (
            patch("backend.db_report.counters.db_report_maps", self.fake_report_maps),
            patch("backend.db_report.counters.SystemSettings.get_setting_value", return_value=[1003]),
            CaptureQueriesContext(connections["default"]) as default_ctx,
            CaptureQueriesContext(connections["report_db"]) as report_ctx,
        ):
            result = calc_report_count(self.user, time_range="now -1d")

        # 仅 1 次 DBAdministrator 查询 + 1 次 MetaCheckReport 合并聚合 SQL
        self.assertEqual(len(default_ctx), 1)
        self.assertEqual(len(report_ctx), 1)
        self.assertEqual(result[DBType.MySQL]["mysql_meta"], {"manage_count": 1, "assist_count": 1})
        self.assertEqual(result[DBType.Redis]["redis_alone"], {"manage_count": 1, "assist_count": 0})
        self.assertEqual(result[DBType.Redis]["redis_status"], {"manage_count": 1, "assist_count": 0})
        self.assertEqual(result[DBType.TenDBCluster]["tc_meta"], {"manage_count": 0, "assist_count": 0})

    def test_bk_biz_id_filter_and_min_time_range_isolation(self):
        """指定 bk_biz_id 过滤生效，且不同 min_time_range_days 会拆分为独立分组。"""
        report_maps = {
            DBType.MySQL: [
                SimpleNamespace(
                    report_type="mysql_daily",
                    min_time_range_days=None,
                    queryset=MetaCheckReport.objects.filter(cluster_type=ClusterType.TenDBHA.value),
                ),
                SimpleNamespace(
                    report_type="mysql_weekly",
                    min_time_range_days=8,
                    queryset=MetaCheckReport.objects.filter(cluster_type=ClusterType.TenDBHA.value),
                ),
            ],
        }
        with (
            patch("backend.db_report.counters.db_report_maps", report_maps),
            patch("backend.db_report.counters.SystemSettings.get_setting_value", return_value=[1003]),
            CaptureQueriesContext(connections["default"]) as default_ctx,
            CaptureQueriesContext(connections["report_db"]) as report_ctx,
        ):
            result = calc_report_count(self.user, time_range="now -1d", bk_biz_id=1001)

        # 1 次 DBA + 2 次（不同 min_time_range_days 不合并）
        self.assertEqual(len(default_ctx), 1)
        self.assertEqual(len(report_ctx), 2)
        self.assertEqual(result[DBType.MySQL]["mysql_daily"], {"manage_count": 1, "assist_count": 0})
        self.assertEqual(result[DBType.MySQL]["mysql_weekly"], {"manage_count": 2, "assist_count": 0})

    def test_where_to_q_fallback_on_unknown_node(self):
        """遇到不可解析的 where 节点返回 None，calc_report_count 自动回退单条查询。"""
        self.assertIsNone(_where_to_q(object()))

        with (
            patch("backend.db_report.counters.db_report_maps", self.fake_report_maps),
            patch("backend.db_report.counters.SystemSettings.get_setting_value", return_value=[1003]),
            patch("backend.db_report.counters._where_to_q", return_value=None),
            CaptureQueriesContext(connections["default"]) as default_ctx,
            CaptureQueriesContext(connections["report_db"]) as report_ctx,
        ):
            result = calc_report_count(self.user, time_range="now -1d")

        # 1 次 DBA + 3 次单表回退（空业务 tc_meta 仍被剪枝）
        self.assertEqual(len(default_ctx), 1)
        self.assertEqual(len(report_ctx), 3)
        self.assertEqual(result[DBType.MySQL]["mysql_meta"], {"manage_count": 1, "assist_count": 1})
        self.assertEqual(result[DBType.Redis]["redis_alone"], {"manage_count": 1, "assist_count": 0})
        self.assertEqual(result[DBType.Redis]["redis_status"], {"manage_count": 1, "assist_count": 0})
        self.assertEqual(result[DBType.TenDBCluster]["tc_meta"], {"manage_count": 0, "assist_count": 0})

    def test_where_to_q_preserves_boolean_structure(self):
        """验证 OR / 取反条件转换后与原 queryset 语义一致。"""
        qs = MetaCheckReport.objects.filter(
            (Q(cluster="c1.db") | Q(cluster="c3.db")) & ~Q(state=ReportStateType.NORMAL)
        )
        converted = _where_to_q(qs.query.where)
        self.assertIsNotNone(converted)
        self.assertEqual(
            set(MetaCheckReport.objects.filter(converted).values_list("cluster", flat=True)),
            {"c1.db", "c3.db"},
        )

    def test_merged_query_pushes_report_filters_to_where(self):
        """验证同表合并聚合时将各视图 report_q 并集下推至 WHERE。"""
        with (
            patch("backend.db_report.counters.db_report_maps", self.fake_report_maps),
            patch("backend.db_report.counters.SystemSettings.get_setting_value", return_value=[1003]),
            CaptureQueriesContext(connections["report_db"]) as report_ctx,
        ):
            calc_report_count(self.user, time_range="now -1d")

        self.assertEqual(len(report_ctx), 1)
        sql = report_ctx[0]["sql"]
        where_clause = sql.split("WHERE", 1)[1]
        self.assertIn("cluster_type", where_clause)
        self.assertIn("subtype", where_clause)

    def test_can_merge_queryset_guards_modifiers(self):
        """验证 distinct / union / annotate / slice 查询会被守卫拦截，不参与同表合并。"""
        base_qs = MetaCheckReport.objects.filter(cluster_type=ClusterType.TenDBHA.value)
        self.assertTrue(_can_merge_queryset(base_qs))
        self.assertFalse(_can_merge_queryset(base_qs.distinct()))
        self.assertFalse(_can_merge_queryset(base_qs.union(base_qs)))
        self.assertFalse(_can_merge_queryset(base_qs[:10]))
        annotated_qs = base_qs.annotate(dummy=Q(pk__gt=0))
        self.assertFalse(_can_merge_queryset(annotated_qs))
