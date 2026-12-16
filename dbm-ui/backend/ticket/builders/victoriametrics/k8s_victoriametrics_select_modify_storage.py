# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making BlueKing-BK-DBM available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_services.kubernetes.victoriametrics.storage import get_query_cluster_detail, resolve_storage_sources
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import TicketBaseValidateSerializerMixin
from backend.ticket.builders.victoriametrics.base import BaseK8sVmTicketFlowBuilder, StorageClusterIdsField
from backend.ticket.builders.victoriametrics.enums import VictoriaMetricsOperationType
from backend.ticket.constants import TicketType


class K8sVmSelectModifyStorageDetailSerializer(TicketBaseValidateSerializerMixin, serializers.Serializer):
    cluster_id = serializers.IntegerField(min_value=1, help_text=_("查询集群 ID"))
    storage_cluster_ids = StorageClusterIdsField()
    clusters = serializers.DictField(read_only=True, help_text=_("集群信息"))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        biz = int(self.context["bk_biz_id"])
        detail = get_query_cluster_detail(biz, attrs["cluster_id"])
        target = (detail.get("k8sClusterConfig") or {}).get("clusterName")
        resolve_storage_sources(biz, attrs["storage_cluster_ids"], target)
        return attrs


class K8sVmSelectModifyStorageFlowParamBuilder(builders.FlowParamBuilder):
    controller = K8sVmController.vm_select_modify_storage_scene

    def format_ticket_data(self):
        keys = ("uid", "ticket_type", "created_by", "bk_biz_id", "cluster_id", "storage_cluster_ids")
        self.ticket_data = {key: self.ticket_data[key] for key in keys}


@builders.BuilderFactory.register(
    TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE,
    phase=ClusterPhase.ONLINE,
    iam=ActionEnum.K8S_VICTORIAMETRICS_MANAGE,
)
class K8sVmSelectModifyStorageFlowBuilder(BaseK8sVmTicketFlowBuilder):
    cluster_types = [ClusterType.K8sVictoriametricsSelect.value]
    serializer = K8sVmSelectModifyStorageDetailSerializer
    inner_flow_builder = K8sVmSelectModifyStorageFlowParamBuilder
    inner_flow_name = _("VictoriaMetrics 修改存储来源集群")
    operation_type = VictoriaMetricsOperationType.UpdateCluster
