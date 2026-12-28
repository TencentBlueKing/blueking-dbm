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

import pytest
from drf_spectacular.generators import SchemaGenerator
from rest_framework.routers import DefaultRouter

from backend.db_services.redis.metrics.enums import MetricsGroupBy, MetricType
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import MCP_TOOLS_REGISTRY
from backend.dbm_aiagent.mcp_tools.redis.serializers.redis_metrics import (
    RedisClusterBackendSeriesInputSerializer,
    RedisClusterBackendStatsInputSerializer,
    RedisClusterProxySeriesInputSerializer,
    RedisClusterProxyStatsInputSerializer,
    RedisInstanceSeriesInputSerializer,
    RedisInstanceStatsInputSerializer,
    RedisMachineSeriesInputSerializer,
    RedisMachineStatsInputSerializer,
    RedisMetricsSeriesOutputSerializer,
    RedisMetricsStatsOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.redis.views.metrics import RedisMetricsMcpToolsViewSet
from backend.iam_app.handlers.drf_perm.mcp import McpClusterDetailPermission

BASELINE_CORE_METRICS = {
    "cpu_usage",
    "instance_cpu_usage",
    "memory_usage",
    "connections",
    "qps",
    "io_usage",
    "disk_usage",
    "host_latency",
    "command_latency",
}

SERIES_INPUT_SERIALIZERS = [
    RedisClusterProxySeriesInputSerializer,
    RedisClusterBackendSeriesInputSerializer,
    RedisMachineSeriesInputSerializer,
    RedisInstanceSeriesInputSerializer,
]

STATS_INPUT_SERIALIZERS = [
    RedisClusterProxyStatsInputSerializer,
    RedisClusterBackendStatsInputSerializer,
    RedisMachineStatsInputSerializer,
    RedisInstanceStatsInputSerializer,
]

ALL_INPUT_SERIALIZERS = SERIES_INPUT_SERIALIZERS + STATS_INPUT_SERIALIZERS

REMOVED_SERIALIZER_ANTI_PATTERNS = [
    "rarely needed",
    "single resolved cluster",
    "single ip:port",
    "scale-out, scale-in",
    "single aggregate across",
    "aggregate across all requested",
    "[Resource]",
    "[Throughput]",
    "[Latency]",
    "[Capacity]",
]


def _choice_keys(choice_field):
    return list(choice_field.choices.keys())


CLUSTER_COMMON_FIELDS = {
    "cluster_domains",
    "metric_type",
    "group_by",
    "start_time",
    "end_time",
    "max_len_datapoints",
    "include_meta",
}
MACHINE_COMMON_FIELDS = {
    "ips",
    "metric_type",
    "group_by",
    "start_time",
    "end_time",
    "max_len_datapoints",
    "include_meta",
}
INSTANCE_COMMON_FIELDS = {
    "instances",
    "metric_type",
    "group_by",
    "start_time",
    "end_time",
    "max_len_datapoints",
    "include_meta",
}


class TestRedisMetricsInputSerializersContract:
    @pytest.mark.parametrize(
        "serializer_cls,expected_fields,expected_required,expected_group_by_default,expected_group_by_choices",
        [
            (
                RedisClusterProxySeriesInputSerializer,
                CLUSTER_COMMON_FIELDS,
                {"cluster_domains", "metric_type"},
                [MetricsGroupBy.CLUSTER_DOMAIN.value],
                MetricsGroupBy.get_cluster_api_choices(),
            ),
            (
                RedisClusterProxyStatsInputSerializer,
                CLUSTER_COMMON_FIELDS,
                {"cluster_domains", "metric_type"},
                [MetricsGroupBy.CLUSTER_DOMAIN.value],
                MetricsGroupBy.get_cluster_api_choices(),
            ),
            (
                RedisClusterBackendSeriesInputSerializer,
                CLUSTER_COMMON_FIELDS,
                {"cluster_domains", "metric_type"},
                [MetricsGroupBy.CLUSTER_DOMAIN.value],
                MetricsGroupBy.get_cluster_api_choices(),
            ),
            (
                RedisClusterBackendStatsInputSerializer,
                CLUSTER_COMMON_FIELDS,
                {"cluster_domains", "metric_type"},
                [MetricsGroupBy.CLUSTER_DOMAIN.value],
                MetricsGroupBy.get_cluster_api_choices(),
            ),
            (
                RedisMachineSeriesInputSerializer,
                MACHINE_COMMON_FIELDS,
                {"ips", "metric_type"},
                [MetricsGroupBy.IP.value],
                MetricsGroupBy.get_machine_api_choices(),
            ),
            (
                RedisMachineStatsInputSerializer,
                MACHINE_COMMON_FIELDS,
                {"ips", "metric_type"},
                [MetricsGroupBy.IP.value],
                MetricsGroupBy.get_machine_api_choices(),
            ),
            (
                RedisInstanceSeriesInputSerializer,
                INSTANCE_COMMON_FIELDS,
                {"instances", "metric_type"},
                [MetricsGroupBy.INSTANCE.value],
                MetricsGroupBy.get_instance_api_choices(),
            ),
            (
                RedisInstanceStatsInputSerializer,
                INSTANCE_COMMON_FIELDS,
                {"instances", "metric_type"},
                [MetricsGroupBy.INSTANCE.value],
                MetricsGroupBy.get_instance_api_choices(),
            ),
        ],
    )
    def test_fields_required_and_defaults_preserved(
        self,
        serializer_cls,
        expected_fields,
        expected_required,
        expected_group_by_default,
        expected_group_by_choices,
    ):
        fields = serializer_cls().fields
        assert set(fields.keys()) == expected_fields
        required = {name for name, field in fields.items() if field.required}
        assert required == expected_required

        assert fields["max_len_datapoints"].default == 100
        assert fields["include_meta"].default is False
        assert fields["group_by"].default == expected_group_by_default
        assert fields["group_by"].allow_null is True
        assert _choice_keys(fields["group_by"].child) == expected_group_by_choices

    def test_metric_type_choices_match_enum_and_preserve_baseline(self):
        proxy_expected = [c[0] for c in MetricType.get_proxy_cluster_api_choices()]
        backend_expected = [c[0] for c in MetricType.get_backend_cluster_api_choices()]
        machine_expected = [c[0] for c in MetricType.get_choices()]
        instance_expected = [c[0] for c in MetricType.get_instance_api_choices()]

        for cls in (RedisClusterProxySeriesInputSerializer, RedisClusterProxyStatsInputSerializer):
            choices = _choice_keys(cls().fields["metric_type"])
            assert choices == proxy_expected
            assert (BASELINE_CORE_METRICS | {"latency_distribution"}).issubset(set(choices))
            assert "capacity" not in choices

        for cls in (RedisClusterBackendSeriesInputSerializer, RedisClusterBackendStatsInputSerializer):
            choices = _choice_keys(cls().fields["metric_type"])
            assert choices == backend_expected
            assert (BASELINE_CORE_METRICS | {"capacity"}).issubset(set(choices))
            assert "latency_distribution" not in choices

        for cls in (RedisMachineSeriesInputSerializer, RedisMachineStatsInputSerializer):
            choices = _choice_keys(cls().fields["metric_type"])
            assert choices == machine_expected
            assert set(MetricType.get_values()) == set(choices)
            assert (BASELINE_CORE_METRICS | {"latency_distribution", "capacity"}).issubset(set(choices))

        baseline_instance_metrics = {
            "instance_cpu_usage",
            "connections",
            "qps",
            "host_latency",
            "command_latency",
            "latency_distribution",
            "capacity",
        }
        for cls in (RedisInstanceSeriesInputSerializer, RedisInstanceStatsInputSerializer):
            choices = _choice_keys(cls().fields["metric_type"])
            assert choices == instance_expected
            assert baseline_instance_metrics.issubset(set(choices))
            assert not ({"cpu_usage", "memory_usage", "io_usage", "disk_usage"} & set(choices))

    def test_list_length_bounds_preserved(self):
        for cls in (
            RedisClusterProxySeriesInputSerializer,
            RedisClusterProxyStatsInputSerializer,
            RedisClusterBackendSeriesInputSerializer,
            RedisClusterBackendStatsInputSerializer,
        ):
            field = cls().fields["cluster_domains"]
            assert field.min_length == 1
            assert field.max_length == 50

        for cls in (RedisMachineSeriesInputSerializer, RedisMachineStatsInputSerializer):
            field = cls().fields["ips"]
            assert field.min_length == 1
            assert field.max_length == 100

        for cls in (RedisInstanceSeriesInputSerializer, RedisInstanceStatsInputSerializer):
            empty_slz = cls(data={"instances": [], "metric_type": MetricType.QPS.value})
            assert not empty_slz.is_valid()

            valid_slz = cls(
                data={
                    "instances": [{"ip": "1.1.1.1", "port": 30000 + i} for i in range(100)],
                    "metric_type": MetricType.QPS.value,
                }
            )
            assert valid_slz.is_valid(), valid_slz.errors

            too_many_slz = cls(
                data={
                    "instances": [{"ip": "1.1.1.1", "port": 30000 + i} for i in range(101)],
                    "metric_type": MetricType.QPS.value,
                }
            )
            assert not too_many_slz.is_valid()

    def test_series_vs_stats_max_len_datapoints_help_text_distinct(self):
        series_texts = {str(cls().fields["max_len_datapoints"].help_text) for cls in SERIES_INPUT_SERIALIZERS}
        stats_texts = {str(cls().fields["max_len_datapoints"].help_text) for cls in STATS_INPUT_SERIALIZERS}

        assert len(series_texts) == 1
        assert len(stats_texts) == 1

        series_text = next(iter(series_texts))
        stats_text = next(iter(stats_texts))
        assert series_text != stats_text

        assert "500" in series_text
        assert "<=15" in series_text or "<= 15" in series_text
        assert "returned" in series_text.lower()

        assert "sampling resolution" in stats_text.lower()
        assert "no 500" in stats_text.lower()
        assert "hard limit: 500" not in stats_text.lower()
        assert "without increasing response size" in stats_text.lower()

    def test_max_len_datapoints_is_not_first_field(self):
        for cls in ALL_INPUT_SERIALIZERS:
            field_order = list(cls().fields.keys())
            assert field_order[0] != "max_len_datapoints", f"{cls.__name__} placed max_len_datapoints first"

    def test_metric_type_help_text_retains_semantic_caveats(self):
        for cls in (RedisClusterProxySeriesInputSerializer, RedisClusterProxyStatsInputSerializer):
            text = str(cls().fields["metric_type"].help_text)
            for token in ("cpu_usage", "host multi-core", "instance_cpu_usage", "Predixy", "auto-break down"):
                assert token in text, f"{cls.__name__}.metric_type missing {token!r}"

        for cls in (RedisClusterBackendSeriesInputSerializer, RedisClusterBackendStatsInputSerializer):
            text = str(cls().fields["metric_type"].help_text)
            for token in ("cpu_usage", "host multi-core", "instance_cpu_usage", "auto-breaks down", "mount point"):
                assert token in text, f"{cls.__name__}.metric_type missing {token!r}"

        for cls in (RedisMachineSeriesInputSerializer, RedisMachineStatsInputSerializer):
            text = str(cls().fields["metric_type"].help_text)
            for token in (
                "proxy-only",
                "backend-only",
                "cpu_usage",
                "host multi-core",
                "instance_cpu_usage",
                "Predixy",
                "auto-break down",
            ):
                assert token in text, f"{cls.__name__}.metric_type missing {token!r}"

        for cls in (RedisInstanceSeriesInputSerializer, RedisInstanceStatsInputSerializer):
            text = str(cls().fields["metric_type"].help_text)
            for token in (
                "proxy-only",
                "backend-only",
                "instance_cpu_usage",
                "Predixy",
                "unavailable",
                "auto-break down",
            ):
                assert token in text, f"{cls.__name__}.metric_type missing {token!r}"

    def test_input_and_output_serializers_omit_removed_anti_patterns(self):
        serializers_to_check = ALL_INPUT_SERIALIZERS + [
            RedisMetricsSeriesOutputSerializer,
            RedisMetricsStatsOutputSerializer,
        ]
        for cls in serializers_to_check:
            for field_name, field in cls().fields.items():
                text = str(field.help_text or "")
                for banned in REMOVED_SERIALIZER_ANTI_PATTERNS:
                    assert banned not in text, f"{cls.__name__}.{field_name} still contains {banned!r}: {text}"

    def test_accuracy_of_time_window_grouping_batch_and_output_docs(self):
        for cls in ALL_INPUT_SERIALIZERS:
            fields = cls().fields
            start_help = str(fields["start_time"].help_text)
            end_help = str(fields["end_time"].help_text)
            assert "ISO 8601" in start_help and "timezone" in start_help.lower()
            assert "ISO 8601" in end_help and "timezone" in end_help.lower()
            assert "300s" in end_help

        for cls in (
            RedisClusterProxySeriesInputSerializer,
            RedisClusterProxyStatsInputSerializer,
            RedisClusterBackendSeriesInputSerializer,
            RedisClusterBackendStatsInputSerializer,
        ):
            assert "50" in str(cls().fields["cluster_domains"].help_text)
            gb_help = str(cls().fields["group_by"].help_text)
            assert "['cluster_domain']" in gb_help
            assert "null" in gb_help
            assert "no cross-cluster aggregate" in gb_help

        for cls in (RedisMachineSeriesInputSerializer, RedisMachineStatsInputSerializer):
            assert "100" in str(cls().fields["ips"].help_text)
            gb_help = str(cls().fields["group_by"].help_text)
            assert "['ip']" in gb_help
            assert "null" in gb_help
            assert "no cross-IP aggregate" in gb_help

        for cls in (RedisInstanceSeriesInputSerializer, RedisInstanceStatsInputSerializer):
            assert "100" in str(cls().fields["instances"].help_text)
            gb_help = str(cls().fields["group_by"].help_text)
            assert "['instance']" in gb_help
            assert "null" in gb_help
            assert "no cross-instance aggregate" in gb_help

        series_out_help = str(RedisMetricsSeriesOutputSerializer().fields["series"].help_text)
        assert "group_by" in series_out_help
        assert "ip at machine scope" in series_out_help
        assert "ip:port" in series_out_help
        assert "bytes (capacity)" in series_out_help
        assert "used@<mount_point>" in series_out_help
        assert "used@<ip>@<mount_point>" in series_out_help

        stats_out_help = str(RedisMetricsStatsOutputSerializer().fields["statistics"].help_text)
        for token in (
            "min",
            "max",
            "avg",
            "median",
            "p95",
            "cv",
            "trend",
            "latest",
            "bytes (capacity)",
            "used@<mount_point>",
        ):
            assert token in stats_out_help


EXPECTED_OPERATION_IDS = {
    "redis_metrics_query_cluster_proxy_series",
    "redis_metrics_query_cluster_proxy_stats",
    "redis_metrics_query_cluster_master_series",
    "redis_metrics_query_cluster_master_stats",
    "redis_metrics_query_cluster_slave_series",
    "redis_metrics_query_cluster_slave_stats",
    "redis_metrics_query_machine_series",
    "redis_metrics_query_machine_stats",
    "redis_metrics_query_instance_series",
    "redis_metrics_query_instance_stats",
}


def _collect_descriptions(obj) -> list[str]:
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "description" and isinstance(v, str):
                found.append(v)
            else:
                found.extend(_collect_descriptions(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_collect_descriptions(item))
    return found


def _resolve_refs(node, components, seen=None):
    if seen is None:
        seen = set()
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if ref in seen:
                return {}
            target = components.get("schemas", {}).get(ref.split("/")[-1], {})
            return _resolve_refs(target, components, seen | {ref})
        return {k: _resolve_refs(v, components, seen) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_refs(item, components, seen) for item in node]
    return node


@pytest.fixture(scope="module")
def redis_metrics_openapi_schema():
    router = DefaultRouter()
    router.register(r"metrics", RedisMetricsMcpToolsViewSet, basename="mcp-redis-query-metric")
    generator = SchemaGenerator(patterns=router.urls)
    # McpToolsViewSetMeta injects User.objects.get(...) in initialize_request when DEBUG_MCP=True.
    # Patch User.objects.get so schema generation stays pure unit-level without DB access.
    fake_user = SimpleNamespace(username="test", is_authenticated=True)
    with patch("backend.dbm_aiagent.mcp_tools.views.User.objects.get", return_value=fake_user):
        return generator.get_schema(request=None, public=True)


@pytest.fixture(scope="module")
def redis_metrics_operations(redis_metrics_openapi_schema):
    ops = {}
    for methods in redis_metrics_openapi_schema.get("paths", {}).values():
        for op in methods.values():
            op_id = op.get("operationId")
            if op_id:
                ops[op_id] = op
    return ops


class TestRedisMetricsOpenApiSchema:
    def test_all_ten_operation_ids_registrations_tags_and_permissions_preserved(self, redis_metrics_operations):
        assert set(redis_metrics_operations.keys()) == EXPECTED_OPERATION_IDS

        registered_metrics = set(MCP_TOOLS_REGISTRY[DBMMcpTools.REDIS_METRICS])
        assert EXPECTED_OPERATION_IDS.issubset(registered_metrics)

        public_market = set(MCP_TOOLS_REGISTRY[DBMMcpTools.DBM_PUBLIC_MARKET])
        assert (EXPECTED_OPERATION_IDS & public_market) == {
            "redis_metrics_query_cluster_proxy_series",
            "redis_metrics_query_cluster_master_series",
        }

        for op_id, op in redis_metrics_operations.items():
            tags = set(op.get("tags", []))
            assert DBMMCPTags.READ in tags
            assert "mcp-tools" in tags

        for action_name in (
            "query_cluster_proxy_series",
            "query_cluster_proxy_stats",
            "query_cluster_master_series",
            "query_cluster_master_stats",
            "query_cluster_slave_series",
            "query_cluster_slave_stats",
            "query_machine_series",
            "query_machine_stats",
            "query_instance_series",
            "query_instance_stats",
        ):
            fn = getattr(RedisMetricsMcpToolsViewSet, action_name)
            assert getattr(fn, "is_mcp_tool", False) is True
            assert getattr(fn, "mcp_permission_classes", None) == [McpClusterDetailPermission]

    def test_top_level_descriptions_compact_and_role_differentiated(self, redis_metrics_operations):
        for op_id, op in redis_metrics_operations.items():
            desc = op.get("description", "")
            assert desc, f"{op_id} missing description"
            assert len(desc) <= 240, f"{op_id} description too long ({len(desc)} chars): {desc}"
            assert "Applicable metrics:" not in desc
            assert "memory_usage, io_usage, disk_usage" not in desc

            if op_id.endswith("_stats"):
                for token in ("min", "max", "avg", "median", "p95", "cv", "trend", "latest"):
                    assert token in desc, f"{op_id} missing stats token {token!r}"
                assert "preferred" in desc.lower()
                assert "overview" in desc.lower()
            else:
                assert op_id.endswith("_series")
                assert "time-series" in desc.lower()
                assert "max_len_datapoints<=15" in desc or "max_len_datapoints <= 15" in desc

            if "_machine_" in op_id or "_instance_" in op_id:
                assert "100" in desc
                assert "auto-resolved" in desc.lower()
                assert "a specific machine" not in desc.lower()
                assert "a specific instance" not in desc.lower()

    def test_rendered_series_vs_stats_max_len_datapoints_descriptions(
        self, redis_metrics_openapi_schema, redis_metrics_operations
    ):
        components = redis_metrics_openapi_schema.get("components", {})
        series_descs = set()
        stats_descs = set()

        for op_id, op in redis_metrics_operations.items():
            req_schema = _resolve_refs(
                op["requestBody"]["content"]["application/json"]["schema"],
                components,
            )
            prop = req_schema["properties"]["max_len_datapoints"]
            assert prop["default"] == 100
            desc = prop["description"]
            if op_id.endswith("_series"):
                series_descs.add(desc)
            else:
                stats_descs.add(desc)

        assert len(series_descs) == 1
        assert len(stats_descs) == 1
        series_desc = next(iter(series_descs))
        stats_desc = next(iter(stats_descs))
        assert series_desc != stats_desc
        assert "500" in series_desc and "<=15" in series_desc
        assert "sampling resolution" in stats_desc.lower()
        assert "no 500" in stats_desc.lower()
        assert "hard limit: 500" not in stats_desc.lower()
        assert "without increasing response size" in stats_desc.lower()

    def test_per_operation_request_response_bindings_and_no_component_docstrings(
        self, redis_metrics_openapi_schema, redis_metrics_operations
    ):
        components = redis_metrics_openapi_schema.get("components", {})

        for name, comp in components.get("schemas", {}).items():
            if name.endswith("InputRequest") or name in ("RedisMetricsSeriesOutput", "RedisMetricsStatsOutput"):
                assert comp.get("description") is None, f"{name} should not emit redundant object docstring"

        proxy_metrics = [c[0] for c in MetricType.get_proxy_cluster_api_choices()]
        backend_metrics = [c[0] for c in MetricType.get_backend_cluster_api_choices()]
        machine_metrics = [c[0] for c in MetricType.get_choices()]
        instance_metrics = [c[0] for c in MetricType.get_instance_api_choices()]

        expected_bindings = {
            "redis_metrics_query_cluster_proxy_series": ("cluster_domains", proxy_metrics, "series"),
            "redis_metrics_query_cluster_proxy_stats": ("cluster_domains", proxy_metrics, "statistics"),
            "redis_metrics_query_cluster_master_series": ("cluster_domains", backend_metrics, "series"),
            "redis_metrics_query_cluster_master_stats": ("cluster_domains", backend_metrics, "statistics"),
            "redis_metrics_query_cluster_slave_series": ("cluster_domains", backend_metrics, "series"),
            "redis_metrics_query_cluster_slave_stats": ("cluster_domains", backend_metrics, "statistics"),
            "redis_metrics_query_machine_series": ("ips", machine_metrics, "series"),
            "redis_metrics_query_machine_stats": ("ips", machine_metrics, "statistics"),
            "redis_metrics_query_instance_series": ("instances", instance_metrics, "series"),
            "redis_metrics_query_instance_stats": ("instances", instance_metrics, "statistics"),
        }

        assert set(expected_bindings.keys()) == EXPECTED_OPERATION_IDS

        for op_id, (scope_field, expected_metrics, response_key) in expected_bindings.items():
            op = redis_metrics_operations[op_id]
            req_schema = _resolve_refs(
                op["requestBody"]["content"]["application/json"]["schema"],
                components,
            )
            resp_schema = _resolve_refs(
                op["responses"]["200"]["content"]["application/json"]["schema"],
                components,
            )

            req_props = req_schema["properties"]
            assert scope_field in req_props
            assert scope_field in req_schema.get("required", [])
            assert list(req_props.keys())[0] != "max_len_datapoints"

            metric_prop = req_props["metric_type"]
            rendered_enum = metric_prop.get("enum") or metric_prop["allOf"][0]["enum"]
            assert rendered_enum == expected_metrics

            resp_props = resp_schema["properties"]
            other_key = "statistics" if response_key == "series" else "series"
            assert response_key in resp_props
            assert other_key not in resp_props
            assert "partial_errors" in resp_props

    def test_rendered_schema_omits_anti_patterns_and_meets_size_budget(
        self, redis_metrics_openapi_schema, redis_metrics_operations
    ):
        all_descs = _collect_descriptions(redis_metrics_openapi_schema)
        banned_phrases = REMOVED_SERIALIZER_ANTI_PATTERNS + ["Applicable metrics:"]
        for desc in all_descs:
            for banned in banned_phrases:
                assert banned not in desc, f"Rendered OpenAPI description contains {banned!r}: {desc}"

        components = redis_metrics_openapi_schema.get("components", {})
        total_top_desc = sum(len(op.get("description", "")) for op in redis_metrics_operations.values())
        raw_schema_desc = sum(len(d) for d in all_descs)

        total_json_req_desc = 0
        total_json_resp_desc = 0
        for op in redis_metrics_operations.values():
            req_resolved = _resolve_refs(op["requestBody"]["content"]["application/json"]["schema"], components)
            resp_resolved = _resolve_refs(op["responses"]["200"]["content"]["application/json"]["schema"], components)
            total_json_req_desc += sum(len(d) for d in _collect_descriptions(req_resolved))
            total_json_resp_desc += sum(len(d) for d in _collect_descriptions(resp_resolved))

        assert total_top_desc <= 2200, f"Top-level descriptions exceeded budget: {total_top_desc}"
        assert raw_schema_desc <= 18500, f"Raw schema descriptions exceeded budget: {raw_schema_desc}"
        assert (
            total_top_desc + total_json_req_desc <= 23000
        ), f"Resolved MCP input descriptions exceeded budget: {total_top_desc + total_json_req_desc}"
        full_desc_total = total_top_desc + total_json_req_desc + total_json_resp_desc
        assert full_desc_total <= 30000, f"Full resolved descriptions exceeded budget: {full_desc_total}"
