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
from rest_framework import serializers
from rest_framework.response import Response

from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.flow.views.base import FlowTestView
from backend.ticket.constants import TicketType
from backend.utils.basic import generate_root_id


class K8sVmStorageScaleOutSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(min_value=1)
    cluster_id = serializers.IntegerField(min_value=1)
    target_replicas = serializers.IntegerField(min_value=1, max_value=480)
    created_by = serializers.CharField(max_length=20)
    uid = serializers.IntegerField(required=False, min_value=1, help_text=_("真实 DBM 单据 ID；不传则独立运行"))


class ScaleOutK8sVmStorageSceneApiView(FlowTestView):
    """vmstorage 扩容场景；target_replicas 为目标总副本数，可通过 uid 关联单据。"""

    def post(self, request):
        serializer = K8sVmStorageScaleOutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ticket_data = dict(serializer.validated_data)
        ticket_data["ticket_type"] = TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value
        root_id = generate_root_id()
        K8sVmController(root_id=root_id, ticket_data=ticket_data).vmstorage_scale_out_scene()
        return Response({"root_id": root_id})
