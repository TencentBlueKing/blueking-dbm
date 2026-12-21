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

import logging
from typing import Any

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import DRSApi
from backend.constants import IP_PORT_DIVIDER
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("flow")

_END_MARKER = "_dba_fake_demand_end"


def _parse_endpoint(addr: str) -> tuple[str, int]:
    """将 'ip:port' 归一化为 (str(ip), int(port))，格式非法时抛出 ValueError。"""
    raw = str(addr or "").strip()
    if IP_PORT_DIVIDER not in raw:
        raise ValueError(_("实例地址格式非法（期望 ip:port），实际: {}").format(addr))
    host, port_str = raw.rsplit(IP_PORT_DIVIDER, 1)
    return host.strip(), int(str(port_str).strip())


def build_dts_checksum_check_sqls(table_name: str) -> list[str]:
    """构造多源汇聚单目标 checksum 结果检查的 2 条查询 SQL。

    SQL 1: 查询所有已落盘结束标记的分片 (master_ip, master_port)；
    SQL 2: 以 NULL 安全比较查询全部存在 crc/cnt 差异的非标记行。
    """
    end_marker_sql = (
        f"SELECT DISTINCT master_ip, master_port FROM {table_name} "
        f"WHERE db='{_END_MARKER}' AND tbl='{_END_MARKER}';"
    )
    diff_sql = (
        f"SELECT master_ip, master_port, db, tbl, concat(db,'.',tbl) AS db_table, "
        f"this_crc, master_crc, this_cnt, master_cnt "
        f"FROM {table_name} "
        f"WHERE (NOT (this_crc <=> master_crc) OR NOT (this_cnt <=> master_cnt)) "
        f"AND NOT (db='{_END_MARKER}' AND tbl='{_END_MARKER}');"
    )
    return [end_marker_sql, diff_sql]


def evaluate_dts_checksum_rpc_result(
    *,
    rpc_result: list[dict[str, Any]],
    expected_masters: list[str],
) -> tuple[bool, list[str]]:
    """评估 DRSApi.rpc 批量返回的校验结果，返回 (是否一致通过, 诊断日志列表)。

    纯函数设计，便于多源汇聚单目标场景复用与单元测试：
    - 同时检查连接层 res[0]['error_msg'] 与每条 SQL 的 cmd_results[i]['error_msg']；
    - 对 master_port 统一转 int 归一化，避免 DRS 返回字符串端口误判缺失分片。
    """
    logs: list[str] = []
    if not expected_masters:
        return False, [_("expected_masters 为空，无法核对分片校验结束标记")]
    if not rpc_result:
        return False, [_("DRS RPC 返回为空")]

    node = rpc_result[0]
    if node.get("error_msg"):
        return False, [_("执行 checksum 结果查询失败: {}").format(node["error_msg"])]

    cmd_results = node.get("cmd_results") or []
    if len(cmd_results) < 2:
        return False, [_("DRS RPC 返回结果条数不足，期望 2 条，实际 {} 条").format(len(cmd_results))]

    for idx, cmd_res in enumerate(cmd_results[:2]):
        if cmd_res.get("error_msg"):
            return False, [_("执行第 {} 条 checksum 查询 SQL 失败: {}").format(idx + 1, cmd_res["error_msg"])]

    expected_set = {_parse_endpoint(addr) for addr in expected_masters}
    finished_rows = cmd_results[0].get("table_data") or []
    finished_set = {
        (str(row.get("master_ip", "")).strip(), int(row.get("master_port")))
        for row in finished_rows
        if row.get("master_ip") is not None and row.get("master_port") is not None
    }
    missing = sorted(expected_set - finished_set)
    if missing:
        missing_str = ", ".join(f"{ip}{IP_PORT_DIVIDER}{port}" for ip, port in missing)
        logs.append(_("校验 checksum 失败，以下分片未同步到结束标记 {}: {}").format(_END_MARKER, missing_str))
        return False, logs

    logs.append(_("全部 {} 个分片均已同步到结束标记 {}").format(len(expected_set), _END_MARKER))

    diff_rows = cmd_results[1].get("table_data") or []
    if diff_rows:
        logs.append(_("校验 checksum 失败，共发现 {} 条不一致记录:").format(len(diff_rows)))
        for row in diff_rows:
            logs.append(
                f"shard={row.get('master_ip')}{IP_PORT_DIVIDER}{row.get('master_port')} "
                f"table={row.get('db_table')} "
                f"this_crc={row.get('this_crc')} master_crc={row.get('master_crc')} "
                f"this_cnt={row.get('this_cnt')} master_cnt={row.get('master_cnt')}"
            )
        return False, logs

    logs.append("Checksum consistent !!!")
    return True, logs


class SpiderDtsChecksumResultCheck(BaseService):
    """多源汇聚单目标（TenDBCluster DTS）校验结果检查。

    与既有 MySQLCheckSumTicketResultComponent 隔离：对目标 Spider 仅发起 1 次 DRSApi.rpc，
    逐分片核对 _dba_fake_demand_end 结束标记与 NULL 安全的 crc/cnt 一致性。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        trans_data = data.get_one_of_inputs("trans_data")
        ticket_id = int(getattr(trans_data, "auto_checksum_ticket_id", 0) or 0)
        if not ticket_id:
            self.log_error(_("未找到 auto_checksum_ticket_id，无法检查校验结果"))
            return False

        target_address = kwargs.get("target_address") or ""
        expected_masters = kwargs.get("expected_masters") or []
        bk_cloud_id = int(kwargs.get("bk_cloud_id", 0))
        table_name = f"infodba_schema.checksum_{ticket_id}"
        cmds = build_dts_checksum_check_sqls(table_name)

        self.log_info(_("检查目标 {} 校验表 {}，期望分片数 {}").format(target_address, table_name, len(expected_masters)))
        for sql in cmds:
            self.log_info(sql)

        rpc_result = DRSApi.rpc(
            {
                "addresses": [target_address],
                "cmds": cmds,
                "force": False,
                "bk_cloud_id": bk_cloud_id,
            }
        )
        ok, logs = evaluate_dts_checksum_rpc_result(
            rpc_result=rpc_result,
            expected_masters=expected_masters,
        )
        for line in logs:
            self.log_info(line) if ok else self.log_error(line)
        return ok


class SpiderDtsChecksumResultComponent(Component):
    name = __name__
    code = "spider_dts_checksum_result_check"
    bound_service = SpiderDtsChecksumResultCheck
    node_name = str(_("检查 TenDBCluster DTS checksum 结果是否一致"))
