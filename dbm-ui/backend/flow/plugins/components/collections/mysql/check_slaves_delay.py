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
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import DRSApi
from backend.flow.consts import INFODBA_SCHEMA
from backend.flow.plugins.components.collections.common.base_service import BaseService

MAX_HEARTBEAT_AGE_SEC = 600
HEARTBEAT_SQL = (
    "SELECT delay_sec, min(timestampdiff(SECOND, master_time, now())) beat_sec "
    f"FROM {INFODBA_SCHEMA}.master_slave_heartbeat "
    "WHERE slave_server_id = @@server_id and slave_server_id != master_server_id"
)


class CheckSlavesDelayService(BaseService):
    """检查从库复制状态与主从心跳表延迟。"""

    def _query_first_row(self, rpc_fn, slave_addr: str, bk_cloud_id: int, cmd: str, empty_msg: str):
        """通过 DRS 执行单条查询并返回首行；出错或空结果时打日志并返回 None。"""
        res = rpc_fn({"addresses": [slave_addr], "cmds": [cmd], "force": False, "bk_cloud_id": bk_cloud_id})
        if res[0]["error_msg"]:
            self.log_error(f"[{slave_addr}] execute sql error {res[0]['error_msg']}")
            return None
        rows = res[0]["cmd_results"][0]["table_data"]
        if not rows:
            self.log_error(empty_msg)
            return None
        return rows[0]

    def _check_slave_status(self, slave_addr: str, bk_cloud_id: int, allow_delay_sec: int) -> bool:
        """校验 SHOW SLAVE STATUS 的 IO/SQL 线程状态与复制延迟。"""
        slave_info = self._query_first_row(
            DRSApi.rpc_mysql_replica_compat,
            slave_addr,
            bk_cloud_id,
            "show slave status",
            f"[{slave_addr}] show slave status is empty",
        )
        if not slave_info:
            return False

        slave_delay = (
            int(slave_info["Seconds_Behind_Master"]) if slave_info["Seconds_Behind_Master"] is not None else 0
        )
        io_running = slave_info["Slave_IO_Running"]
        sql_running = slave_info["Slave_SQL_Running"]
        if io_running != "Yes" or sql_running != "Yes" or slave_delay > allow_delay_sec:
            self.log_error(
                _(
                    "[{}] Slave_IO_Running({})!=Yes or Slave_SQL_Running({})!=Yes or Seconds_Behind_Master({})>{}s,"
                    "请确定slave复制链路正常且延迟不能超过{}s。"
                ).format(slave_addr, io_running, sql_running, slave_delay, allow_delay_sec, allow_delay_sec)
            )
            return False
        return True

    def _check_heartbeat(self, slave_addr: str, bk_cloud_id: int, allow_delay_sec: int) -> bool:
        """校验 master_slave_heartbeat 心跳表的新鲜度与真实延迟。"""
        empty_msg = _("[{}] 查询心跳表 master_slave_heartbeat 结果为空，请检查主从心跳是否正常写入及 server_id 配置").format(slave_addr)
        row = self._query_first_row(DRSApi.rpc, slave_addr, bk_cloud_id, HEARTBEAT_SQL, empty_msg)
        if not row:
            return False
        # SQL 含聚合函数 min(...) 且无 GROUP BY，无匹配行时 MySQL 仍返回 1 行全 None，必须额外判空
        if row["delay_sec"] is None or row["beat_sec"] is None:
            self.log_error(empty_msg)
            return False

        beat_sec = int(row["beat_sec"])
        if beat_sec > MAX_HEARTBEAT_AGE_SEC:
            self.log_error(_("[{}] 心跳表最近10分钟都没更新,请检查下 ~").format(slave_addr))
            return False

        real_delay_sec = int(row["delay_sec"])
        if real_delay_sec > allow_delay_sec:
            self.log_error(
                _("[{}] 心跳表记录的主从库延迟({})超过{}s,请确认从库复制链路正常且延迟不能超过{}s").format(
                    slave_addr, real_delay_sec, allow_delay_sec, allow_delay_sec
                )
            )
            return False
        return True

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        self.log_info(_("传入参数:{}").format(kwargs))
        bk_cloud_id = kwargs["bk_cloud_id"]
        allow_delay_sec = kwargs["allow_delay_sec"]
        all_ok = True
        for slave_addr in kwargs["slave_addr_tuples"]:
            self.log_info(_("[{}] 检查从库延迟").format(slave_addr))
            if not self._check_slave_status(slave_addr, bk_cloud_id, allow_delay_sec):
                all_ok = False
                continue
            if not self._check_heartbeat(slave_addr, bk_cloud_id, allow_delay_sec):
                all_ok = False
        return all_ok


class CheckSlavesDelayComponent(Component):
    name = __name__
    code = "check_slaves_delay"
    bound_service = CheckSlavesDelayService
