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
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models.cluster import Cluster
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.flow.views.k8s_vmstorage_scale_out import K8sVmStorageScaleOutSerializer
from backend.ticket.constants import TICKET_FINISHED_STATUS_SET, TicketType
from backend.ticket.exceptions import TicketDuplicationException
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.models import Ticket


def scale_out_vmstorage(validated_data, username, ignore_duplication=False):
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
    cluster = matches[0]
    current_replicas = components[0]["replicas"]
    serializer = K8sVmStorageScaleOutSerializer(
        data={
            "bk_biz_id": cluster.bk_biz_id,
            "cluster_id": cluster.id,
            "target_replicas": current_replicas + changes,
            "created_by": username,
        }
    )
    serializer.is_valid(raise_exception=True)
    params = serializer.validated_data
    ticket_type = TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT
    with transaction.atomic():
        # 锁定集群，避免并发提交同时通过重复单据检查。
        Cluster.objects.select_for_update().get(pk=cluster.pk)
        duplicate = (
            Ticket.objects.filter(bk_biz_id=cluster.bk_biz_id, ticket_type=ticket_type, details__cluster_id=cluster.id)
            .exclude(status__in=TICKET_FINISHED_STATUS_SET)
            .order_by("-id")
            .first()
        )
        if duplicate and not ignore_duplication:
            raise TicketDuplicationException(
                context=_("系统检测到已提交过包含相同集群的同类单据[{}]，是否继续?").format(duplicate.id),
                data={"duplicate_cluster_ids": [cluster.id], "duplicate_ticket_id": duplicate.id},
            )
        ticket = Ticket.create_ticket(
            ticket_type=ticket_type,
            creator=params["created_by"],
            bk_biz_id=params["bk_biz_id"],
            remark=_("vmstorage 水平扩容"),
            details={
                "cluster_id": params["cluster_id"],
                "clusters": {str(cluster.id): cluster.to_dict()},
                "current_replicas": current_replicas,
                "target_replicas": params["target_replicas"],
            },
            auto_execute=False,
        )
        transaction.on_commit(lambda: TicketFlowManager(ticket=ticket).run_next_flow())
    return {"ticket_id": ticket.id}
