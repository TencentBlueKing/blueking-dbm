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

from django.utils.translation import gettext as _
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models.cluster import Cluster
from backend.exceptions import AppBaseException
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, ResourceActionPermission
from backend.iam_app.handlers.drf_perm.cluster import ClusterDetailPermission
from backend.utils.basic import chunk_lists

logger = logging.getLogger("root")
CLUSTER_REFS_BATCH_SIZE = 100


def matches_operate_cluster(cluster, params):
    """跳过无法定位的同名候选，目标三元组的业务归属冲突则立即拒绝。"""
    try:
        detail = KubernetesApi.cluster_detail({"cluster_id": cluster.id}, use_admin=True)
    except AppBaseException:
        logger.warning("查询 DBS 集群信息失败，cluster_id=%s", cluster.id, exc_info=True)
        return False

    if not isinstance(detail, dict):
        logger.warning("DBS 集群身份信息格式异常，cluster_id=%s", cluster.id)
        return False
    config = detail.get("k8sClusterConfig")
    target = config.get("clusterName") if isinstance(config, dict) else None
    if not target or not detail.get("namespace") or not detail.get("clusterName"):
        logger.warning("DBS 集群身份信息不完整，cluster_id=%s", cluster.id)
        return False

    matches = (detail["clusterName"], target, detail["namespace"]) == (
        params["clusterName"],
        params["k8sClusterName"],
        params["namespace"],
    )
    if not cluster.bk_biz_id or detail.get("bkBizId") != cluster.bk_biz_id or detail["clusterName"] != cluster.name:
        logger.warning("DBS 集群归属与 DBM 不一致，cluster_id=%s", cluster.id)
        if matches:
            raise PermissionDenied(_("无法确认集群归属"))
        return False
    return matches


def _filter_operate_clusters_by_refs(clusters, params):
    """先用 DBS 集群概要筛选 BCS 和 namespace，避免跨业务逐个查询详情。"""
    clusters = list(clusters)
    cluster_ids = [cluster.id for cluster in clusters]
    refs = {}
    for ids in chunk_lists(cluster_ids, CLUSTER_REFS_BATCH_SIZE):
        try:
            rows = KubernetesApi.batch_cluster_refs({"clusterIds": ids}, use_admin=True)
        except AppBaseException:
            logger.warning("批量查询 DBS 集群概要失败，cluster_ids=%s", ids, exc_info=True)
            return clusters
        if not isinstance(rows, list):
            logger.warning("DBS 集群概要响应格式异常，cluster_ids=%s", ids)
            return clusters
        for row in rows:
            if isinstance(row, dict) and row.get("dbmClusterId") in ids:
                refs[row["dbmClusterId"]] = row

    return [
        cluster
        for cluster in clusters
        if (
            refs.get(cluster.id, {}).get("k8sClusterName") == params["k8sClusterName"]
            and refs.get(cluster.id, {}).get("namespace") == params["namespace"]
        )
    ]


def resolve_operate_cluster(params, bk_biz_id=None):
    """仅使用路由提供的业务 ID 缩小候选范围，Toolbox 不能信任客户端传入的业务 ID。"""
    filters = {"name": params["clusterName"], "cluster_type__in": ClusterType.k8s_container_cluster_type_values()}
    if bk_biz_id is not None:
        filters["bk_biz_id"] = bk_biz_id
    candidates = Cluster.objects.filter(**filters)
    if bk_biz_id is None:
        candidates = _filter_operate_clusters_by_refs(candidates, params)
    match = None
    for cluster in candidates:
        if not matches_operate_cluster(cluster, params):
            continue
        if match is not None:
            raise PermissionDenied(_("无法唯一定位集群"))
        match = cluster
    if match is None or (bk_biz_id is not None and match.bk_biz_id != bk_biz_id):
        raise PermissionDenied(_("无法唯一定位集群"))
    return match


class K8sRegionPermission(BasePermission):
    def has_permission(self, request, view):
        params = view.toolbox_params
        biz_id = params.get("bkBizId")
        if biz_id is None:
            if not params["isPublic"]:
                raise PermissionDenied(_("查询独占集群区域需指定 bkBizId"))
            return True
        return DBManagePermission(bk_biz_id=biz_id).has_permission(request, view)


class K8sOperatePermission(BasePermission):
    def __init__(self, action_key):
        self.action_key = action_key

    def has_permission(self, request, view):
        cluster = view.operate_cluster
        try:
            action = ActionEnum.cluster_type_to_action(cluster.cluster_type, action_key=self.action_key)
        except AttributeError:
            # 仅尚未注册集群动作的类型沿用业务鉴权，IAM 拒绝时禁止降级。
            if cluster.cluster_type not in (ClusterType.K8sRisingwaveHa, ClusterType.K8sGreptimedbHa):
                raise PermissionDenied(_("未配置集群操作权限"))
            return DBManagePermission(bk_biz_id=cluster.bk_biz_id).has_permission(request, view)

        resource = ResourceEnum.cluster_type_to_resource_meta(cluster.cluster_type)
        if not resource or resource not in action.related_resource_types:
            raise PermissionDenied(_("未配置集群资源权限"))
        permission = ResourceActionPermission(
            actions=[action], resource_meta=resource, instance_ids_getter=lambda request, view: [cluster.id]
        )
        return permission.has_permission(request, view)


class K8sInstancePermission(BasePermission):
    def has_permission(self, request, view):
        # 实例详情没有路径集群 ID，按实际目标校验集群查看权限。
        cluster = resolve_operate_cluster(view.instance_params, view.kwargs["bk_biz_id"])
        permission = ClusterDetailPermission()
        permission.cluster_id = cluster.id
        return permission.has_permission(request, view)
