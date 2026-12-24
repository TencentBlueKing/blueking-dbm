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
from typing import Any, Dict, List

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterEntryRole
from backend.db_meta.models.cluster import Cluster
from backend.db_proxy.models import ClusterExtension
from backend.db_services.kubernetes.resources.query import KubernetesBaseListRetrieveResource
from backend.db_services.kubernetes.victoriametrics.storage import DBS_BATCH_SIZE
from backend.exceptions import AppBaseException
from backend.flow.utils.k8s_db.vm.consts import VMINSERT_PORT, VMSELECT_PORT
from backend.utils.basic import chunk_lists

logger = logging.getLogger(__name__)


class VictoriaMetricsBaseListRetrieveResource(KubernetesBaseListRetrieveResource):
    fields = [
        *KubernetesBaseListRetrieveResource.fields,
    ]

    @staticmethod
    def fill_cluster_refs(clusters):
        """按当前页 DBM 集群 ID 补充部署信息，单批失败时保留其他批次和原分页。"""
        refs = {}
        cluster_ids = list(dict.fromkeys(cluster["id"] for cluster in clusters))
        for ids in chunk_lists(cluster_ids, DBS_BATCH_SIZE):
            try:
                rows = KubernetesApi.batch_cluster_refs({"clusterIds": ids}, use_admin=True)
            except AppBaseException:
                logger.warning("批量获取 VM 集群概要失败，cluster_ids=%s", ids, exc_info=True)
                continue
            if not isinstance(rows, list):
                logger.warning("DBS 集群概要响应格式异常，cluster_ids=%s", ids)
                continue
            for row in rows:
                if not isinstance(row, dict) or row.get("dbmClusterId") not in ids:
                    continue
                refs[row["dbmClusterId"]] = row

        for cluster in clusters:
            ref = refs.get(cluster["id"], {})
            cluster["k8s_cluster_name"] = ref.get("k8sClusterName") or ""
            cluster["namespace"] = ref.get("namespace") or ""

    @classmethod
    def _to_cluster_representation(
        cls,
        cluster: Cluster,
        cluster_entry: List[Dict[str, str]],
        db_module_names_map: Dict[int, str],
        cluster_entry_map: Dict[int, Dict[str, str]],
        cluster_operate_records_map: Dict[int, List],
        cloud_info: Dict[str, Any],
        biz_info,
        cluster_stats_map: Dict[str, Dict[str, int]],
        cluster_zone_map: Dict[str, str],
        dns_to_clb: bool = False,
        **kwargs,
    ) -> Dict[str, Any]:
        cluster_info = super()._to_cluster_representation(
            cluster,
            cluster_entry,
            db_module_names_map,
            cluster_entry_map,
            cluster_operate_records_map,
            cloud_info,
            biz_info,
            cluster_stats_map,
            cluster_zone_map,
            dns_to_clb,
            **kwargs,
        )
        cluster_info.update(cls._get_victoriametrics_entries(cluster_info))
        cluster_info["access_url"] = ClusterExtension.get_cluster_service_url(cluster)
        return cluster_info

    @classmethod
    def _get_victoriametrics_entries(cls, cluster_info: Dict[str, Any]) -> Dict[str, str]:
        # 统一域名后 vminsert / vmselect 共用集群域名，仅以端口区分
        domain = cluster_info.get("master_domain", "")
        for entry in cluster_info.get("cluster_entry", []):
            if entry.get("role") == ClusterEntryRole.MASTER_ENTRY.value:
                domain = entry.get("entry") or domain
        return {
            "write_entry": f"{domain}:{VMINSERT_PORT}",
            "query_entry": f"{domain}:{VMSELECT_PORT}",
        }
