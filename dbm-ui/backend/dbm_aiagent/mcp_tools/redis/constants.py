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
from backend.db_report.enums import MetaCheckSubType
from backend.db_report.enums.redis_sub_type import RedisCheckSubType
from backend.db_report.models import MetaCheckReport, RedisCheckReport
from backend.dbm_aiagent.mcp_tools.redis.enums import RedisReportSubtype

REPORT_SUBTYPE_MAP = {
    RedisReportSubtype.EXPORTER: RedisCheckSubType.Exporter,
    RedisReportSubtype.CLUSTER_CAPACITY_GROWTH_RISK: RedisCheckSubType.ClusterCapacityGrowthRisk,
    RedisReportSubtype.BACKEND_LOAD_SKEW: RedisCheckSubType.BackendLoadSkew,
    RedisReportSubtype.BACKEND_DATA_SKEW: RedisCheckSubType.BackendDataSkew,
    RedisReportSubtype.PROXY_LOAD_SKEW: RedisCheckSubType.ProxyLoadSkew,
    RedisReportSubtype.CONFIG_INCONSISTENT: RedisCheckSubType.ConfigInconsistent,
    RedisReportSubtype.AFFINITY_VIOLATION: MetaCheckSubType.AffinityViolation,
    RedisReportSubtype.ISOLATED_INSTANCE: MetaCheckSubType.AloneInstance,
    RedisReportSubtype.STATUS_ABNORMAL: MetaCheckSubType.StatusAbnormal,
    RedisReportSubtype.ENTRY_INCONSISTENT: MetaCheckSubType.EntryInconsistent,
}

# Different report types may use different models
REPORT_MODEL_MAP = {
    RedisReportSubtype.EXPORTER: RedisCheckReport,
    RedisReportSubtype.CLUSTER_CAPACITY_GROWTH_RISK: RedisCheckReport,
    RedisReportSubtype.BACKEND_LOAD_SKEW: RedisCheckReport,
    RedisReportSubtype.BACKEND_DATA_SKEW: RedisCheckReport,
    RedisReportSubtype.PROXY_LOAD_SKEW: RedisCheckReport,
    RedisReportSubtype.CONFIG_INCONSISTENT: RedisCheckReport,
    RedisReportSubtype.AFFINITY_VIOLATION: MetaCheckReport,
    RedisReportSubtype.ISOLATED_INSTANCE: MetaCheckReport,
    RedisReportSubtype.STATUS_ABNORMAL: MetaCheckReport,
    RedisReportSubtype.ENTRY_INCONSISTENT: MetaCheckReport,
}

# Subtypes that the MCP agent is allowed to create via add_report_record.
CREATABLE_REPORT_SUBTYPES = frozenset(
    {
        RedisReportSubtype.CLUSTER_CAPACITY_GROWTH_RISK,
    }
)


def get_creatable_subtype_choices():
    """Choices for add_report_record subtype field."""
    return [(st.value, RedisReportSubtype.get_choice_label(st)) for st in CREATABLE_REPORT_SUBTYPES]
