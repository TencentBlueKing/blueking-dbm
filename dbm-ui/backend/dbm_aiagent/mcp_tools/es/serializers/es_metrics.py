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
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

# 维度明细指标选项：按维度分组，同一份枚举同时供 choices 与视图说明使用，避免两处重复维护。
ES_DETAIL_METRIC_CHOICES = [
    # 索引维度
    ("index_docs_topn", _("索引文档数TopN")),
    ("index_store_size_topn", _("索引存储大小TopN")),
    ("index_indexing_rate_topn", _("索引写入速率TopN")),
    ("index_search_rate_topn", _("索引检索速率TopN")),
    # 节点维度
    ("hot_node_cpu_usage", _("热节点CPU使用率明细")),
    ("cold_node_cpu_usage", _("冷节点CPU使用率明细")),
    ("master_node_cpu_usage", _("Master节点CPU使用率明细")),
    ("client_node_cpu_usage", _("Client节点CPU使用率明细")),
    ("node_jvm_heap_usage", _("节点JVM堆内存使用率明细(按节点名聚合，instance 可能为空)")),
    # 磁盘维度
    ("hot_disk_usage_detail", _("热节点磁盘使用率(instance:mount_point)")),
    ("cold_disk_usage_detail", _("冷节点磁盘使用率(instance:mount_point)")),
    ("master_disk_usage_detail", _("Master节点磁盘使用率(instance:mount_point，仅/data开头)")),
    ("client_disk_usage_detail", _("Client节点磁盘使用率(instance:mount_point，仅/data开头)")),
    # 线程池维度
    ("thread_pool_rejected_topn", _("线程池5分钟窗口拒绝增量TopN(按pool类型)")),
    ("thread_pool_queue_topn", _("线程池队列长度TopN(按pool类型)")),
]


class EsMetricsInputSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    metric_types = serializers.ListField(
        child=serializers.CharField(),
        help_text=_(
            "指标类型列表，可选值：\n"
            "健康状态: cluster_health_status(按 color 标签区分 green/yellow/red，value 为 0/1；value=1 表示当前命中该颜色)\n"
            "数据规模: indices_docs_primary, indices_store_size\n"
            "写入检索: indexing_rate, search_rate, indexing_latency, search_latency\n"
            "线程池: thread_pool_queue_max, thread_pool_rejected_max(5分钟窗口拒绝增量峰值)\n"
            "JVM: jvm_heap_usage_max\n"
            "热节点CPU: hot_cpu_usage_avg, hot_cpu_usage_max\n"
            "冷节点CPU: cold_cpu_usage_avg, cold_cpu_usage_max\n"
            "Master/Client CPU: master_cpu_usage_max, client_cpu_usage_max\n"
            "内存: hot_memory_usage_max, cold_memory_usage_max\n"
            "磁盘(按 instance+mount_point 展开多 series，aggregate_statistics 仅给 series_count 和 max): "
            "hot_disk_usage_max, cold_disk_usage_max\n"
            "磁盘IO: hot_disk_io_util_max\n"
            "网络: client_net_recv, client_net_sent\n"
            "不传则查询所有指标"
        ),
        required=False,
    )
    start_time = serializers.DateTimeField(
        help_text=_("开始时间，格式: YYYY-MM-DD HH:MM:SS，默认7天前"),
        required=False,
        allow_null=True,
    )
    end_time = serializers.DateTimeField(
        help_text=_("结束时间，格式: YYYY-MM-DD HH:MM:SS，默认当前时间"),
        required=False,
        allow_null=True,
    )


class EsDetailMetricsInputSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    metric_name = serializers.ChoiceField(
        choices=ES_DETAIL_METRIC_CHOICES,
        help_text=_(
            "维度明细指标名称，可选值见本字段 choices 枚举（按 index/node/disk/thread_pool 分组）。"
            "disk 维度按 instance + mount_point 双维度返回，label 为 instance:mount_point；"
            "master/client 仅统计 /data 开头挂载点。"
        ),
    )
    top_n = serializers.IntegerField(
        help_text=_(
            "返回TopN条目数，默认10，范围1-100。TopN 以 series 为单位、按查询结束时刻的最新值排序，" "同一实例有多个挂载点时会各占一条名额；选定后再回查这些 series 在时间范围内的完整曲线"
        ),
        required=False,
        default=10,
        min_value=1,
        max_value=100,
    )
    start_time = serializers.DateTimeField(
        help_text=_("开始时间，格式: YYYY-MM-DD HH:MM:SS，默认1小时前"),
        required=False,
        allow_null=True,
    )
    end_time = serializers.DateTimeField(
        help_text=_("结束时间，格式: YYYY-MM-DD HH:MM:SS，默认当前时间"),
        required=False,
        allow_null=True,
    )


class EsPerformanceSummaryInputSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    days = serializers.IntegerField(
        help_text=_("查询最近N天的数据，默认7天"),
        required=False,
        default=7,
        min_value=1,
        max_value=30,
    )


class EsMetricStatisticsSerializer(serializers.Serializer):
    min = serializers.FloatField(help_text=_("最小值"))
    max = serializers.FloatField(help_text=_("最大值"))
    avg = serializers.FloatField(help_text=_("平均值"))
    latest = serializers.FloatField(help_text=_("尾点最新值；若尾点为空则返回空"), allow_null=True)
    count = serializers.IntegerField(help_text=_("数据点数量"))


class EsMetricAggregateStatisticsSerializer(serializers.Serializer):
    max = serializers.FloatField(help_text=_("聚合后的最大值"))
    series_count = serializers.IntegerField(help_text=_("时间序列数量"))
    min = serializers.FloatField(help_text=_("聚合后的最小值，仅单条series时返回"), required=False)
    avg = serializers.FloatField(help_text=_("聚合后的平均值，仅单条series时返回"), required=False)
    latest = serializers.FloatField(
        help_text=_("聚合后的尾点最新值，仅单条series时返回；若尾点为空则返回空"),
        allow_null=True,
        required=False,
    )
    count = serializers.IntegerField(help_text=_("聚合后的数据点数量，仅单条series时返回"), required=False)


class EsMetricSeriesSerializer(serializers.Serializer):
    dimensions = serializers.DictField(help_text=_("时间序列维度标签"))
    data_points = serializers.ListField(
        child=serializers.ListField(),
        help_text=_("单条时间序列数据点 [[value, timestamp], ...]"),
    )
    statistics = EsMetricStatisticsSerializer(
        help_text=_("单条时间序列统计信息；若整条series无非空点则为空"),
        required=False,
        allow_null=True,
    )


class EsMetricDataSerializer(serializers.Serializer):
    description = serializers.CharField(help_text=_("指标描述"))
    series = serializers.ListSerializer(
        child=EsMetricSeriesSerializer(),
        help_text=_("按维度标签区分的多条时间序列；查询失败时为空列表"),
        required=False,
    )
    aggregate_statistics = EsMetricAggregateStatisticsSerializer(
        help_text=_("聚合统计信息；多条series时仅返回 series_count 和 max；若所有series均无非空点或查询失败则为空"),
        required=False,
        allow_null=True,
    )
    error = serializers.CharField(help_text=_("查询错误信息"), required=False)


class EsMetricsOutputSerializer(serializers.Serializer):
    error = serializers.CharField(help_text=_("错误信息；前置校验失败时返回"), required=False)
    cluster_domain = serializers.CharField(help_text=_("集群域名"), required=False)
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), required=False)
    cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=False)
    start_time = serializers.CharField(help_text=_("查询开始时间"), required=False)
    end_time = serializers.CharField(help_text=_("查询结束时间"), required=False)
    time_range_days = serializers.FloatField(help_text=_("时间范围(天)，保留 2 位小数，不足 1 天时不再是 0"), required=False)
    metrics = serializers.DictField(
        child=EsMetricDataSerializer(),
        help_text=_("监控指标数据，key为指标类型，value为带维度标签的时间序列数据"),
        required=False,
    )


class EsDetailMetricItemSerializer(serializers.Serializer):
    label = serializers.CharField(
        help_text=_("维度标签值，如索引名/节点名/挂载点/线程池类型。" "磁盘维度下 label 为 instance:mount_point，已按实例+挂载点拼接成唯一值。")
    )
    instance = serializers.CharField(
        help_text=_("实例地址，非实例维度或未返回实例标签时为空，例如 node_jvm_heap_usage 按节点名聚合时可能为空"),
        allow_null=True,
        required=False,
    )
    latest_value = serializers.FloatField(help_text=_("最新值"))
    statistics = serializers.DictField(
        help_text=_("统计信息(min/max/avg/latest)；latest 为查询结束时刻的值，" "min/max/avg 由时间范围内的 range 曲线计算，range 无非空点时三者均为 null")
    )


class EsDetailMetricsOutputSerializer(serializers.Serializer):
    error = serializers.CharField(help_text=_("错误信息；前置校验失败或查询异常时返回"), required=False)
    cluster_domain = serializers.CharField(help_text=_("集群域名"), required=False)
    dimension = serializers.CharField(help_text=_("维度类型"), required=False)
    metric_name = serializers.CharField(help_text=_("指标名称"), required=False)
    metric_desc = serializers.CharField(help_text=_("指标描述"), required=False)
    start_time = serializers.CharField(help_text=_("查询开始时间，回显实际生效的时间范围"), required=False)
    end_time = serializers.CharField(help_text=_("查询结束时间，TopN 按该时刻的最新值排序"), required=False)
    time_range_days = serializers.FloatField(help_text=_("时间范围(天)，保留 2 位小数，不足 1 天时不再是 0"), required=False)
    items = serializers.ListSerializer(
        child=EsDetailMetricItemSerializer(),
        help_text=_(
            "各维度条目，仅包含监控侧按查询结束时刻最新值选出的 TopN series，并附带其在时间范围内的统计信息。" "TopN 以 series 为单位，不按实例聚合：同一实例的多个挂载点会各占一条名额"
        ),
        required=False,
    )
    total_series_count = serializers.IntegerField(
        help_text=(
            "查询结束时刻参与同口径排行的时间序列总数，由监控侧 count 即时计算；"
            "磁盘维度为按 instance + mount_point 展开的原始series数量。"
            "无匹配series时返回 0；集群整体无采集或取值失败时为 null，并在 total_series_count_error 说明原因"
        ),
        required=False,
        allow_null=True,
    )
    total_series_count_error = serializers.CharField(
        help_text=_("total_series_count 为 null 时的原因说明（集群整体无采集或查询失败）；集群有采集时为空"),
        required=False,
        allow_null=True,
    )


class EsPerformanceSummaryOutputSerializer(serializers.Serializer):
    error = serializers.CharField(help_text=_("错误信息；前置校验失败时返回"), required=False)
    cluster_domain = serializers.CharField(help_text=_("集群域名"), required=False)
    time_range = serializers.CharField(help_text=_("查询时间范围描述"), required=False)
    health_summary = serializers.DictField(
        help_text=_("集群健康摘要(latest_status/worst_status，状态来自 color 标签，value=1 表示命中该颜色)"),
        required=False,
    )
    data_summary = serializers.DictField(help_text=_("数据规模摘要(文档数/存储大小)"), required=False)
    request_summary = serializers.DictField(help_text=_("请求速率与延迟摘要(indexing/search)"), required=False)
    thread_pool_summary = serializers.DictField(
        help_text=_("线程池摘要(queue_peak，以及5分钟窗口拒绝增量峰值字段rejected_peak)"),
        required=False,
    )
    datanode_resource_summary = serializers.DictField(
        help_text=_("数据节点资源摘要(热/冷节点CPU、内存、磁盘、磁盘IO，以及仅统计data node的JVM)"),
        required=False,
    )
    master_resource_summary = serializers.DictField(help_text=_("Master资源摘要(CPU)"), required=False)
