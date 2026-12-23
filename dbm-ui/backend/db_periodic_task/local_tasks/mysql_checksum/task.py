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
from datetime import datetime

from celery.schedules import crontab
from django.db.models.functions import Mod
from django.utils import timezone

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_periodic_task.local_tasks import register_periodic_task
from backend.db_periodic_task.local_tasks.context_manager import start_new_span
from backend.db_periodic_task.local_tasks.mysql_checksum.generate_report import generate_cluster_report
from backend.db_periodic_task.utils import TimeUnit, calculate_countdown

logger = logging.getLogger("celery")


@register_periodic_task(run_every=crontab(day_of_week="1,2,3,4,5", hour="4, 5, 6, 7", minute="13"))
def generate_checksum_report():
    """
    巡检前天的校验结果，存入db_report数据库。周六、周日数据库不校验数据。
    """
    local_tz = datetime.now().astimezone().tzinfo
    now = datetime.now(local_tz)

    cluster_type_filter = [ClusterType.TenDBHA.value, ClusterType.TenDBCluster.value]

    current_hour = timezone.localtime().hour

    cluster_ids = list(
        Cluster.objects.filter(cluster_type__in=cluster_type_filter)
        .annotate(id_mod_hour=Mod("id", 4))
        .filter(id_mod_hour=current_hour - 4)
        .values_list("id", flat=True)
    )

    total = len(cluster_ids)
    logger.info("[mysql_checksum_daily_report] schedule start: hour=%s clusters=%d", current_hour, total)
    for index, cluster_id in enumerate(cluster_ids):
        countdown = calculate_countdown(count=total, index=index, duration=40 * TimeUnit.MINUTE)
        logger.debug(
            "[mysql_checksum_daily_report] cluster(%s) report task will run after %s seconds.", cluster_id, countdown
        )
        # 每个集群在独立任务中执行
        with start_new_span(generate_cluster_report):
            generate_cluster_report.apply_async(
                kwargs={"index": index, "cluster_id": int(cluster_id), "now": now},
                countdown=countdown,
            )

    logger.info("[mysql_checksum_daily_report] schedule finish: hour=%s clusters=%d", current_hour, total)
