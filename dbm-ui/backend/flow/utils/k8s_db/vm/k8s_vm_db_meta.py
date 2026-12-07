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

from django.db.transaction import atomic
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta import api
from backend.db_meta.models import Cluster
from backend.db_proxy.constants import ClusterServiceType
from backend.db_proxy.models import ClusterExtension

logger = logging.getLogger("flow")


class VmDBMeta(object):
    def __init__(self, ticket_data: dict):
        """
        @param ticket_data : 单据信息
        """
        self.ticket_data = ticket_data

    def write(self) -> dict:
        function_name = self.ticket_data["ticket_type"].lower()
        if hasattr(self, function_name):
            return getattr(self, function_name)()

        logger.error(_("找不到单据类型需要变更的cmdb函数{}，请联系系统管理员").format(function_name))
        return {}

    def k8s_victoriametrics_enable(self) -> dict:
        api.cluster.k8s_vm.enable(self.ticket_data["cluster_id"])
        return {"id": self.ticket_data["cluster_id"]}

    @atomic
    def k8s_victoriametrics_delete(self) -> dict:
        cluster_id = self.ticket_data["cluster_id"]
        cluster = Cluster.objects.select_for_update().get(id=cluster_id)
        api.cluster.k8s_vm.delete(cluster_id)
        ClusterExtension.objects.filter(
            bk_biz_id=cluster.bk_biz_id,
            db_type=DBType.K8sVictoriametrics,
            cluster_name=cluster.name,
            service_type=ClusterServiceType.VM_WEB_UI,
            is_deleted=False,
        ).update(is_deleted=True, is_flush=False)
        return {"id": cluster_id}

    def k8s_victoriametrics_destroy(self) -> dict:
        return self.k8s_victoriametrics_delete()

    def k8s_victoriametrics_disable(self) -> dict:
        api.cluster.k8s_vm.disable(self.ticket_data["cluster_id"])
        return {"id": self.ticket_data["cluster_id"]}

    def k8s_victoriametrics_apply(self) -> dict:
        # 部署VictoriaMetrics，更新cmdb
        cluster = {
            "name": self.ticket_data["cluster_name"],
            "alias": self.ticket_data["cluster_alias"],
            "bk_biz_id": self.ticket_data["bk_biz_id"],
            "cluster_type": self.ticket_data["cluster_type"],
            "immute_domain": self.ticket_data["domain"],
            "major_version": self.ticket_data["major_version"],
            "phase": "online",
            "status": "normal",
            "region": self.ticket_data["region"],
            "creator": self.ticket_data["created_by"],
        }

        with atomic():
            return api.cluster.k8s_vm.create(**cluster)

    def k8s_victoriametrics_cluster_apply(self) -> dict:
        return self.k8s_victoriametrics_apply()

    def k8s_victoriametrics_select_apply(self) -> dict:
        return self.k8s_victoriametrics_apply()
