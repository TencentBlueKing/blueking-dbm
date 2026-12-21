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
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.utils.translation import gettext as _

from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.models import Cluster
from backend.flow.utils.mysql.dts.checksum_helper import scope_to_checksum_patterns
from backend.flow.utils.mysql.dts.migrate_helper import resolve_cluster_target_spider_endpoint
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskSpec
from backend.flow.utils.spider.dts.shard_helper import shard_remote_master
from backend.ticket.constants import TicketType


@dataclass(frozen=True)
class SpiderDtsChecksumTarget:
    """TenDBCluster DTS 数据校验目标元信息，供父单结果检查节点使用。"""

    source_cluster_id: int
    target_bk_cloud_id: int
    target_address: str
    expected_masters: list[str]


def _resolve_single_source_cluster_id(task_spec: DtsTaskSpec) -> int:
    """校验 task_spec.sources 非空且全部属于同一个源集群，返回源集群 ID。"""
    if not task_spec.sources:
        raise ValueError(_("TenDBCluster checksum 组装失败：task_spec 无 sources"))
    cluster_ids = {int(src.cluster_id) for src in task_spec.sources}
    if len(cluster_ids) != 1:
        raise ValueError(_("TenDBCluster checksum 仅支持单源集群展开分片，实际源集群: {}").format(sorted(cluster_ids)))
    return next(iter(cluster_ids))


def resolve_spider_dts_checksum_target(task_spec: DtsTaskSpec) -> SpiderDtsChecksumTarget:
    """解析 TenDBCluster DTS 校验结果检查所需的目标 Spider 与期望分片主库列表。

    目标 Spider 复用 resolve_cluster_target_spider_endpoint，保证与 CreateTask 目标一致，
    并校验该实例确实归属目标集群。
    """
    src_cluster_id = _resolve_single_source_cluster_id(task_spec)
    src_cluster = Cluster.objects.get(id=src_cluster_id)
    dst_cluster = Cluster.objects.get(id=task_spec.target_cluster_id)

    spider_host, spider_port = resolve_cluster_target_spider_endpoint(dst_cluster, task_spec.target_spider)
    if not dst_cluster.proxyinstance_set.filter(machine__ip=spider_host, port=spider_port).exists():
        raise ValueError(_("目标集群 {} 上未找到 Spider 实例 {}:{}").format(dst_cluster.id, spider_host, spider_port))

    expected_masters: list[str] = []
    seen: set[str] = set()
    for src in task_spec.sources:
        if src.shard_index is None:
            raise ValueError(_("source {} 缺少分片号 shard_index，无法解析期望分片主库").format(src.source_name))
        master_ins = shard_remote_master(src_cluster, src.shard_index)
        addr = f"{master_ins.machine.ip}{IP_PORT_DIVIDER}{master_ins.port}"
        if addr not in seen:
            seen.add(addr)
            expected_masters.append(addr)

    return SpiderDtsChecksumTarget(
        source_cluster_id=src_cluster.id,
        target_bk_cloud_id=int(dst_cluster.bk_cloud_id),
        target_address=f"{spider_host}{IP_PORT_DIVIDER}{spider_port}",
        expected_masters=expected_masters,
    )


def build_spider_dts_checksum_ticket_info(*, task_spec: DtsTaskSpec, bk_biz_id: int) -> dict[str, Any]:
    """组装 SYNC_TO_SPIDER_CHECKSUM 关联单据详情（仅传源端对象，不传 target_address）。

    DtsMode 下 dbactuator/mysql-table-checksum 不连接也不读取 Slaves，目标 Spider 仅用于
    父单 SpiderDtsChecksumResultComponent 回查结果表。
    """
    src_cluster_id = _resolve_single_source_cluster_id(task_spec)
    meta_schema = (task_spec.dts_task_config.meta_schema or "").strip() if task_spec.dts_task_config else ""
    db_patterns, ignore_dbs, table_patterns, ignore_tables = scope_to_checksum_patterns(
        task_spec.sources[0].sync_scope, meta_schema=meta_schema
    )
    return {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.SYNC_TO_SPIDER_CHECKSUM,
        "remark": _("TenDBCluster DTS 迁移自动生成数据校验单据"),
        "details": {
            "runtime_hour": 48,
            "need_manual_confirm": False,
            "infos": [
                {
                    "source_cluster_id": src_cluster_id,
                    "db_patterns": db_patterns,
                    "ignore_dbs": ignore_dbs,
                    "table_patterns": table_patterns or ["*"],
                    "ignore_tables": ignore_tables,
                }
            ],
        },
    }
