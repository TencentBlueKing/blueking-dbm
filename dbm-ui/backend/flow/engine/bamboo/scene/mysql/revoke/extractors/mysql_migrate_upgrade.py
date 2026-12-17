# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBHA 迁移升级单据（MYSQL_MIGRATE_UPGRADE）的候选主机 Extractor。

模块职责：
  - 从 ``info`` 中提取本单新申领的 new_master / new_slave / ro_slaves[].new_ro_slave，
    每条 info 产出 1 个 :class:`ResourceGroup`（主从必须成组，只读新从库随组）
  - 端口 / 域名 / 现有 proxy 由 ``info["cluster_ids"]`` 反查 DBM 元数据

边界：
  - 任一新机字段缺失 ip / bk_host_id → 抛 :class:`NormalTenDBFlowException`
  - 严禁读取 old_slave / old_ro_slave 等老机器字段
"""
from typing import Any, Dict, List, Tuple

from backend.db_meta.enums import ClusterType, InstanceRole
from backend.flow.engine.bamboo.scene.mysql.common.exceptions import NormalTenDBFlowException
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup, RevokeUnit
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors._cluster_meta import (
    load_tendbha_cluster_meta,
    validate_host_dict,
)
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors.base import HostExtractor

#: 日志/异常前缀：便于在 revoke_flow 顶层兜底日志中快速定位来源
_ERR_PREFIX: str = "[MysqlMigrateUpgradeExtractor]"


class MysqlMigrateUpgradeExtractor(HostExtractor):
    """TenDBHA 迁移升级单据的候选主机 Extractor。

    使用方式：
      extractor = MysqlMigrateUpgradeExtractor()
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
        """处理单条 info，产出一个 :class:`ResourceGroup`（新 master + 新 slave + 只读新从库）。

        :param info: 已校验为 dict 的单条 info（含 ``new_master`` / ``new_slave`` / ``ro_slaves`` / ``cluster_ids``）
        :param info_idx: info 索引
        :param bk_biz_id: 业务 id
        :return: ``[ResourceGroup]``；每条 info 固定产出 1 组
        边界：参见模块 docstring
        """
        ro_slaves: List[Dict[str, Any]] = info.get("ro_slaves") or []
        if not isinstance(ro_slaves, list):
            raise NormalTenDBFlowException(
                message="{} infos[{}].ro_slaves is not list: {!r}".format(_ERR_PREFIX, info_idx, ro_slaves)
            )

        # 新机清单：首项为新 master，其余均为 slave 角色；只读取新机字段，不触碰 old_*
        new_hosts: List[Dict[str, Any]] = [info.get("new_master"), info.get("new_slave")] + [
            ro_slave.get("new_ro_slave") for ro_slave in ro_slaves
        ]
        for field_name, host in zip(["new_master", "new_slave"] + ["new_ro_slave"] * len(ro_slaves), new_hosts):
            validate_host_dict(host=host, err_prefix=_ERR_PREFIX, info_idx=info_idx, field_name=field_name)

        # 反查 DBM 元数据：新机与关联集群存量实例共用同一组存储端口
        meta: Dict[str, Any] = load_tendbha_cluster_meta(
            cluster_ids=info.get("cluster_ids"), err_prefix=_ERR_PREFIX, info_idx=info_idx
        )
        expected_ports: Tuple[int, ...] = meta["storage_expected_ports"]

        units: Tuple[RevokeUnit, ...] = tuple(
            RevokeUnit(
                ip=str(host["ip"]),
                bk_host_id=int(host["bk_host_id"]),
                bk_cloud_id=int(host.get("bk_cloud_id", 0)),
                bk_biz_id=bk_biz_id,
                # 第一台为新 master，其余（新 slave / 只读新从库）均为 backend_slave
                role=InstanceRole.BACKEND_MASTER.value if idx == 0 else InstanceRole.BACKEND_SLAVE.value,
                expected_ports=expected_ports,
                cluster_type=ClusterType.TenDBHA.value,
            )
            for idx, host in enumerate(new_hosts)
        )
        return [
            ResourceGroup(
                group_id="info_{}".format(info_idx),
                units=units,
                cluster_domains=meta["cluster_domains"],
                clb_regions=meta["clb_regions"],
                access_layer_proxies=meta["access_layer_proxies"],
            )
        ]
