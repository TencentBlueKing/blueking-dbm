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

from django.apps import AppConfig
from django.db.models.signals import post_migrate

logger = logging.getLogger("root")


def init_cluster_load_default_rules(sender, **kwargs):
    """迁移后确保默认集群负载判定规则存在（仅在 default 数据库执行）"""
    if kwargs.get("using") != "default":
        return
    from backend.db_monitor.models import ClusterLoadRule

    try:
        created_count = ClusterLoadRule.init_default_rules()
        if created_count:
            logger.info("init_cluster_load_default_rules created %s rules", created_count)
    except Exception as err:  # pylint: disable=broad-except
        logger.warning(f"init_cluster_load_default_rules occur error, {err}")


class DBMonitor(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "backend.db_monitor"

    def ready(self):
        post_migrate.connect(init_cluster_load_default_rules, sender=self)
