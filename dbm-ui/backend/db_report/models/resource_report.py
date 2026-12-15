"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from django.db import models


class ResourcePoolDetailReport(models.Model):
    """Unmanaged mapping of db_report_resource_detail (report_db). 仅通过 values() 只读查询。"""

    bk_biz_id = models.IntegerField()
    rs_type = models.CharField(max_length=64)
    city = models.CharField(max_length=128)
    sub_zone = models.CharField(max_length=32)
    device_class = models.CharField(max_length=64)
    os_name = models.CharField(max_length=64)
    cpu_num = models.IntegerField()
    dram_cap = models.IntegerField()
    total_data_storage_cap = models.IntegerField(blank=True, null=True)
    disk_type = models.IntegerField(blank=True, null=True)
    cnt = models.IntegerField(default=0)
    create_at = models.DateField()
    stat_at = models.DateField(primary_key=True)

    class Meta:
        managed = False
        db_table = "db_report_resource_detail"
        app_label = "db_report"


class ResourcePoolChangeReport(models.Model):
    """Unmanaged mapping of db_report_resource_change_detail (report_db). 仅通过 values() 只读查询。"""

    bk_biz_id = models.IntegerField()
    rs_type = models.CharField(max_length=64)
    event = models.CharField(max_length=128)
    city = models.CharField(max_length=128)
    sub_zone = models.CharField(max_length=32)
    device_class = models.CharField(max_length=64)
    os_name = models.CharField(max_length=64)
    cpu_num = models.IntegerField()
    dram_cap = models.IntegerField()
    total_data_storage_cap = models.IntegerField(blank=True, null=True)
    disk_type = models.IntegerField(blank=True, null=True)
    cnt = models.IntegerField(default=0)
    create_at = models.DateField()
    stat_at = models.DateField(primary_key=True)

    class Meta:
        managed = False
        db_table = "db_report_resource_change_detail"
        app_label = "db_report"
