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

from django.core.management.base import BaseCommand
from django.utils.translation import gettext_lazy as _

from backend.dbm_tools.deploy_exporter import deploy_exporter
from backend.dbm_tools.deploy_exporter import deploy_exporter_by_cluster_domain as _deploy_by_cluster_domain
from backend.dbm_tools.deploy_exporter import deploy_exporter_by_ip as _deploy_by_ip

logger = logging.getLogger("root")


class Command(BaseCommand):
    help = _("部署指定ip,port,bk_cloud_id或cluster_domain的exporter")

    def add_arguments(self, parser):
        parser.add_argument("-p", "--port", type=int, help=_("目标端口"), default=0)
        parser.add_argument("-b", "--bk_cloud_id", type=int, help=_("目标云区域id"), default=0)
        parser.add_argument("-i", "--ip", type=str, help=_("目标ip，支持逗号分隔的IP列表"))
        parser.add_argument("-d", "--cluster_domain", type=str, help=_("目标集群域名"))

    def handle(self, *args, **options):
        logger.setLevel(logging.INFO)
        ip = options.get("ip")
        port = options.get("port", 0)
        bk_cloud_id = options.get("bk_cloud_id", 0)  # 0 表示公有云
        cluster_domain = options.get("cluster_domain")
        for line in deploy_exporter(ip=ip, port=port, bk_cloud_id=bk_cloud_id, cluster_domain=cluster_domain):
            print(line)

    def deploy_exporter_by_cluster_domain(cluster_domain: str, port: int = 0):
        logger.setLevel(logging.INFO)
        for line in _deploy_by_cluster_domain(cluster_domain, port):
            print(line)

    def deploy_exporter(ip: str, port: int = 0, bk_cloud_id: int = 0):
        logger.setLevel(logging.INFO)
        for line in _deploy_by_ip(ip, port, bk_cloud_id):
            print(line)
