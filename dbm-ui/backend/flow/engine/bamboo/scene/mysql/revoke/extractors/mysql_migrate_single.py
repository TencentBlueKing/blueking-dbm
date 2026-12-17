# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBSingle 单节点迁移单据（MYSQL_MIGRATE_SINGLE）的候选主机 Extractor。

模块职责：
  - 从 ``info["bk_new_orphan"]`` 中提取本单新申领的孤儿节点，每条 info 产出 1 个 :class:`ResourceGroup`
  - 新孤儿节点复用源集群孤儿实例的端口；端口 / 域名由 ``info["cluster_ids"]`` 反查 DBM 元数据
    （TenDBSingle 集群的存储实例即孤儿实例，直接复用 :func:`load_tendbha_cluster_meta`）

边界：
  - ``bk_new_orphan`` 缺失或首项缺 ip / bk_host_id → 抛 :class:`NormalTenDBFlowException`
  - ``cluster_ids`` 对应集群已被删除 → 抛 :class:`NormalTenDBFlowException`
"""
from typing import Any, Dict, List, Tuple

from backend.db_meta.enums import ClusterType, InstanceRole
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup, RevokeUnit
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors._cluster_meta import (
    load_tendbha_cluster_meta,
    validate_host_dict,
)
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors.base import HostExtractor

#: 日志/异常前缀：便于在 revoke_flow 顶层兜底日志中快速定位来源
_ERR_PREFIX: str = "[MysqlMigrateSingleExtractor]"


class MysqlMigrateSingleExtractor(HostExtractor):
    """TenDBSingle 单节点迁移单据的候选主机 Extractor。

    使用方式：
      extractor = MysqlMigrateSingleExtractor()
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

        :param info: 已校验为 dict 的单条 info（含 ``bk_new_orphan`` / ``cluster_ids``）
        :param info_idx: info 索引
        :param bk_biz_id: 业务 id
        :return: ``[ResourceGroup]``；每条 info 固定产出 1 组（1 台新孤儿节点）
        边界：参见模块 docstring
        """
        # 资源申请按角色批量写入，bk_new_orphan 是列表；单节点迁移每条 info 只申请 1 台
        new_orphans: List[Dict[str, Any]] = info.get("bk_new_orphan") or []
        validate_host_dict(
            host=new_orphans[0] if new_orphans else None,
            err_prefix=_ERR_PREFIX,
            info_idx=info_idx,
            field_name="bk_new_orphan",
        )
        new_orphan: Dict[str, Any] = new_orphans[0]

        meta: Dict[str, Any] = load_tendbha_cluster_meta(
            cluster_ids=info.get("cluster_ids"), err_prefix=_ERR_PREFIX, info_idx=info_idx
        )
        expected_ports: Tuple[int, ...] = meta["storage_expected_ports"]

        unit = RevokeUnit(
            ip=str(new_orphan["ip"]),
            bk_host_id=int(new_orphan["bk_host_id"]),
            bk_cloud_id=int(new_orphan.get("bk_cloud_id", 0)),
            bk_biz_id=bk_biz_id,
            role=InstanceRole.ORPHAN.value,
            expected_ports=expected_ports,
            cluster_type=ClusterType.TenDBSingle.value,
        )
        return [
            ResourceGroup(
                group_id="info_{}".format(info_idx),
                units=(unit,),
                cluster_domains=meta["cluster_domains"],
                clb_regions=meta["clb_regions"],
            )
        ]
