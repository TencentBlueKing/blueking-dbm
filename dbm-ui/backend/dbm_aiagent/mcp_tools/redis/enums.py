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
from blue_krill.data_types.enum import EnumField, StrStructuredEnum


class RedisReportSubtype(StrStructuredEnum):
    """Redis check report subtype choices used by MCP report tools. For mapping into db_report.SubType."""

    AFFINITY_VIOLATION = EnumField("affinity_violation", "Affinity violation")
    ISOLATED_INSTANCE = EnumField("isolated_instance", "Isolated instance")
    STATUS_ABNORMAL = EnumField("status_abnormal", "Status abnormal")
    # Unified conf check: role mismatch + predixy server fail/conf drift.
    CONFIG_INCONSISTENT = EnumField("config_inconsistent", "Config inconsistent")
    ENTRY_INCONSISTENT = EnumField("entry_inconsistent", "Entry inconsistent")
    EXPORTER = EnumField("exporter", "Exporter")

    # Agent check subtypes
    CLUSTER_CAPACITY_GROWTH_RISK = EnumField("cluster_capacity_growth_risk", "Cluster capacity growth risk")

    # Skew check subtypes (deterministic; read-only in MCP reports)
    BACKEND_LOAD_SKEW = EnumField("backend_load_skew", "Backend load skew")
    BACKEND_DATA_SKEW = EnumField("backend_data_skew", "Backend data skew")
    PROXY_LOAD_SKEW = EnumField("proxy_load_skew", "Proxy load skew")
