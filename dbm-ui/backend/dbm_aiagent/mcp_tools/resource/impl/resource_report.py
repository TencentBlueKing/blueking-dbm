"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from backend.db_report.models.resource_report import ResourcePoolChangeReport, ResourcePoolDetailReport

MODEL_MAP = {
    "detail": ResourcePoolDetailReport,
    "change": ResourcePoolChangeReport,
}

COMMON_FIELDS = (
    "bk_biz_id",
    "rs_type",
    "city",
    "sub_zone",
    "device_class",
    "os_name",
    "cpu_num",
    "dram_cap",
    "total_data_storage_cap",
    "disk_type",
    "cnt",
    "create_at",
    "stat_at",
)
FIELDS_MAP = {
    "detail": COMMON_FIELDS,
    "change": ("event",) + COMMON_FIELDS,
}


def query_resource_report(params):
    """按 stat_at 区间(+rs_type)查询资源池存量/变化报表数据"""
    data_type = params["data_type"]
    model = MODEL_MAP[data_type]
    qs = model.objects.using("report_db").filter(stat_at__gte=params["start_date"], stat_at__lte=params["end_date"])
    if params.get("rs_type"):
        qs = qs.filter(rs_type=params["rs_type"])
    total = qs.count()
    # 分页上限, 按统计日期+维度排序保证结果稳定
    rows = list(
        qs.values(*FIELDS_MAP[data_type]).order_by("stat_at", "rs_type", "city", "sub_zone", "device_class")[
            : params["limit"]
        ]
    )
    return {"total": total, "rows": rows}
