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
from pipeline.component_framework.component import Component

from backend.components import DRSApi
from backend.flow.consts import CHECKSUM_DB, CHECKSUM_MARKER_DB_TBL, CHECKSUM_SKIP_REASON_MAP, CHECKSUM_TABlE_PREFIX
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("flow")

# checksum-go 结果表的结束标记行 db/tbl；checksum-rs 结束标记为 CHECKSUM_MARKER_DB_TBL
GO_DEMAND_END_MARKER = "_dba_fake_demand_end"


class MySQLCheckSumTicketResultCheck(BaseService):
    """
    检查每个实例的checksum结果

    结果表为 infodba_schema.checksum_{auto_checksum_ticket_id}，兼容两种 checksum 版本：
    1. checksum-go：结束标记 db=tbl='_dba_fake_demand_end'，不一致判断 this_crc != master_crc
    2. checksum-rs：结束标记 db=tbl='_dbm_checksum_marker'，结果表只写不一致 chunk、跳过表和 marker：
       - 不一致：this_crc <> master_crc or this_cnt <> master_cnt
       - 跳过表：this_cnt < 0（-1 ~ -5 表示跳过原因），按不一致处理
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        checksum_pairs = kwargs["checksum_pairs"]
        checksum_success = True
        self.log_info(_("传入参数:{}").format(kwargs))
        trans_data = data.get_one_of_inputs("trans_data")
        logger.info("set kwargs info")

        # 结果表按 checksum 子单据 id 命名，两种版本一致
        table_name = f"{CHECKSUM_DB}.{CHECKSUM_TABlE_PREFIX}{trans_data.auto_checksum_ticket_id}"
        bk_cloud_id = kwargs["bk_cloud_id"]

        # 结束标记同时兼容 go/rs：
        # - checksum-go: db=tbl='_dba_fake_demand_end'
        # - checksum-rs: db=tbl='_dbm_checksum_marker'
        checksum_progress_sql = (
            f"select db, tbl from {table_name} where"
            f" (db='{GO_DEMAND_END_MARKER}' and tbl='{GO_DEMAND_END_MARKER}')"
            f" or (db='{CHECKSUM_MARKER_DB_TBL}' and tbl='{CHECKSUM_MARKER_DB_TBL}')"
            " order by ts desc limit 1;"
        )
        self.log_info(checksum_progress_sql)

        for checksum_pair in checksum_pairs:
            self.log_info(f"==== {checksum_pair['master']} -> {checksum_pair['slave']} ====")
            slave_address = checksum_pair["slave"]

            # 1. 先检查执行结束没有，同时通过标记行识别 checksum 版本
            cmd_results = self._exec_sql(slave_address, [checksum_progress_sql], bk_cloud_id)
            if cmd_results is None:
                checksum_success = False
                continue

            table_data = cmd_results[0]["table_data"]
            if len(table_data) != 1:
                self.log_info(_("校验checksum失败: 没有结束标志"))
                checksum_success = False
                continue

            marker = (table_data[0]["db"], table_data[0]["tbl"])
            if marker == (GO_DEMAND_END_MARKER, GO_DEMAND_END_MARKER):
                self.log_info("Mark checksum ends(checksum-go). ")
                ok = self._check_go_result(slave_address, table_name, bk_cloud_id)
            elif marker == (CHECKSUM_MARKER_DB_TBL, CHECKSUM_MARKER_DB_TBL):
                self.log_info("Mark checksum ends(checksum-rs). ")
                ok = self._check_rs_result(slave_address, table_name, bk_cloud_id)
            else:
                self.log_info(_("校验checksum失败: 未知的结束标志 {}").format(marker))
                checksum_success = False
                continue

            if not ok:
                checksum_success = False

        return checksum_success

    def _exec_sql(self, address, cmds, bk_cloud_id):
        """执行 DRS SQL，失败返回 None"""
        res = DRSApi.rpc(
            {
                "addresses": [address],
                "cmds": cmds,
                "force": False,
                "bk_cloud_id": bk_cloud_id,
            }
        )
        if res[0]["error_msg"]:
            self.log_info("execute checksum sql error {}".format(res[0]["error_msg"]))
            return None
        for cmd_result in res[0]["cmd_results"]:
            if cmd_result.get("error_msg"):
                self.log_info("execute checksum sql error {}".format(cmd_result["error_msg"]))
                return None
        return res[0]["cmd_results"]

    def _check_go_result(self, address, table_name, bk_cloud_id) -> bool:
        """checksum-go 结果检查：this_crc != master_crc 视为不一致"""
        checksum_sql = (
            f"select db,tbl,concat(db,'.',tbl) as db_table,this_crc,master_crc from {table_name}"
            f" where this_crc!=master_crc;"
        )
        self.log_info(checksum_sql)
        cmd_results = self._exec_sql(address, [checksum_sql], bk_cloud_id)
        if cmd_results is None:
            return False

        fail_tables = cmd_results[0]["table_data"]
        if not fail_tables:
            self.log_info("Checksum consistent !!!")
            return True

        for fail_table in fail_tables:
            self.log_info(
                f"table: {fail_table['db_table']}  "
                f"this_crc: {fail_table['this_crc']}  master_crc: {fail_table['master_crc']}"
            )
        return False

    def _check_rs_result(self, address, table_name, bk_cloud_id) -> bool:
        """checksum-rs 结果检查：不一致 chunk 和跳过表都算校验不通过"""
        # 仅 checksum-rs 有意义：跳过表会写 this_cnt < 0（-1 ~ -5 表示跳过原因）
        diff_sql = (
            f"select db, tbl, count(distinct chunk) as diff_cnt from {table_name}"
            " where (this_crc <> master_crc or this_cnt <> master_cnt) and this_cnt >= 0"
            " group by db, tbl;"
        )
        skip_sql = f"select distinct db, tbl, this_cnt as skip_code from {table_name}" " where this_cnt < 0;"
        self.log_info(diff_sql)
        self.log_info(skip_sql)
        cmd_results = self._exec_sql(address, [diff_sql, skip_sql], bk_cloud_id)
        if cmd_results is None:
            return False

        diff_rows = cmd_results[0]["table_data"]
        skip_rows = cmd_results[1]["table_data"]
        if not diff_rows and not skip_rows:
            self.log_info("Checksum consistent !!!")
            return True

        diff_details = self._format_diff_rows(diff_rows)
        skip_details = self._format_skip_rows(skip_rows)
        msg = "Checksum inconsistent !!!"
        if diff_details:
            msg += f"; inconsistent tables: {diff_details}"
        if skip_details:
            msg += f"; skipped tables: {skip_details}"
        self.log_info(msg)
        return False

    @staticmethod
    def _format_diff_rows(diff_rows):
        return ", ".join(f"{row['db']}.{row['tbl']}({row['diff_cnt']} chunks)" for row in diff_rows)

    @staticmethod
    def _format_skip_rows(skip_rows):
        """仅 checksum-rs 有意义：把负值 this_cnt 解析成跳过原因"""
        details = []
        for row in skip_rows:
            code = int(row["skip_code"])
            reason = CHECKSUM_SKIP_REASON_MAP.get(code, _("未知原因({})").format(code))
            details.append(f"{row['db']}.{row['tbl']}({reason})")
        return ", ".join(details)


class MySQLCheckSumTicketResultComponent(Component):
    name = __name__
    code = "mysql_checksum_ticket_result_check"
    bound_service = MySQLCheckSumTicketResultCheck
    node_name = str(_("检查checksum结果是否一致"))
