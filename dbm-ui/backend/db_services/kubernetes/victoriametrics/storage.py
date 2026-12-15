# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from django.utils.translation import gettext_lazy as _

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.exceptions import AppBaseException
from backend.flow.utils.k8s_db.vm.consts import QUERY_TOPO_NAME, STORAGE_ADDON_TYPE
from backend.utils.basic import chunk_lists

# DBS 批量集群查询和绑定关系分页的上限均为 100。
DBS_BATCH_SIZE = 100


def get_storage_summaries(bk_biz_id: int, cluster_ids: list, *, by_crd_id: bool = False) -> dict:
    """按 DBM ID 或绑定表中的 DBS 主键批量查询，结果统一以 DBM ID 索引。"""
    summaries = {}
    key = "crdClusterIds" if by_crd_id else "clusterIds"
    for ids in chunk_lists(cluster_ids, DBS_BATCH_SIZE):
        rows = KubernetesApi.batch_cluster_detail({key: ids, "vmStorageOnly": True}, use_admin=True)
        for row in rows:
            if "dbmClusterId" not in row:
                raise AppBaseException(_("DBS 未返回 VM 存储摘要，请检查服务版本"))
            cluster_id = row["dbmClusterId"]
            if row["bkBizId"] != bk_biz_id or not cluster_id:
                continue
            if cluster_id in summaries:
                raise AppBaseException(_("VM 标准集群元数据重复，请联系管理员"))
            summaries[cluster_id] = row
    return summaries


def list_vm_cluster_bindings(bk_biz_id: int, query_cluster_id: int) -> list:
    """校验 DBM 查询集群并转换为 DBS 主键，分页读取完整绑定记录。"""
    cluster = Cluster.objects.filter(
        id=query_cluster_id, bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsSelect
    ).first()
    if not cluster:
        raise AppBaseException(_("当前业务下不存在该 VM 查询集群"))
    detail = KubernetesApi.cluster_detail({"cluster_id": cluster.id}, use_admin=True) or {}
    if (
        not detail.get("id")
        or detail.get("clusterName") != cluster.name
        or detail.get("bkBizId") != bk_biz_id
        or detail.get("topoName") != QUERY_TOPO_NAME
        or (detail.get("addonInfo") or {}).get("addonType") != STORAGE_ADDON_TYPE
    ):
        raise AppBaseException(_("VM 查询集群元数据校验失败"))

    bindings = []
    page = 1
    while True:
        data = KubernetesApi.list_vm_cluster_bindings(
            {"selectClusterId": detail["id"], "page": page, "limit": DBS_BATCH_SIZE}, use_admin=True
        )
        bindings.extend(data["result"])
        if len(bindings) >= data["count"]:
            return bindings
        if not data["result"]:
            raise AppBaseException(_("VM 集群绑定关系分页数据不完整"))
        page += 1
