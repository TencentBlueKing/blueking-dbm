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

from backend.db_meta.enums import ClusterType
from backend.db_services.kubernetes.victoriametrics.storage import resolve_storage_sources
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.victoriametrics.base import (
    StorageClusterIdsField,
    check_storage_view_permission,
    storage_cluster_names,
)
from backend.ticket.builders.victoriametrics.k8s_victoriametrics_cluster_apply import (
    BaseK8sVictoriaMetricsApplyFlowBuilder,
    K8sVictoriaMetricsApplyDetailSerializer,
)
from backend.ticket.constants import TicketType


class K8sVictoriaMetricsSelectApplyDetailSerializer(K8sVictoriaMetricsApplyDetailSerializer):
    storage_cluster_ids = StorageClusterIdsField()

    def to_representation(self, instance):
        # 历史申请单仅保存手填的 storageNode，读取时补空列表，新提单仍需校验来源 ID。
        if "storage_cluster_ids" not in instance:
            instance = {**instance, "storage_cluster_ids": []}
        data = super().to_representation(instance)
        data["storage_clusters"] = storage_cluster_names(
            self.context.get("ticket_bk_biz_id"), data["storage_cluster_ids"]
        )
        return data

    def validate(self, attrs):
        check_storage_view_permission(self.context, attrs["storage_cluster_ids"])
        attrs = super().validate(attrs)
        resolve_storage_sources(
            int(self.context["bk_biz_id"]), attrs["storage_cluster_ids"], attrs["k8s_cluster_name"]
        )
        return attrs


@builders.BuilderFactory.register(
    TicketType.K8S_VICTORIAMETRICS_SELECT_APPLY,
    is_apply=True,
    cluster_type=ClusterType.K8sVictoriametricsSelect,
    iam=ActionEnum.K8S_VICTORIAMETRICS_APPLY,
)
class K8sVictoriaMetricsSelectApplyFlowBuilder(BaseK8sVictoriaMetricsApplyFlowBuilder):
    serializer = K8sVictoriaMetricsSelectApplyDetailSerializer
    inner_flow_name = _("VictoriaMetrics 查询集群部署执行")
