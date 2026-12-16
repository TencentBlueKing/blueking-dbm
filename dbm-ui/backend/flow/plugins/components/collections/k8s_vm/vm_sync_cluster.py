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

import logging.config
from typing import List

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend.components import KubernetesApi
from backend.db_services.kubernetes.victoriametrics.storage import get_bound_storages, get_query_cluster_detail
from backend.exceptions import ApiRequestError, ApiResultError
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("flow")


class VmSyncClusterService(BaseService):
    """
    同步vm集群
    """

    def _execute(self, data, parent_data):
        trans_data = data.get_one_of_inputs("trans_data")
        global_data = data.get_one_of_inputs("global_data")

        params = {
            "k8sClusterName": global_data["k8s_cluster_name"],
            "namespace": trans_data.namespace,
            "clusterName": global_data["cluster_name"],
            "dbmClusterId": trans_data.cluster_id,
        }
        try:
            KubernetesApi.write_back_cluster_id(params)
        except (ApiRequestError, ApiResultError) as err:
            self.log_error(_("回写VictoriaMetrics集群ID失败: {}").format(err))
            return False
        # 回写 DBM 集群 ID 后才能据此查到查询集群的 DBS 主键，绑定接口需要双方的 DBS 主键。
        if global_data.get("storage_cluster_ids"):
            biz = global_data["bk_biz_id"]
            select_id = get_query_cluster_detail(biz, trans_data.cluster_id)["id"]
            # 上次执行可能只写入了部分绑定，重试时只补齐缺失的来源。
            bound = get_bound_storages(biz, select_id)
            bound_ids = {row["id"] for row, _at in bound.values()}
            for source in trans_data.storage_sources:
                if source["crd_id"] in bound_ids:
                    continue
                KubernetesApi.create_vm_cluster_binding(
                    {
                        "selectClusterId": select_id,
                        "storageClusterId": source["crd_id"],
                        "bk_username": global_data["created_by"],
                    },
                    use_admin=True,
                )
            # 详情和拓扑依赖 DBS 绑定关系，回读后按 DBM 集群 ID 核对是否与申请一致。
            actual = get_bound_storages(biz, select_id)
            if set(actual) != set(global_data["storage_cluster_ids"]):
                self.log_error(_("查询集群存储来源绑定与申请不一致"))
                return False
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class VmSyncClusterComponent(Component):
    name = __name__
    code = "vm_sync_cluster"
    bound_service = VmSyncClusterService
