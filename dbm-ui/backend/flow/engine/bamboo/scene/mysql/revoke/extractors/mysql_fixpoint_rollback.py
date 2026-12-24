# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

MySQL 定点构造到新集群单据的候选主机 Extractor。

适用单据：MYSQL_ROLLBACK_CLUSTER / MYSQL_FIXPOINT_NEW_CLUSTER / MYSQL_ROLLBACK（``rollback_cluster_type``
为 BUILD_INTO_NEW_CLUSTER 时，inner flow 绑定 ``mysql_rollback_data_cluster_scene``）。

模块职责：
  - 从 ``info["bk_rollback"]`` 中提取本单新申领的回档主机，每条 info 产出 1 个 :class:`ResourceGroup`
  - 回档主机由 rollback_data_flow 以源集群主节点端口安装单实例，集群类型随源集群：
    源集群为 TenDBSingle 时角色为 orphan，否则为 backend_master
  - 端口 / 域名 / 现有 proxy 由 ``info["cluster_id"]`` 反查 DBM 元数据

边界：
  - ``bk_rollback`` 缺失或非 dict / 缺 ip|bk_host_id → 抛 :class:`NormalTenDBFlowException`
  - ``cluster_id`` 对应源集群已被删除 → 抛 :class:`NormalTenDBFlowException`
"""
from typing import Any, Dict, List

from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.mysql.common.exceptions import NormalTenDBFlowException
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup, RevokeUnit
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors._cluster_meta import (
    load_tendbha_cluster_meta,
    validate_host_dict,
)
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors.base import HostExtractor

#: 日志/异常前缀：便于在 revoke_flow 顶层兜底日志中快速定位来源
_ERR_PREFIX: str = "[MysqlFixpointRollbackExtractor]"


class MysqlFixpointRollbackExtractor(HostExtractor):
    """MySQL 定点构造到新集群单据的候选主机 Extractor。

    使用方式：
      extractor = MysqlFixpointRollbackExtractor()
      groups = extractor.extract(ticket_data)

    线程安全：是（无实例状态）
    边界：参见模块 docstring
    """

    #: 日志/异常前缀：供基类统一错误消息使用
    _err_prefix: str = _ERR_PREFIX

    def _extract_one_info(
        self,
        info: Dict[str, Any],
        info_idx: int,
        bk_biz_id: int,
    ) -> List[ResourceGroup]:
        """处理单条 info，产出 :class:`ResourceGroup` 单元素列表。

        :param info: 已校验为 dict 的单条 info（含 ``bk_rollback`` / ``cluster_id``）
        :param info_idx: info 索引
        :param bk_biz_id: 业务 id
        :return: ``[ResourceGroup]``；每条 info 固定产出 1 组（1 台回档主机）
        边界：参见模块 docstring
        """
        rollback_host = info.get("bk_rollback")
        validate_host_dict(host=rollback_host, err_prefix=_ERR_PREFIX, info_idx=info_idx, field_name="bk_rollback")

        cluster_id: Any = info.get("cluster_id")
        cluster: Cluster = Cluster.objects.filter(id=cluster_id).first()
        if cluster is None:
            raise NormalTenDBFlowException(
                message="{} infos[{}].cluster_id={} removed from DBM meta".format(_ERR_PREFIX, info_idx, cluster_id)
            )

        # 回档主机与源集群主节点同端口；TenDBHA 源集群同时需要现有 proxy 供 F2.d 判定
        meta: Dict[str, Any] = load_tendbha_cluster_meta(
            cluster_ids=[cluster.id], err_prefix=_ERR_PREFIX, info_idx=info_idx
        )
        is_single: bool = cluster.cluster_type == ClusterType.TenDBSingle.value

        unit = RevokeUnit(
            ip=str(rollback_host["ip"]),
            bk_host_id=int(rollback_host["bk_host_id"]),
            bk_cloud_id=int(rollback_host.get("bk_cloud_id", 0)),
            bk_biz_id=bk_biz_id,
            role=InstanceRole.ORPHAN.value if is_single else InstanceRole.BACKEND_MASTER.value,
            expected_ports=meta["storage_expected_ports"],
            cluster_type=cluster.cluster_type,
        )
        return [
            ResourceGroup(
                group_id="info_{}".format(info_idx),
                units=(unit,),
                cluster_domains=meta["cluster_domains"],
                clb_regions=meta["clb_regions"],
                access_layer_proxies=meta["access_layer_proxies"],
            )
        ]
