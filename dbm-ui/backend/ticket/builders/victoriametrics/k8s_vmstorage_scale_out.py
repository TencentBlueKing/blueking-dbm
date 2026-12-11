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
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import TicketBaseValidateSerializerMixin
from backend.ticket.builders.victoriametrics.base import BaseK8sVmTicketFlowBuilder
from backend.ticket.constants import TicketType


class K8sVmStorageScaleOutDetailSerializer(TicketBaseValidateSerializerMixin, serializers.Serializer):
    cluster_id = serializers.IntegerField(min_value=1, help_text=_("集群 ID"))
    target_replicas = serializers.IntegerField(min_value=1, max_value=480, help_text=_("目标总副本数"))


class K8sVmStorageScaleOutFlowParamBuilder(builders.FlowParamBuilder):
    controller = K8sVmController.vmstorage_scale_out_scene


@builders.BuilderFactory.register(
    TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT,
    phase=ClusterPhase.ONLINE,
    iam=ActionEnum.K8S_VICTORIAMETRICS_MANAGE,
)
class K8sVmStorageScaleOutFlowBuilder(BaseK8sVmTicketFlowBuilder):
    cluster_types = [ClusterType.K8sVictoriametricsCluster.value]
    serializer = K8sVmStorageScaleOutDetailSerializer
    inner_flow_builder = K8sVmStorageScaleOutFlowParamBuilder
    inner_flow_name = _("vmstorage 水平扩容及实例服务暴露")
    default_need_itsm = False
    default_need_manual_confirm = False
    editable_need_itsm = False
    editable_need_manual_confirm = False

    @property
    def need_itsm(self):
        return False

    @property
    def need_manual_confirm(self):
        return False
