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
from typing import Dict, List, Optional

from django.utils.translation import gettext_lazy as _

from backend.db_meta.api.cluster_state.fields.base import NativeStateField
from backend.db_meta.api.cluster_state.values import StateFilter, StateValue
from backend.db_meta.enums import ClusterPhase, ClusterStatus, StateValueType
from backend.db_meta.models import Cluster


class PhaseField(NativeStateField):
    """集群阶段，数据来源：Cluster.phase。只支持 IN，多个取值之间 OR，在 SQL 中过滤"""

    key = "phase"
    name = _("集群阶段")
    help_text = _("集群的启用/禁用阶段，取自 Cluster.phase")
    value_type = StateValueType.ENUM.value
    filterable = True
    choices = ClusterPhase.get_choices()

    def batch_get(self, cluster_ids: List[int], filters: Optional[List[StateFilter]] = None) -> Dict[int, StateValue]:
        """一次查询读取 phase"""
        clusters = Cluster.objects.filter(id__in=cluster_ids)
        if filters:
            clusters = clusters.filter(phase__in=filters[0].values)
        return {cluster_id: self.make_state(phase) for cluster_id, phase in clusters.values_list("id", "phase")}


class StatusField(NativeStateField):
    """
    集群健康状态，数据来源：Cluster.status，展示文案以 ClusterStatus 为准。
    只支持 IN，多个取值之间 OR，在 SQL 中过滤
    """

    key = "status"
    name = _("集群状态")
    help_text = _("集群的健康状态，取自 Cluster.status")
    value_type = StateValueType.ENUM.value
    filterable = True
    choices = ClusterStatus.get_choices()

    def batch_get(self, cluster_ids: List[int], filters: Optional[List[StateFilter]] = None) -> Dict[int, StateValue]:
        """一次查询读取 status"""
        clusters = Cluster.objects.filter(id__in=cluster_ids)
        if filters:
            clusters = clusters.filter(status__in=filters[0].values)
        return {cluster_id: self.make_state(status) for cluster_id, status in clusters.values_list("id", "status")}
