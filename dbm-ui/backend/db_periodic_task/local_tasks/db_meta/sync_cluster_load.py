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

from celery.schedules import crontab

from backend.db_meta.models import Cluster
from backend.db_monitor.constants import CLUSTER_TYPE_LOAD_RULES
from backend.db_monitor.tasks import sync_cluster_load_state_by_cluster_type
from backend.db_periodic_task.local_tasks import register_periodic_task, start_new_span
from backend.db_periodic_task.utils import TimeUnit, calculate_countdown

logger = logging.getLogger("celery")


@register_periodic_task(run_every=crontab(hour="*/1", minute=10))
def sync_cluster_load_from_monitor():
    """
    定时按固定标准时间窗口刷新各集群负载状态
    TODO：后续接入dispatch queue
    """
    logger.info("sync_cluster_load_from_monitor started")
    supported_cluster_types = [
        getattr(cluster_type, "value", cluster_type) for cluster_type in CLUSTER_TYPE_LOAD_RULES
    ]
    biz_cluster_types = (
        Cluster.objects.filter(cluster_type__in=supported_cluster_types)
        .values_list("bk_biz_id", "cluster_type")
        .distinct()
    )

    count = len(biz_cluster_types)
    for index, (bk_biz_id, cluster_type) in enumerate(biz_cluster_types):
        countdown = calculate_countdown(count=count, index=index, duration=1 * TimeUnit.HOUR)
        logger.info(
            "{}_{} sync_cluster_load_from_monitor will be run after {} seconds.".format(
                bk_biz_id, cluster_type, countdown
            )
        )
        with start_new_span(sync_cluster_load_state_by_cluster_type):
            sync_cluster_load_state_by_cluster_type.apply_async(
                kwargs={"bk_biz_id": bk_biz_id, "cluster_type": cluster_type}, countdown=countdown
            )
