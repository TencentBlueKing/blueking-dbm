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
from rest_framework.exceptions import PermissionDenied

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.flow.utils.k8s_db.vm.consts import NAMESPACE_PREFIX
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission
from backend.ticket.builders.surrealdb.base import BaseSurrealDBTicketFlowBuilder


def check_storage_view_permission(context, cluster_ids):
    permission = ResourceActionPermission(
        [ActionEnum.K8S_VICTORIAMETRICS_VIEW],
        ResourceEnum.K8S_VICTORIAMETRICS,
        instance_ids_getter=lambda request, view: cluster_ids,
    )
    if not cluster_ids or not permission.has_permission(context["request"], context["view"]):
        raise PermissionDenied(_("无存储来源集群查看权限"))


def storage_cluster_names(bk_biz_id, ids):
    """按提单顺序展示标准集群，已删除的来源仍保留原 ID。"""
    names = {}
    if ids and bk_biz_id:
        names = dict(
            Cluster.objects.filter(
                bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsCluster, id__in=ids
            ).values_list("id", "name")
        )
    return [{"id": cid, "cluster_name": names.get(cid, "")} for cid in ids]


class StorageClusterIdsField(serializers.ListField):
    child = serializers.IntegerField(min_value=1)

    def __init__(self):
        super().__init__(allow_empty=False, help_text=_("存储来源集群 ID"))


class BaseK8sVmTicketFlowBuilder(BaseSurrealDBTicketFlowBuilder):
    group = DBType.K8sVictoriametrics.value
    cluster_types = [
        ClusterType.K8sVictoriametricsCluster.value,
        ClusterType.K8sVictoriametricsSelect.value,
    ]
    namespace_prefix = NAMESPACE_PREFIX
