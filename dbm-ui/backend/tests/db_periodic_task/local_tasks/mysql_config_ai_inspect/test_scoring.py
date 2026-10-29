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

from backend.db_meta.enums import ClusterType

pytestmark = pytest.mark.django_db


def _valid_checks(consistency_status="completed"):
    return [
        {"code": "config_rationality", "status": "completed", "reason": "checked against spec"},
        {"code": "config_consistency", "status": consistency_status, "reason": "checked nodes"},
        {"code": "version_compatibility", "status": "completed", "reason": "checked version"},
    ]


def _finding(**overrides):
    item = {
        "issue_key": "durability:innodb_flush_log_at_trx_commit:master",
        "category": "durability",
        "parameters": ["innodb_flush_log_at_trx_commit"],
        "scope": {"role": "master", "instances": ["1.1.1.1:3306"]},
        "severity": "medium",
        "evidence": "current=2, recommended=1",
        "impact": "may lose 1s transactions",
    }
    item.update(overrides)
    return item


def test_score_perfect_when_no_findings(scoring_mod):
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": []},
        ClusterType.TenDBHA.value,
    )
    assert score == 100.0
    assert detail["status"] == "scored"
    assert detail["total_deduction"] == 0
    assert detail["cap_applied"] is False


def test_score_deduction_and_high_risk_cap(scoring_mod):
    # 2 medium + 3 low -> 100 - 13 = 87
    findings = [_finding(issue_key=f"m{i}", severity="medium") for i in range(2)] + [
        _finding(issue_key=f"l{i}", severity="low") for i in range(3)
    ]
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": findings},
        ClusterType.TenDBHA.value,
    )
    assert score == 87.0
    assert detail["cap_applied"] is False

    # 1 high -> base 85, capped at 60
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": [_finding(severity="high")]},
        ClusterType.TenDBHA.value,
    )
    assert score == 60.0
    assert detail["base_score"] == 85
    assert detail["high_risk_cap"] == 60
    assert detail["cap_applied"] is True

    # 4 high -> base 40, below cap so cap_applied=False
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": [_finding(issue_key=f"h{i}", severity="high") for i in range(4)]},
        ClusterType.TenDBHA.value,
    )
    assert score == 40.0
    assert detail["cap_applied"] is False

    # 10 high -> floored at 0
    score, _ = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": [_finding(issue_key=f"h{i}", severity="high") for i in range(10)]},
        ClusterType.TenDBHA.value,
    )
    assert score == 0.0


def test_deduplicate_merges_instances_and_takes_max_severity(scoring_mod):
    findings = [
        _finding(
            issue_key=" Conn:Max_Connections:Master ",
            parameters=["Max_Connections"],
            scope={"role": "Master", "instances": ["1.1.1.2:3306"]},
            severity="medium",
        ),
        _finding(
            issue_key="conn:max_connections:master",
            parameters=["max_connections"],
            scope={"role": "master", "instances": ["1.1.1.1:3306"]},
            severity="high",
        ),
    ]
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": findings},
        ClusterType.TenDBCluster.value,
    )
    assert score == 60.0
    assert len(detail["deductions"]) == 1
    ded = detail["deductions"][0]
    assert ded["severity"] == "high"
    assert ded["scope"]["instances"] == ["1.1.1.1:3306", "1.1.1.2:3306"]
    assert ded["source_indices"] == [0, 1]


def test_conflict_in_same_dedup_group_returns_none(scoring_mod):
    findings = [
        _finding(issue_key="dup:k", category="resource", parameters=["max_connections"]),
        _finding(issue_key="dup:k", category="performance", parameters=["max_connections"]),
    ]
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": findings},
        ClusterType.TenDBHA.value,
    )
    assert score is None
    assert detail["status"] == "unavailable"
    assert detail["errors"]


def test_tendbsingle_allows_not_applicable_consistency_check(scoring_mod):
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(consistency_status="not_applicable"), "findings": []},
        ClusterType.TenDBSingle.value,
    )
    assert score == 100.0
    assert detail["status"] == "scored"

    ha_score, ha_detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(consistency_status="not_applicable"), "findings": []},
        ClusterType.TenDBHA.value,
    )
    assert ha_score is None
    assert ha_detail["errors"]


@pytest.mark.parametrize(
    "parsed",
    [
        {"checks": _valid_checks(consistency_status="insufficient_data"), "findings": []},
        {"checks": _valid_checks()[:2], "findings": []},
        {"checks": _valid_checks(), "findings": [_finding(severity="critical")]},
        {"checks": _valid_checks(), "findings": [_finding(issue_key="bad key!")]},
        {"checks": _valid_checks(), "findings": [_finding(evidence="   ")]},
    ],
)
def test_invalid_checks_or_findings_return_none(scoring_mod, parsed):
    score, detail = scoring_mod.calculate_config_score(parsed, ClusterType.TenDBHA.value)
    assert score is None
    assert detail["status"] == "unavailable"
    assert detail["errors"]


def test_non_json_nan_is_sanitized_to_unavailable(scoring_mod):
    score, detail = scoring_mod.calculate_config_score(
        {"checks": _valid_checks(), "findings": [{"bad": float("nan")}]},
        ClusterType.TenDBHA.value,
    )
    assert score is None
    assert detail["checks"] is None
    assert detail["findings"] is None
    assert detail["errors"]
