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
import copy
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from django.utils import timezone

from backend import env
from backend.components import BKMonitorV3Api
from backend.db_meta.models import Cluster
from backend.utils.time import timezone2timestamp

logger = logging.getLogger("root")

HEALTH_STATUS_ORDER = ("green", "yellow", "red")
HEALTH_STATUS_DIMENSION_KEYS = ("color", "status", "health_status")

# 查询模板
UNIFY_QUERY_PARAMS = {
    "query_configs": [
        {
            "data_source_label": "prometheus",
            "data_type_label": "time_series",
            "promql": "",
            "interval": 60,
            "alias": "a",
        }
    ],
    "expression": "a",
    "alias": "a",
    "start_time": 0,
    "end_time": 0,
    "slimit": 500,
    "down_sample_range": "5m",
    "type": "range",
}


# ES 监控指标 PromQL 模板
#
# 数据来源说明：
# 1. 主机层指标走 bkmonitor:dbm_system:*，instance_role 使用 es_master/es_datanode_hot/es_datanode_cold/es_client
#    参考 db_monitor/constants.py 中 ClusterType.Es 的容量表达式与 bk_dataview/dashboards/json/es.json
# 2. ES 自身指标由 dbm_elasticsearch_exporter 采集，数据源前缀
#    bkmonitor:exporter_dbm_elasticsearch_exporter:*，可用指标包含：
#      - elasticsearch_cluster_health_status: 集群健康状态（按 color 标签区分 green/yellow/red，value 为 0/1）
#      - elasticsearch_indices_shards_docs: shard 文档数
#      - elasticsearch_indices_docs_primary: 主分片文档数
#      - elasticsearch_indices_store_size_bytes: 存储大小
#      - elasticsearch_indices_indexing_index_total: 索引写入次数
#      - elasticsearch_indices_indexing_index_time_seconds_total: 索引写入耗时
#      - elasticsearch_indices_search_query_total: 检索次数
#      - elasticsearch_indices_search_query_time_seconds: 检索耗时
#      - elasticsearch_jvm_memory_used_bytes / elasticsearch_jvm_memory_max_bytes: JVM 堆内存
#      - elasticsearch_thread_pool_queue_count: 线程池队列
#      - elasticsearch_thread_pool_rejected_count: 线程池拒绝
#
# 注意：新增 ES 自身指标前，务必先在监控平台指标检索里确认该指标已被采集，
# 不要照抄 ES 官方文档的指标名，否则查询会静默返回空数据。
ES_METRICS_PROMQL = {
    # 1. 集群健康状态（最核心的健康信号）
    "cluster_health_status": {
        "desc": "集群健康状态（按 color 标签区分 green/yellow/red，value 为 0/1）",
        "promql": """max by (cluster_domain, color) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_cluster_health_status{{cluster_domain="{cluster_domain}"}}
        )""",
    },
    # 2. 索引数据规模
    "indices_docs_primary": {
        "desc": "主分片文档总数(条)",
        "promql": """sum by (cluster_domain) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_docs_primary{{cluster_domain="{cluster_domain}"}}
        )""",
    },
    "indices_store_size": {
        "desc": "索引存储总大小(字节)",
        "promql": """sum by (cluster_domain) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_store_size_bytes{{cluster_domain="{cluster_domain}"}}
        )""",
    },
    # 3. 索引写入/检索速率
    "indexing_rate": {
        "desc": "索引写入速率(次/秒)",
        "promql": """sum by (cluster_domain) (
            irate(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_indexing_index_total{{
                    cluster_domain="{cluster_domain}"
                }}[5m]
            )
        )""",
    },
    "search_rate": {
        "desc": "检索速率(次/秒)",
        "promql": """sum by (cluster_domain) (
            irate(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_search_query_total{{
                    cluster_domain="{cluster_domain}"
                }}[5m]
            )
        )""",
    },
    "indexing_latency": {
        "desc": "单次索引写入平均耗时(秒)",
        "promql": """(
            sum by (cluster_domain) (
                irate(
                    bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_indexing_index_time_seconds_total{{
                        cluster_domain="{cluster_domain}"
                    }}[5m]
                )
            )
            /
            sum by (cluster_domain) (
                irate(
                    bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_indexing_index_total{{
                        cluster_domain="{cluster_domain}"
                    }}[5m]
                ) > 0
            )
        )""",
    },
    "search_latency": {
        "desc": "单次检索平均耗时(秒)",
        "promql": """(
            sum by (cluster_domain) (
                irate(
                    bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_search_query_time_seconds{{
                        cluster_domain="{cluster_domain}"
                    }}[5m]
                )
            )
            /
            sum by (cluster_domain) (
                irate(
                    bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_search_query_total{{
                        cluster_domain="{cluster_domain}"
                    }}[5m]
                ) > 0
            )
        )""",
    },
    # 4. 线程池队列/拒绝（写入/搜索排队与拒绝，问题时最先关注）
    "thread_pool_queue_max": {
        "desc": "线程池队列峰值",
        "promql": """max by (cluster_domain) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_thread_pool_queue_count{{cluster_domain="{cluster_domain}"}}
        )""",
    },
    "thread_pool_rejected_max": {
        "desc": "线程池5分钟窗口拒绝增量峰值",
        "promql": """sum by (cluster_domain) (
            increase(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_thread_pool_rejected_count{{
                    cluster_domain="{cluster_domain}"
                }}[5m]
            )
        )""",
    },
    # 5. JVM 堆内存（ES 集群 OOM 与 GC 压力主要指标）
    "jvm_heap_usage_max": {
        "desc": "JVM堆内存峰值使用率(%)",
        "promql": """(
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_used_bytes{{
                    cluster_domain="{cluster_domain}"
                }}
            )
            /
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_max_bytes{{
                    cluster_domain="{cluster_domain}"
                }}
            )
            * 100
        )""",
    },
    # 6. 数据节点 CPU 指标（hot/cold 拆分，便于定位热点）
    "hot_cpu_usage_avg": {
        "desc": "热节点平均CPU利用率(%)",
        "promql": """avg by (cluster_domain) (
            avg_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_datanode_hot"}}[5m]
            )
        )""",
    },
    "hot_cpu_usage_max": {
        "desc": "热节点峰值CPU利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_datanode_hot"}}[5m]
            )
        )""",
    },
    "cold_cpu_usage_avg": {
        "desc": "冷节点平均CPU利用率(%)",
        "promql": """avg by (cluster_domain) (
            avg_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_datanode_cold"}}[5m]
            )
        )""",
    },
    "cold_cpu_usage_max": {
        "desc": "冷节点峰值CPU利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_datanode_cold"}}[5m]
            )
        )""",
    },
    "master_cpu_usage_max": {
        "desc": "Master节点峰值CPU利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_master"}}[5m]
            )
        )""",
    },
    "client_cpu_usage_max": {
        "desc": "Client节点峰值CPU利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:cpu_summary:usage{{cluster_domain="{cluster_domain}",instance_role="es_client"}}[5m]
            )
        )""",
    },
    # 7. 内存指标（主机层内存使用率）
    "hot_memory_usage_max": {
        "desc": "热节点峰值内存利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:mem:pct_used{{cluster_domain="{cluster_domain}",instance_role="es_datanode_hot"}}[5m]
            )
        )""",
    },
    "cold_memory_usage_max": {
        "desc": "冷节点峰值内存利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:mem:pct_used{{cluster_domain="{cluster_domain}",instance_role="es_datanode_cold"}}[5m]
            )
        )""",
    },
    # 8. 磁盘指标（DataNode 承载数据存储，磁盘水位是关键容量指标）
    "hot_disk_usage_max": {
        "desc": "热节点峰值磁盘利用率(%)",
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_datanode_hot",mount_point!=""
                }}[5m]
            )
        )""",
    },
    "cold_disk_usage_max": {
        "desc": "冷节点峰值磁盘利用率(%)",
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_datanode_cold",mount_point!=""
                }}[5m]
            )
        )""",
    },
    # 9. 磁盘 IO 指标（写入瓶颈排查）
    "hot_disk_io_util_max": {
        "desc": "热节点峰值磁盘IO利用率(%)",
        "promql": """max by (cluster_domain, instance) (
            max_over_time(
                bkmonitor:dbm_system:io:util{{cluster_domain="{cluster_domain}",instance_role="es_datanode_hot"}}[5m]
            )
        )""",
    },
    # 10. 网络流量指标
    "client_net_recv": {
        "desc": "Client节点网络入流量(字节/秒)",
        "promql": """sum by (cluster_domain) (
            bkmonitor:dbm_system:net:speed_recv{{cluster_domain="{cluster_domain}",instance_role="es_client"}}
        )""",
    },
    "client_net_sent": {
        "desc": "Client节点网络出流量(字节/秒)",
        "promql": """sum by (cluster_domain) (
            bkmonitor:dbm_system:net:speed_sent{{cluster_domain="{cluster_domain}",instance_role="es_client"}}
        )""",
    },
}


# ES 维度明细指标基础 PromQL 模板（TopN 由查询流程下推到监控侧）
#
# 约定：模板中只允许出现 {cluster_domain} 一个占位符，禁止再拼接其他占位符；
# 标签过滤（label_filters）由 _build_detail_query_params 在 format 之后统一注入到
# 每个 selector 的 {...} 内，模板本身不感知过滤条件。
ES_DETAIL_METRICS_PROMQL = {
    # 索引维度：写入/检索/大小 TopN
    "index_docs_topn": {
        "desc": "索引文档数TopN(条)",
        "dimension": "index",
        "label_key": "index",
        "filter_keys": ("index",),
        "promql": """sum by (index) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_docs_primary{{
                cluster_domain="{cluster_domain}",index!=""
            }}
        )""",
    },
    "index_store_size_topn": {
        "desc": "索引存储大小TopN(字节)",
        "dimension": "index",
        "label_key": "index",
        "filter_keys": ("index",),
        "promql": """sum by (index) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_store_size_bytes{{
                cluster_domain="{cluster_domain}",index!=""
            }}
        )""",
    },
    "index_indexing_rate_topn": {
        "desc": "索引写入速率TopN(次/秒)",
        "dimension": "index",
        "label_key": "index",
        "filter_keys": ("index",),
        "promql": """sum by (index) (
            irate(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_indexing_index_total{{
                    cluster_domain="{cluster_domain}",index!=""
                }}[5m]
            )
        )""",
    },
    "index_search_rate_topn": {
        "desc": "索引检索速率TopN(次/秒)",
        "dimension": "index",
        "label_key": "index",
        "filter_keys": ("index",),
        "promql": """sum by (index) (
            irate(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_indices_search_query_total{{
                    cluster_domain="{cluster_domain}",index!=""
                }}[5m]
            )
        )""",
    },
    # 节点维度：CPU/内存/磁盘/JVM 明细
    "hot_node_cpu_usage": {
        "desc": "热节点CPU使用率明细(%)",
        "dimension": "hot_node",
        "label_key": "instance",
        "filter_keys": ("instance",),
        "promql": """avg_over_time(
            bkmonitor:dbm_system:cpu_summary:usage{{
                cluster_domain="{cluster_domain}",instance_role="es_datanode_hot"
            }}[5m]
        )""",
    },
    "cold_node_cpu_usage": {
        "desc": "冷节点CPU使用率明细(%)",
        "dimension": "cold_node",
        "label_key": "instance",
        "filter_keys": ("instance",),
        "promql": """avg_over_time(
            bkmonitor:dbm_system:cpu_summary:usage{{
                cluster_domain="{cluster_domain}",instance_role="es_datanode_cold"
            }}[5m]
        )""",
    },
    "master_node_cpu_usage": {
        "desc": "Master节点CPU使用率明细(%)",
        "dimension": "master_node",
        "label_key": "instance",
        "filter_keys": ("instance",),
        "promql": """avg_over_time(
            bkmonitor:dbm_system:cpu_summary:usage{{
                cluster_domain="{cluster_domain}",instance_role="es_master"
            }}[5m]
        )""",
    },
    "client_node_cpu_usage": {
        "desc": "Client节点CPU使用率明细(%)",
        "dimension": "client_node",
        "label_key": "instance",
        "filter_keys": ("instance",),
        "promql": """avg_over_time(
            bkmonitor:dbm_system:cpu_summary:usage{{
                cluster_domain="{cluster_domain}",instance_role="es_client"
            }}[5m]
        )""",
    },
    "node_jvm_heap_usage": {
        "desc": "节点JVM堆内存使用率明细(%)",
        "dimension": "node",
        "label_key": "name",
        "filter_keys": ("name",),
        "promql": """(
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_used_bytes{{
                    cluster_domain="{cluster_domain}"
                }}
            )
            /
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_max_bytes{{
                    cluster_domain="{cluster_domain}"
                }}
            )
            * 100
        )""",
    },
    # 磁盘维度：保留 instance + mount_point 双维度，可同时识别"哪个节点的哪个挂载点"
    # hot/cold 数据节点：保留所有挂载点，仅过滤挂载点标签为空的脏数据
    # master/client 节点：只关注 /data 开头的数据盘，过滤掉根分区等系统盘噪声
    "hot_disk_usage_detail": {
        "desc": "热节点磁盘使用率明细(按实例+挂载点双维度)(%)",
        "dimension": "disk",
        "label_key": "mount_point",
        "filter_keys": ("instance", "mount_point"),
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_datanode_hot",mount_point!=""
                }}[5m]
            )
        )""",
    },
    "cold_disk_usage_detail": {
        "desc": "冷节点磁盘使用率明细(按实例+挂载点双维度)(%)",
        "dimension": "disk",
        "label_key": "mount_point",
        "filter_keys": ("instance", "mount_point"),
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_datanode_cold",mount_point!=""
                }}[5m]
            )
        )""",
    },
    "master_disk_usage_detail": {
        "desc": "Master节点磁盘使用率明细(按实例+挂载点双维度，仅 /data 开头数据盘)(%)",
        "dimension": "disk",
        "label_key": "mount_point",
        "filter_keys": ("instance", "mount_point"),
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_master",mount_point=~"/data.*"
                }}[5m]
            )
        )""",
    },
    "client_disk_usage_detail": {
        "desc": "Client节点磁盘使用率明细(按实例+挂载点双维度，仅 /data 开头数据盘)(%)",
        "dimension": "disk",
        "label_key": "mount_point",
        "filter_keys": ("instance", "mount_point"),
        "promql": """max by (cluster_domain, instance, mount_point) (
            max_over_time(
                bkmonitor:dbm_system:disk:in_use{{
                    cluster_domain="{cluster_domain}",instance_role="es_client",mount_point=~"/data.*"
                }}[5m]
            )
        )""",
    },
    # 线程池维度：区分 write/search/get 等 thread_pool
    "thread_pool_rejected_topn": {
        "desc": "线程池5分钟窗口拒绝增量TopN(按pool类型)",
        "dimension": "thread_pool",
        "label_key": "type",
        "filter_keys": ("type",),
        "promql": """sum by (type) (
            increase(
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_thread_pool_rejected_count{{
                    cluster_domain="{cluster_domain}"
                }}[5m]
            )
        )""",
    },
    "thread_pool_queue_topn": {
        "desc": "线程池队列长度TopN(按pool类型)",
        "dimension": "thread_pool",
        "label_key": "type",
        "filter_keys": ("type",),
        "promql": """max by (type) (
            bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_thread_pool_queue_count{{
                cluster_domain="{cluster_domain}"
            }}
        )""",
    },
}


# 用于模板自检：匹配单层 format 占位符，如 {cluster_domain}
_FORMAT_PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _strip_literal_brace_escapes(expr: str) -> str:
    """
    把模板中的字面花括号转义 {{ / }} 各替换为一个空格，只保留真正的 {...} 占位符。

    用 partition 逐段替换而不是 str.replace：替换成空格后不会与相邻字符重新拼出
    {{ / }}，因此两轮替换之间不存在顺序耦合。
    """
    for escaped in ("{{", "}}"):
        chunks = []
        rest = expr
        while True:
            head, sep, tail = rest.partition(escaped)
            chunks.append(head)
            if not sep:
                break

            chunks.append(" ")
            rest = tail

        expr = "".join(chunks)

    return expr


def _check_detail_promql_placeholders() -> None:
    """
    模块加载期自检：模板只允许 {cluster_domain}，禁止残留 {label_filters}/{top_n}。

    不用 string.Formatter().parse —— 它遇到 "{{" 会提前结束解析，导致模板后半部分的
    占位符被漏检。这里先剥掉字面花括号转义，再用正则找出所有单层 {...} 占位符。
    """
    allowed_placeholders = {"cluster_domain"}
    for metric_name, metric_config in ES_DETAIL_METRICS_PROMQL.items():
        # 去掉字面花括号转义 {{ / }}，剩下的 {...} 才是 format 占位符
        expr = _strip_literal_brace_escapes(metric_config["promql"])
        for placeholder in _FORMAT_PLACEHOLDER_PATTERN.findall(expr):
            if placeholder not in allowed_placeholders:
                raise ValueError(
                    f"ES 明细指标 {metric_name} 的 promql 模板含非法占位符: {{{placeholder}}}，"
                    f"仅允许使用 {sorted(allowed_placeholders)}，标签过滤请在查询层注入"
                )


_check_detail_promql_placeholders()


def _extract_health_status(dimensions: Dict) -> Optional[str]:
    for key in HEALTH_STATUS_DIMENSION_KEYS:
        raw_value = (dimensions or {}).get(key)
        if raw_value is None:
            continue

        status = str(raw_value).strip().lower()
        if status in HEALTH_STATUS_ORDER:
            return status

    return None


def _is_health_status_active(value) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _pick_worst_health_status(statuses: List[str]) -> Optional[str]:
    normalized_statuses = [status for status in statuses if status in HEALTH_STATUS_ORDER]
    if not normalized_statuses:
        return None

    return max(normalized_statuses, key=HEALTH_STATUS_ORDER.index)


def _build_cluster_health_summary(metric_data: Dict) -> Dict:
    latest_candidates: List[str] = []
    worst_candidates: List[str] = []

    for series in metric_data.get("series") or []:
        status = _extract_health_status(series.get("dimensions") or {})
        if not status:
            continue

        # query_es_metrics 对外输出统一使用 data_points（下划线命名）
        data_points = series.get("data_points") or []
        if not data_points:
            continue

        latest_value = data_points[-1][0]
        if _is_health_status_active(latest_value):
            latest_candidates.append(status)
        if any(point and _is_health_status_active(point[0]) for point in data_points):
            worst_candidates.append(status)

    latest_status = _pick_worst_health_status(latest_candidates)
    worst_status = _pick_worst_health_status(worst_candidates)

    return {
        "latest_status": latest_status or "unknown",
        "worst_status": worst_status or "unknown",
    }


def _build_series_statistics(datapoints: List[List]) -> Optional[Dict]:
    latest_value = datapoints[-1][0] if datapoints else None
    values = [point[0] for point in datapoints if point[0] is not None]
    if not values:
        return None

    return {
        "min": min(values),
        "max": max(values),
        "avg": sum(values) / len(values),
        "latest": latest_value,
        "count": len(values),
    }


def _build_aggregate_statistics(series_list: List[Dict]) -> Optional[Dict]:
    latest_value = None
    if len(series_list) == 1:
        datapoints = series_list[0].get("datapoints", [])
        latest_value = datapoints[-1][0] if datapoints else None

    all_values = []
    for series in series_list:
        datapoints = series.get("datapoints", [])
        all_values.extend([point[0] for point in datapoints if point[0] is not None])

    if not all_values:
        return None

    max_value = max(all_values)
    if len(series_list) > 1:
        return {
            "max": max_value,
            "series_count": len(series_list),
        }

    return {
        "min": min(all_values),
        "max": max_value,
        "avg": sum(all_values) / len(all_values),
        "latest": latest_value,
        "count": len(all_values),
        "series_count": 1,
    }


def _query_aggregate_statistics(
    promql: str,
    start_time: datetime,
    end_time: datetime,
    metric_desc: str,
) -> Optional[Dict]:
    query_params = copy.deepcopy(UNIFY_QUERY_PARAMS)
    query_params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
    query_params["start_time"] = int(timezone2timestamp(start_time))
    query_params["end_time"] = int(timezone2timestamp(end_time))
    query_params["query_configs"][0]["promql"] = promql

    try:
        response = BKMonitorV3Api.unify_query(query_params)
        if response and "series" in response and response["series"]:
            return _build_aggregate_statistics(response["series"])
    except Exception as e:
        logger.error("查询 ES 聚合指标 %s 失败: %s", metric_desc, e)

    return None


DETAIL_METRIC_INSTANT_LOOKBACK = timedelta(minutes=10)
# 与统一查询模板保持同一口径，避免两处魔法值各自漂移
DETAIL_METRIC_MIN_SLIMIT = UNIFY_QUERY_PARAMS["slimit"]
# 明细指标的时间范围上限：range 回查是逐 series 查询，范围过大既慢又容易把监控网关打超时。
DETAIL_METRIC_MAX_QUERY_RANGE = timedelta(days=7)
DETAIL_METRIC_DEFAULT_RANGE = timedelta(hours=1)

# 只匹配 metric selector 的花括号块：前面紧邻指标名（字母/数字/下划线/冒号），
# 避免误伤 `sum by (index)` 这类聚合分组括号和 `[5m]` 这类区间。
_METRIC_SELECTOR_PATTERN = re.compile(r"(?P<metric>[A-Za-z_:][A-Za-z0-9_:]*)(?P<brace>\{[^{}]*\})")
_SELECTOR_MATCHER_PATTERN = re.compile(
    r'^\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>=~|!~|!=|=)\s*"(?P<value>(?:[^"\\]|\\.)*)"\s*$'
)


def _format_detail_promql(metric_config: Dict, cluster_domain: str) -> str:
    return metric_config["promql"].format(cluster_domain=cluster_domain)


def _escape_promql_label_value(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")


def _inject_label_filters(promql: str, label_filters: Optional[Dict[str, str]]) -> str:
    """
    在已 format 完的 PromQL 中，把 label 过滤条件注入到每个 metric selector 的 {...} 内。

    label_filters 为 None/空 时原样返回。模板本身不感知过滤条件（只保留 {cluster_domain}
    占位符），过滤值统一在此处转义并注入，避免多处字符串拼接导致漏转义或注入。

    selector 中若已存在同名 label matcher（如模板预置的 mount_point!=""），用新条件替换它，
    避免生成 mount_point!="" 与 mount_point="/data1" 并存的冗余条件。
    """
    if not label_filters:
        return promql

    rendered_filters = {key: f'{key}="{_escape_promql_label_value(value)}"' for key, value in label_filters.items()}
    if not rendered_filters:
        return promql

    rendered_all = ",".join(rendered_filters.values())

    def _inject(match: "re.Match") -> str:
        metric = match.group("metric")
        selector_body = match.group("brace")[1:-1].strip()
        if not selector_body:
            return f"{metric}{{{rendered_all}}}"

        matchers = []
        for matcher in selector_body.split(","):
            parsed = _SELECTOR_MATCHER_PATTERN.match(matcher)
            if parsed and parsed.group("name") in rendered_filters:
                # 同名 matcher 交给注入值覆盖，模板里的占位条件直接丢弃
                continue
            matchers.append(matcher.strip())

        matchers.extend(rendered_filters.values())
        return f"{metric}{{{','.join(matchers)}}}"

    return _METRIC_SELECTOR_PATTERN.sub(_inject, promql)


def _build_detail_query_params(
    start_time: datetime,
    end_time: datetime,
    promql: str,
    query_type: str = "range",
    label_filters: Optional[Dict[str, str]] = None,
    slimit: Optional[int] = None,
) -> Dict:
    query_params = copy.deepcopy(UNIFY_QUERY_PARAMS)
    query_params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
    query_params["query_configs"][0]["promql"] = _inject_label_filters(promql, label_filters)

    if slimit is not None:
        # slimit 用于避免监控侧在聚合前截断 series：topk 取 TopN 后仍需留出余量，
        # 因此按 N*2 放大并兜底到 DETAIL_METRIC_MIN_SLIMIT，保证不会小于预期 TopN 数量。
        query_params["slimit"] = max(int(slimit) * 2, DETAIL_METRIC_MIN_SLIMIT)

    if query_type == "instant":
        instant_start_time = max(start_time, end_time - DETAIL_METRIC_INSTANT_LOOKBACK)
        query_params["start_time"] = int(timezone2timestamp(instant_start_time))
        query_params["end_time"] = int(timezone2timestamp(end_time))
        query_params["type"] = "instant"
        query_params["down_sample_range"] = "1s"
    else:
        query_params["start_time"] = int(timezone2timestamp(start_time))
        query_params["end_time"] = int(timezone2timestamp(end_time))
        query_params["type"] = "range"
        query_params["down_sample_range"] = UNIFY_QUERY_PARAMS["down_sample_range"]

    return query_params


def _query_detail_series(
    promql: str,
    start_time: datetime,
    end_time: datetime,
    query_type: str = "range",
    label_filters: Optional[Dict[str, str]] = None,
    slimit: Optional[int] = None,
) -> List[Dict]:
    response = BKMonitorV3Api.unify_query(
        _build_detail_query_params(start_time, end_time, promql, query_type, label_filters, slimit)
    )
    return (response or {}).get("series") or []


def _build_series_identity(
    metric_config: Dict,
    dimensions: Dict,
    require_complete: bool = False,
) -> Optional[tuple]:
    """
    从 series 的 dimensions 中提取 identity（由 filter_keys 组成）。

    require_complete=True 时，任意一个 filter_key 缺失即返回 None；
    回查 range 曲线必须用完整 identity，否则残缺条件会匹配到同集群下其他实例，
    导致多条 series 被混成一条（静默数据错误）。

    返回值是由 (label_name, label_value) 组成的 tuple，可直接作为 dict key 使用。
    """
    filter_keys = metric_config.get("filter_keys") or (metric_config["label_key"],)
    dimensions = dimensions or {}
    identity = []

    for key in filter_keys:
        value = dimensions.get(key)
        if value in (None, ""):
            if require_complete:
                return None
            continue

        identity.append((key, str(value)))

    return tuple(identity) if identity else None


def _build_detail_label_filters(metric_config: Dict, series_list: List[Dict]) -> List[Dict[str, str]]:
    """
    从 TopN series 中提取「完整」的过滤条件集合。

    任意一个 filter_key 缺失即整条丢弃：否则残缺条件会匹配到同集群下其他实例，
    导致 range 回查把多条 series 混成一条（静默数据错误）。
    """
    seen = set()
    label_filters = []

    for series in series_list:
        identity = _build_series_identity(metric_config, series.get("dimensions") or {}, require_complete=True)
        if identity is None or identity in seen:
            continue

        seen.add(identity)
        label_filters.append(dict(identity))

    return label_filters


def _extract_instant_scalar_value(series_list: List[Dict]) -> Optional[int]:
    """取 instant 查询的单值结果；无可用数据点时返回 None，避免与「真实为 0」混淆。"""
    for series in series_list:
        datapoints = series.get("datapoints") or []
        if datapoints and datapoints[-1][0] is not None:
            return int(datapoints[-1][0])

    return None


def _extract_latest_non_null_value(datapoints: List[List]):
    for point in reversed(datapoints or []):
        if point and point[0] is not None:
            return point[0]

    return None


def _build_detail_item_statistics(datapoints: List[List], latest_value) -> Optional[Dict]:
    """
    用 instant 最新值 + range 曲线生成条目统计。

    latest_value 为 None 时返回 None（调用方据此跳过该条目）；latest_value 有值、但 range
    曲线在时间范围内没有非空点时，返回 min/max/avg 为 None、仅含 latest 的统计，
    避免伪造「单点统计」误导消费方。
    """
    if latest_value is None:
        return None

    values = [point[0] for point in datapoints if point and point[0] is not None]
    if not values:
        return {
            "min": None,
            "max": None,
            "avg": None,
            "latest": latest_value,
        }

    return {
        "min": min(values),
        "max": max(values),
        "avg": sum(values) / len(values),
        "latest": latest_value,
    }


def _resolve_detail_time_range(
    start_time: Optional[datetime],
    end_time: Optional[datetime],
) -> Tuple[Optional[datetime], Optional[datetime], Optional[Dict]]:
    """补齐默认时间范围并统一成 aware datetime。

    Returns:
        (start_time, end_time, error)。error 非空时调用方应直接返回该 error。
    """
    # 设置默认时间范围（最近1小时）
    if not end_time:
        end_time = timezone.now()
    if not start_time:
        start_time = end_time - DETAIL_METRIC_DEFAULT_RANGE

    # 序列化层传入的时间可能是 naive datetime，统一成 aware 后再比较，避免 TypeError
    if timezone.is_naive(start_time):
        start_time = timezone.make_aware(start_time)
    if timezone.is_naive(end_time):
        end_time = timezone.make_aware(end_time)

    if start_time >= end_time:
        return (
            start_time,
            end_time,
            {"error": f"时间范围非法：start_time({start_time.isoformat()}) 必须早于 end_time({end_time.isoformat()})"},
        )

    if end_time - start_time > DETAIL_METRIC_MAX_QUERY_RANGE:
        # 用小时表述，避免 .days 截断导致的「当前为 7 天」与实际近 8 天不符的误导
        current_hours = (end_time - start_time).total_seconds() / 3600
        return (
            start_time,
            end_time,
            {
                "error": (
                    f"时间范围过大：明细指标最长支持 {DETAIL_METRIC_MAX_QUERY_RANGE.days} 天，"
                    f"当前为 {current_hours:.1f} 小时。TopN 明细需逐 series 回查曲线，范围过大会显著拖慢查询"
                )
            },
        )

    return start_time, end_time, None


def _fill_detail_series_total_count(
    result: Dict,
    metric_name: str,
    count_promql: str,
    start_time: datetime,
    end_time: datetime,
) -> None:
    """查询并回填 total_series_count；失败只记原因，不影响主流程。"""
    try:
        # count 只返回 1 条 series，slimit 对结果没有意义，交给模板默认值即可。
        # 该表达式带集群探针兜底：集群有采集但指标无数据时显式得到 0，
        # 只有集群整体无采集或查询异常时才是空向量，由 None 落到 total_series_count_error 分支。
        count_series = _query_detail_series(
            count_promql,
            start_time,
            end_time,
            query_type="instant",
        )
        result["total_series_count"] = _extract_instant_scalar_value(count_series)
        if result["total_series_count"] is None:
            result["total_series_count_error"] = "监控侧未返回有效的 series 计数，且集群探针无数据：可能是集群未被监控采集，或查询异常"
    except Exception as e:
        logger.warning("查询 ES 维度明细指标 %s 的总 series 数失败: %s", metric_name, e)
        result["total_series_count_error"] = f"查询 total_series_count 失败: {e}" if str(e) else "查询 total_series_count 失败"


def _query_detail_range_series_map(
    metric_config: Dict,
    base_promql: str,
    selected_label_filters: List[Dict[str, str]],
    start_time: datetime,
    end_time: datetime,
) -> Dict[tuple, Dict]:
    """逐 series 回查 range 曲线，返回 identity -> series。"""
    range_series_map = {}
    for label_filters in selected_label_filters:
        # range 回查只命中一条 series，slimit 无意义，统一走模板默认值。
        series_list = _query_detail_series(
            base_promql,
            start_time,
            end_time,
            query_type="range",
            label_filters=label_filters,
        )
        for series in series_list:
            # 与 _build_detail_label_filters / 取值侧保持同一口径：identity 必须完整，
            # 否则残缺 key 永远命不中完整 identity，历史统计会静默退化。
            identity = _build_series_identity(metric_config, series.get("dimensions") or {}, require_complete=True)
            if identity is None:
                continue

            range_series_map[identity] = series

    return range_series_map


def _build_detail_items(
    metric_name: str,
    metric_config: Dict,
    selected_series: List[Dict],
    range_series_map: Dict[tuple, Dict],
) -> List[Dict]:
    """用 instant 选中的 TopN 与 range 回查结果拼装最终 items。"""
    items = []
    label_key = metric_config["label_key"]
    is_disk_dimension = metric_config["dimension"] == "disk"

    # range 查询只补历史统计，不再用 range 尾点重算 latest_value，避免与 instant 选中的 TopN 口径漂移。
    for selected_series_item in selected_series:
        selected_dimensions = selected_series_item.get("dimensions") or {}
        latest_value = _extract_latest_non_null_value(selected_series_item.get("datapoints") or [])
        if latest_value is None:
            continue

        # 与 _build_detail_label_filters 保持同一口径：identity 必须完整，
        # 否则磁盘维度缺少 instance 时 label 会退化成裸挂载点、跨实例重名。
        identity = _build_series_identity(metric_config, selected_dimensions, require_complete=True)
        if identity is None:
            logger.warning("ES 维度明细指标 %s 的 series 缺少唯一标识标签，已跳过: %s", metric_name, selected_dimensions)
            continue

        datapoints = (range_series_map.get(identity) or {}).get("datapoints", [])

        statistics = _build_detail_item_statistics(datapoints, latest_value)
        if statistics is None:
            continue

        label = selected_dimensions.get(label_key, "unknown")
        instance = selected_dimensions.get("instance")
        if is_disk_dimension:
            # 磁盘维度按 instance+mount_point 展开，identity 已保证 instance 非空。
            label = f"{instance}:{label}"

        items.append(
            {
                "label": label,
                "instance": instance,
                "latest_value": latest_value,
                "statistics": statistics,
            }
        )

    items.sort(key=lambda x: x["latest_value"], reverse=True)
    return items


def query_es_detail_metrics(
    bk_biz_id: int,
    cluster_domain: str,
    metric_name: str,
    top_n: int = 10,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
) -> Dict:
    """
    查询 ES 维度明细指标（TopN）

    Args:
        bk_biz_id: 业务ID
        cluster_domain: 集群域名
        metric_name: 指标名称，参见 ES_DETAIL_METRICS_PROMQL
        top_n: 返回 TopN 条目，默认10
        start_time: 开始时间，默认1小时前
        end_time: 结束时间，默认当前时间

    Returns:
        包含维度明细数据的字典
    """
    try:
        Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    except Cluster.DoesNotExist:
        return {"error": f"集群不存在: {cluster_domain}"}

    if metric_name not in ES_DETAIL_METRICS_PROMQL:
        valid_names = ", ".join(ES_DETAIL_METRICS_PROMQL.keys())
        return {"error": f"无效的指标名称: {metric_name}，可选值: {valid_names}"}

    metric_config = ES_DETAIL_METRICS_PROMQL[metric_name]

    start_time, end_time, time_range_error = _resolve_detail_time_range(start_time, end_time)
    if time_range_error:
        return time_range_error

    base_promql = _format_detail_promql(metric_config, cluster_domain)
    topk_promql = f"topk({top_n}, ({base_promql}))"
    # 集群存活探针：与当前指标维度无关，只要集群有采集就一定返回 1 条 series。
    # 用于区分「指标本身无数据」和「集群整体无采集」，查询失败时仍为空向量，走 error 分支。
    cluster_probe_promql = _format_detail_promql(ES_METRICS_PROMQL["cluster_health_status"], cluster_domain)
    # count 无数据时监控侧返回空向量；用探针兜底成 0，避免把「无匹配 series」误报成取数失败。
    count_promql = f"(count(({base_promql}))) or (0 * count(({cluster_probe_promql})))"

    result = {
        "cluster_domain": cluster_domain,
        "dimension": metric_config["dimension"],
        "metric_name": metric_name,
        "metric_desc": metric_config["desc"],
        "start_time": start_time.isoformat(),
        "end_time": end_time.isoformat(),
        # .days 会把不足 1 天截断为 0，此处保留 2 位小数，短区间（如 1 小时）也能正确表达
        "time_range_days": round((end_time - start_time).total_seconds() / 86400, 2),
        "items": [],
        # 集群有采集时为具体条数（无匹配 series 则为 0）；集群整体无采集或查询失败时为 None，
        # 具体原因见 total_series_count_error。
        "total_series_count": None,
        "total_series_count_error": None,
    }

    try:
        _fill_detail_series_total_count(result, metric_name, count_promql, start_time, end_time)

        # 用 instant 查询锁定查询结束时刻的 TopN 与最新值，再回查这些 series 的 range 曲线补充历史统计。
        selected_series = _query_detail_series(topk_promql, start_time, end_time, query_type="instant", slimit=top_n)
        if not selected_series:
            return result

        selected_label_filters = _build_detail_label_filters(metric_config, selected_series)
        if not selected_label_filters:
            logger.warning("ES 维度明细指标 %s 缺少唯一过滤标签", metric_name)
            return result

        range_series_map = _query_detail_range_series_map(
            metric_config, base_promql, selected_label_filters, start_time, end_time
        )
        result["items"] = _build_detail_items(metric_name, metric_config, selected_series, range_series_map)

    except Exception as e:
        logger.error("查询 ES 维度明细指标 %s 失败: %s", metric_name, e)
        result["error"] = str(e)

    return result


def query_es_metrics(
    bk_biz_id: int,
    cluster_domain: str,
    metric_types: Optional[List[str]] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
) -> Dict:
    """
    查询 ES 集群监控指标

    Args:
        bk_biz_id: 业务ID
        cluster_domain: 集群域名
        metric_types: 指标类型列表，不传则查询所有指标
        start_time: 开始时间，默认7天前
        end_time: 结束时间，默认当前时间

    Returns:
        包含监控指标数据的字典
    """
    try:
        cluster = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    except Cluster.DoesNotExist:
        return {"error": f"集群不存在: {cluster_domain}"}

    # 设置默认时间范围（最近7天）
    if not end_time:
        end_time = timezone.now()
    if not start_time:
        start_time = end_time - timedelta(days=7)

    if not metric_types:
        metric_types = list(ES_METRICS_PROMQL.keys())

    invalid_metrics = [m for m in metric_types if m not in ES_METRICS_PROMQL]
    if invalid_metrics:
        return {"error": f"无效的指标类型: {', '.join(invalid_metrics)}"}

    result = {
        "cluster_domain": cluster_domain,
        "bk_biz_id": bk_biz_id,
        "cluster_id": cluster.id,
        "start_time": start_time.isoformat(),
        "end_time": end_time.isoformat(),
        # .days 会把不足 1 天截断为 0，此处保留 2 位小数，短区间（如 1 小时）也能正确表达
        "time_range_days": round((end_time - start_time).total_seconds() / 86400, 2),
        "metrics": {},
    }

    start_timestamp = int(timezone2timestamp(start_time))
    end_timestamp = int(timezone2timestamp(end_time))

    for metric_type in metric_types:
        metric_config = ES_METRICS_PROMQL[metric_type]
        promql = metric_config["promql"].format(cluster_domain=cluster_domain)

        query_params = copy.deepcopy(UNIFY_QUERY_PARAMS)
        # 集群校验使用调用方业务，监控查询使用统一的 DBA 数据空间。
        query_params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
        query_params["start_time"] = start_timestamp
        query_params["end_time"] = end_timestamp
        query_params["query_configs"][0]["promql"] = promql

        try:
            response = BKMonitorV3Api.unify_query(query_params)

            metric_data = {
                "description": metric_config["desc"],
                "series": [],
                "aggregate_statistics": None,
            }

            if response and "series" in response:
                series_list = response["series"]
                if series_list:
                    for series in series_list:
                        datapoints = series.get("datapoints", [])
                        metric_data["series"].append(
                            {
                                "dimensions": series.get("dimensions", {}),
                                "data_points": datapoints,
                                "statistics": _build_series_statistics(datapoints),
                            }
                        )

                    metric_data["aggregate_statistics"] = _build_aggregate_statistics(series_list)

            result["metrics"][metric_type] = metric_data

        except Exception as e:
            logger.error("查询 ES 指标 %s 失败: %s", metric_type, e)
            result["metrics"][metric_type] = {
                "description": metric_config["desc"],
                "series": [],
                "aggregate_statistics": None,
                "error": str(e),
            }

    return result


def get_es_performance_summary(
    bk_biz_id: int,
    cluster_domain: str,
    days: int = 7,
) -> Dict:
    """
    获取 ES 集群性能摘要（最近N天）

    Args:
        bk_biz_id: 业务ID
        cluster_domain: 集群域名
        days: 查询天数，默认7天

    Returns:
        包含性能摘要的字典
    """
    end_time = timezone.now()
    start_time = end_time - timedelta(days=days)

    key_metrics = [
        "cluster_health_status",
        "indices_docs_primary",
        "indices_store_size",
        "indexing_rate",
        "search_rate",
        "indexing_latency",
        "search_latency",
        "thread_pool_queue_max",
        "thread_pool_rejected_max",
        "hot_cpu_usage_avg",
        "hot_cpu_usage_max",
        "cold_cpu_usage_avg",
        "cold_cpu_usage_max",
        "master_cpu_usage_max",
        "hot_memory_usage_max",
        "cold_memory_usage_max",
        "hot_disk_usage_max",
        "cold_disk_usage_max",
        "hot_disk_io_util_max",
    ]

    metrics_data = query_es_metrics(
        bk_biz_id=bk_biz_id,
        cluster_domain=cluster_domain,
        metric_types=key_metrics,
        start_time=start_time,
        end_time=end_time,
    )

    if "error" in metrics_data:
        return metrics_data

    metrics = metrics_data.get("metrics", {})
    datanode_jvm_stats = _query_aggregate_statistics(
        promql="""(
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_used_bytes{{
                    cluster_domain="{cluster_domain}",name=~"(dn|hot|cold)-.*"
                }}
            )
            /
            max by (cluster_domain, name) (
                bkmonitor:exporter_dbm_elasticsearch_exporter:elasticsearch_jvm_memory_max_bytes{{
                    cluster_domain="{cluster_domain}",name=~"(dn|hot|cold)-.*"
                }}
            )
            * 100
        )""".format(
            cluster_domain=cluster_domain
        ),
        start_time=start_time,
        end_time=end_time,
        metric_desc="datanode_jvm_heap_peak_percent",
    )

    def stat_of(metric_type: str, key: str, default=None):
        """从指标结果里取某个统计值，指标缺失或无聚合值时返回默认值"""
        stats = metrics.get(metric_type, {}).get("aggregate_statistics") or {}
        return stats.get(key, default)

    health_summary = _build_cluster_health_summary(metrics.get("cluster_health_status", {}))

    return {
        "cluster_domain": cluster_domain,
        "time_range": f"最近{days}天",
        # 健康摘要：状态来自 color 标签，value=1 表示命中对应颜色。
        "health_summary": health_summary,
        # 数据规模摘要
        "data_summary": {
            "docs_primary_latest": stat_of("indices_docs_primary", "latest"),
            "store_size_bytes_latest": stat_of("indices_store_size", "latest"),
        },
        # 请求速率与延迟摘要
        "request_summary": {
            "indexing_rate_avg": stat_of("indexing_rate", "avg"),
            "indexing_rate_peak": stat_of("indexing_rate", "max"),
            "search_rate_avg": stat_of("search_rate", "avg"),
            "search_rate_peak": stat_of("search_rate", "max"),
            "indexing_latency_avg_seconds": stat_of("indexing_latency", "avg"),
            "search_latency_avg_seconds": stat_of("search_latency", "avg"),
        },
        # 线程池摘要（rejected_peak 表示 5 分钟窗口拒绝增量峰值）
        "thread_pool_summary": {
            "queue_peak": stat_of("thread_pool_queue_max", "max"),
            "rejected_peak": stat_of("thread_pool_rejected_max", "max"),
        },
        # 数据节点资源摘要（JVM 仅统计 data node，不包含 master/client）
        "datanode_resource_summary": {
            "jvm_heap_peak_percent": (datanode_jvm_stats or {}).get("max"),
            "hot_cpu_avg_percent": stat_of("hot_cpu_usage_avg", "avg"),
            "hot_cpu_peak_percent": stat_of("hot_cpu_usage_max", "max"),
            "cold_cpu_avg_percent": stat_of("cold_cpu_usage_avg", "avg"),
            "cold_cpu_peak_percent": stat_of("cold_cpu_usage_max", "max"),
            "hot_memory_peak_percent": stat_of("hot_memory_usage_max", "max"),
            "cold_memory_peak_percent": stat_of("cold_memory_usage_max", "max"),
            "hot_disk_peak_percent": stat_of("hot_disk_usage_max", "max"),
            "cold_disk_peak_percent": stat_of("cold_disk_usage_max", "max"),
            "hot_disk_io_util_peak_percent": stat_of("hot_disk_io_util_max", "max"),
        },
        # Master 资源摘要
        "master_resource_summary": {
            "master_cpu_peak_percent": stat_of("master_cpu_usage_max", "max"),
        },
    }
