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
from rest_framework.exceptions import ValidationError

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models.cluster import Cluster
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.flow.views.k8s_vmstorage_scale_out import K8sVmStorageScaleOutSerializer
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket


def scale_out_vmstorage(validated_data, username):
    """按目标总副本数启动 vmstorage 扩容及实例服务暴露流程。"""
    scaling = validated_data["horizontalScaling"]
    if len(scaling) != 1:
        raise ValidationError(_("vmstorage 扩容需单独提交"))
    changes = (scaling[0].get("scaleOut") or {}).get("replicaChanges")
    if type(changes) is not int or changes <= 0:
        raise ValidationError(_("vmstorage 仅支持水平扩容"))
    resource = VictoriaMetricsClusterListRetrieveResource
    matches = []
    for cluster in Cluster.objects.filter(
        name=validated_data["clusterName"], cluster_type=ClusterType.K8sVictoriametricsCluster.value
    ):
        identity = resource.get_cluster_context(cluster)
        if (
            identity["k8s_cluster_name"] == validated_data["k8sClusterName"]
            and identity["namespace"] == validated_data["namespace"]
        ):
            matches.append(cluster)
    if len(matches) != 1:
        raise ValidationError(_("无法唯一定位 VM 集群"))
    detail = KubernetesApi.cluster_describe(validated_data, use_admin=True)
    components = [item for item in detail["spec"]["componentList"] if item.get("componentName") == "vmstorage"]
    if len(components) != 1 or type(components[0].get("replicas")) is not int:
        raise ValidationError(_("vmstorage 副本数无效"))
    serializer = K8sVmStorageScaleOutSerializer(
        data={
            "bk_biz_id": matches[0].bk_biz_id,
            "cluster_id": matches[0].id,
            "target_replicas": components[0]["replicas"] + changes,
            "created_by": username,
        }
    )
    serializer.is_valid(raise_exception=True)
    params = serializer.validated_data
    ticket = Ticket.create_ticket(
        ticket_type=TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT,
        creator=params["created_by"],
        bk_biz_id=params["bk_biz_id"],
        remark=_("vmstorage 水平扩容"),
        details={"cluster_id": params["cluster_id"], "target_replicas": params["target_replicas"]},
    )
    return {"ticket_id": ticket.id}
