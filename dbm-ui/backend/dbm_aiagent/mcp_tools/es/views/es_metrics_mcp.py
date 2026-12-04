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
import logging

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_parse_clusters
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.es.impl.es_metrics import (
    get_es_performance_summary,
    query_es_detail_metrics,
    query_es_metrics,
)
from backend.dbm_aiagent.mcp_tools.es.serializers.es_metrics import (
    EsDetailMetricsInputSerializer,
    EsDetailMetricsOutputSerializer,
    EsMetricsInputSerializer,
    EsMetricsOutputSerializer,
    EsPerformanceSummaryInputSerializer,
    EsPerformanceSummaryOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import RejectPermission
from backend.iam_app.handlers.drf_perm.mcp import McpClusterDetailPermission

logger = logging.getLogger("flow")

"""
ES 监控指标查询相关的 MCP
- 查询集群监控指标
- 获取集群性能摘要
- 查询维度明细指标（索引/节点/磁盘/线程池 TopN）
"""


class EsMetricsMcpToolsViewSet(McpToolsViewSet):
    default_permission_class = [RejectPermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询ES集群监控指标，获取指定时间范围内的指标数据。"
                "支持集群健康/索引规模/写入检索速率与延迟/线程池/JVM堆内存/"
                "热冷节点CPU与内存/磁盘水位与IO/网络流量等指标，不传metric_types则查询所有。"
                "返回每个指标按维度标签区分的多条series、每条series的时间序列数据点与统计信息，以及聚合统计信息。"
                "若单条series无非空点，则该series的 statistics 为空；当同一指标返回多条series时，聚合统计仅保留 series_count 和 max。"
                "若所有series均无非空点，则 aggregate_statistics 为空。"
                "前置校验失败时返回顶层 error 字段；单个指标查询失败时，在对应 metric 对象内返回 error 字段，HTTP 状态仍为 200。"
            )
        ),
        request_slz=EsMetricsInputSerializer,
        response_slz=EsMetricsOutputSerializer,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_METRICS, DBMMcpTools.DBM_PUBLIC_MARKET],
        permission_classes=[McpClusterDetailPermission],
        mcp_auth_parser=auth_parse_clusters,
        name_prefix="es_metrics",
    )
    def query_metrics(self, request, *args, **kwargs):
        validated_params = self.params_validate(self.get_serializer_class())
        bk_biz_id = validated_params["bk_biz_id"]
        cluster_domain = validated_params["cluster_domain"]
        metric_types = validated_params.get("metric_types")
        start_time = validated_params.get("start_time")
        end_time = validated_params.get("end_time")

        result = query_es_metrics(
            bk_biz_id=bk_biz_id,
            cluster_domain=cluster_domain,
            metric_types=metric_types,
            start_time=start_time,
            end_time=end_time,
        )
        return Response(result)

    @mcp_tools_api_decorator(
        description=str(
            _(
                "获取ES集群性能摘要。"
                "用途：快速获取集群最近N天的关键性能指标摘要，包括集群健康、数据规模、"
                "读写请求速率与延迟、线程池排队与拒绝、JVM堆、节点资源等。"
                "参数说明："
                "1. bk_biz_id：必填，业务ID"
                "2. cluster_domain：必填，集群域名"
                "3. days：可选，查询最近N天的数据，默认7天，范围1-30天"
                ""
                "返回数据："
                "- health_summary: 集群健康摘要(latest_status/worst_status；状态来自 "
                "cluster_health_status 的 color 标签，value=1 表示命中该颜色；"
                "latest_status 基于真实尾点，尾点为空时为 unknown)"
                "- data_summary: 数据规模摘要(主分片文档数、存储大小；latest 字段基于真实尾点，尾点为空时返回空值)"
                "- request_summary: 请求速率与延迟摘要(indexing/search)"
                "- thread_pool_summary: 线程池摘要(queue_peak，以及5分钟窗口拒绝增量峰值字段rejected_peak)"
                "- datanode_resource_summary: 数据节点资源摘要(热/冷节点CPU、内存、磁盘、磁盘IO，以及仅统计data node的JVM)"
                "- master_resource_summary: Master资源摘要(CPU)"
                "前置校验失败时返回顶层 error 字段；部分关键指标查询失败、无数据或尾点为空时，对应摘要字段返回空值或 unknown，HTTP 状态仍为 200。"
                ""
                "典型使用场景："
                "- 用户询问'这个ES集群最近表现怎么样'时，调用此接口获取摘要"
                "- 用户询问'集群健康吗'、'有没有写拒绝'、'磁盘/JVM怎么样'等问题时，先调用此接口获取概览"
            )
        ),
        request_slz=EsPerformanceSummaryInputSerializer,
        response_slz=EsPerformanceSummaryOutputSerializer,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_METRICS],
        permission_classes=[McpClusterDetailPermission],
        mcp_auth_parser=auth_parse_clusters,
        name_prefix="es_metrics",
    )
    def performance_summary(self, request, *args, **kwargs):
        validated_params = self.params_validate(self.get_serializer_class())
        bk_biz_id = validated_params["bk_biz_id"]
        cluster_domain = validated_params["cluster_domain"]
        days = validated_params.get("days", 7)

        result = get_es_performance_summary(
            bk_biz_id=bk_biz_id,
            cluster_domain=cluster_domain,
            days=days,
        )
        return Response(result)

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询ES维度明细指标TopN排行，按 index/node/disk/thread_pool 四个维度分组。"
                "磁盘维度按 instance + mount_point 双维度返回，label 为 instance:mount_point；"
                "master/client 仅统计 /data 开头挂载点。"
                "TopN 以 series 为单位、按查询结束时刻的最新值排序，不按实例聚合："
                "同一实例有多个挂载点时会各占一条名额；随后回查这些 series 在时间范围内的完整曲线生成统计信息。"
                "range 无数据时 min/max/avg 为 null。"
                "total_series_count 表示查询结束时刻参与同口径排行的原始series总数，由监控侧 count 即时计算；"
                "无匹配series时该字段为 0；集群整体无采集或取数失败时为 null，并附 total_series_count_error 说明原因。"
                "返回中会回显实际生效的 start_time/end_time，TopN 的排序时刻即 end_time。"
                "时间范围最长支持 7 天，且 start_time 必须早于 end_time。"
                "前置校验失败或查询异常时通过 error 字段返回，HTTP 状态仍为 200。"
            )
        ),
        request_slz=EsDetailMetricsInputSerializer,
        response_slz=EsDetailMetricsOutputSerializer,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.ES_METRICS],
        permission_classes=[McpClusterDetailPermission],
        mcp_auth_parser=auth_parse_clusters,
        name_prefix="es_metrics",
    )
    def query_detail_metrics(self, request, *args, **kwargs):
        validated_params = self.params_validate(self.get_serializer_class())
        bk_biz_id = validated_params["bk_biz_id"]
        cluster_domain = validated_params["cluster_domain"]
        metric_name = validated_params["metric_name"]
        top_n = validated_params.get("top_n", 10)
        start_time = validated_params.get("start_time")
        end_time = validated_params.get("end_time")

        result = query_es_detail_metrics(
            bk_biz_id=bk_biz_id,
            cluster_domain=cluster_domain,
            metric_name=metric_name,
            top_n=top_n,
            start_time=start_time,
            end_time=end_time,
        )
        return Response(result)
