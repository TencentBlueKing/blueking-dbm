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
import pytest

from backend.configuration.constants import DBType
from backend.db_report.enums import ReportStateType, ReportType
from backend.db_report.enums.redis_sub_type import RedisCheckSubType
from backend.db_report.models.redis_check_report import RedisCheckReport
from backend.db_report.portrait.redis_dimensions import RedisPortraitDimensionCode
from backend.db_report.register import db_report_maps
from backend.db_report.views.redis.redis_agent_check_view import RedisAgentUniversalCheckReportViewSet
from backend.db_report.views.redis.redis_skew_check_view import RedisSkewCheckReportViewSet


def test_skew_and_agent_check_subtypes_enums():
    assert ReportType.SKEW_CHECK.value == "skew_check"
    assert RedisCheckSubType.ProxyLoadSkew.value == "proxy_load_skew"
    assert RedisCheckSubType.get_skew_check_subtypes() == [
        RedisCheckSubType.BackendDataSkew,
        RedisCheckSubType.BackendLoadSkew,
        RedisCheckSubType.ProxyLoadSkew,
    ]
    assert RedisCheckSubType.get_agent_check_subtypes() == [
        RedisCheckSubType.ClusterCapacityGrowthRisk,
    ]


def test_skew_report_viewset_registered_and_metadata():
    assert RedisSkewCheckReportViewSet.report_type == ReportType.SKEW_CHECK
    assert RedisSkewCheckReportViewSet in db_report_maps[DBType.Redis]
    title_names = [col["name"] for col in RedisSkewCheckReportViewSet.report_title]
    assert "subtype" in title_names
    assert "failed_days" in title_names
    assert "state" in title_names


def test_load_capacity_portrait_description_lists_skew_prefixes():
    desc = RedisPortraitDimensionCode.LOAD_CAPACITY.description
    assert "[数据倾斜]" in desc
    assert "[负载倾斜]" in desc
    assert "[Proxy倾斜]" in desc


@pytest.mark.django_db
def test_skew_and_agent_viewset_querysets_partition_subtypes():
    common = dict(
        cluster_id=101,
        cluster="skew.test.db",
        cluster_type="TwemproxyRedisInstance",
        bk_biz_id=1001,
        bk_cloud_id=0,
        report_day=20261225,
        shard="redis_master",
        instance="all",
        state=ReportStateType.WARNING.value,
        msg="test",
        creator="system",
        updater="system",
    )
    RedisCheckReport.objects.create(subtype=RedisCheckSubType.BackendDataSkew.value, **common)
    RedisCheckReport.objects.create(subtype=RedisCheckSubType.BackendLoadSkew.value, **common)
    RedisCheckReport.objects.create(subtype=RedisCheckSubType.ProxyLoadSkew.value, **common)
    RedisCheckReport.objects.create(subtype=RedisCheckSubType.ClusterCapacityGrowthRisk.value, **common)
    RedisCheckReport.objects.create(subtype=RedisCheckSubType.Exporter.value, **common)

    skew_subtypes = set(RedisSkewCheckReportViewSet.queryset.filter(cluster_id=101).values_list("subtype", flat=True))
    agent_subtypes = set(
        RedisAgentUniversalCheckReportViewSet.queryset.filter(cluster_id=101).values_list("subtype", flat=True)
    )

    assert skew_subtypes == {"backend_data_skew", "backend_load_skew", "proxy_load_skew"}
    assert agent_subtypes == {"cluster_capacity_growth_risk"}


def test_mcp_report_mappings_keep_skew_subtypes_read_only():
    from backend.dbm_aiagent.mcp_tools.redis.constants import (
        CREATABLE_REPORT_SUBTYPES,
        REPORT_MODEL_MAP,
        REPORT_SUBTYPE_MAP,
    )
    from backend.dbm_aiagent.mcp_tools.redis.enums import RedisReportSubtype

    assert REPORT_SUBTYPE_MAP[RedisReportSubtype.PROXY_LOAD_SKEW] == RedisCheckSubType.ProxyLoadSkew
    assert REPORT_MODEL_MAP[RedisReportSubtype.PROXY_LOAD_SKEW] is RedisCheckReport
    assert RedisReportSubtype.BACKEND_DATA_SKEW not in CREATABLE_REPORT_SUBTYPES
    assert RedisReportSubtype.BACKEND_LOAD_SKEW not in CREATABLE_REPORT_SUBTYPES
    assert RedisReportSubtype.PROXY_LOAD_SKEW not in CREATABLE_REPORT_SUBTYPES
    assert CREATABLE_REPORT_SUBTYPES == frozenset({RedisReportSubtype.CLUSTER_CAPACITY_GROWTH_RISK})
