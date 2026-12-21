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
from backend.flow.consts import CHECKSUM_SKIP_REASON_MAP, INFODBA_SCHEMA
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.ticket.builders.common.constants import MYSQL_CHECKSUM_TABLE


class VerifyChecksumService(BaseService):
    """
    定义检测实例checksum结果的活动节点
    检测checksum结果的规则:
    1: 这里的规则只检验例行checksum结果，对手动checksum结果不做校验
    2: 如果最近14天内在checksum/checksum_history表没有记录，则认为这对主从长时间没有checksum，报出异常
    3: 优先检测checksum结果，checksum结果目前是保留一个轮次的检测结果，下一个轮次会清空
    4: checksum表有可能为空的情况，如果为则再判断checksum_history表的不一致的情况
    5: checksum_history表一开始是不存在的，故先判断实例是否存在，以免影响结果输出
    """

    def _execute(self, data, parent_data):

        allow_diff_cnt = 0

        kwargs = data.get_one_of_inputs("kwargs")
        skip_if_no_records = bool(kwargs.get("skip_if_no_records", False))

        checksum_instance_tuples = kwargs["checksum_instance_tuples"]
        error_message_list = []

        for t in checksum_instance_tuples:
            master_ip = t["master"].split(":")[0]
            master_port = t["master"].split(":")[1]
            slave_address = t["slave"]
            is_exist_checksum_history = True
            checksum_history_cnt = checksum_history_diff_cnt = 0
            checksum_history_diff_rows = []
            checksum_history_skip_rows = []

            # 判断checksum_history表是否存在
            is_table_cmd = (
                f"select count(0) as t from information_schema.tables "
                f"where TABLE_SCHEMA = '{INFODBA_SCHEMA}' "
                f"and TABLE_NAME = '{MYSQL_CHECKSUM_TABLE}' ;"
            )

            res = DRSApi.rpc(
                {
                    "addresses": [slave_address],
                    "cmds": [is_table_cmd],
                    "force": False,
                    "bk_cloud_id": kwargs["bk_cloud_id"],
                }
            )
            if res[0]["error_msg"]:
                if skip_if_no_records:
                    self.log_info(_("节点 [{}] 跳过例行 checksum（DRS 失败）: {}").format(slave_address, res[0]["error_msg"]))
                    continue
                error_message_list.append(f"This node [{slave_address}] verify checksum failed: {res[0]['error_msg']}")
                continue

            if int(res[0]["cmd_results"][0]["table_data"][0]["t"]) == 0:
                is_exist_checksum_history = False

            check_cmds = [
                (
                    f"select count(0) as cnt from {INFODBA_SCHEMA}.checksum"
                    f" where ts > date_sub(now(), interval 14 day)"
                    f" and ((master_ip = '{master_ip}' and master_port = {master_port}) or"
                    f" master_ip = '0.0.0.0')"
                ),
                (
                    f"select db, tbl, count(distinct chunk) as diff_cnt from {INFODBA_SCHEMA}.checksum"
                    " where (this_crc <> master_crc or this_cnt <> master_cnt) and this_cnt >= 0"
                    " and ts > date_sub(now(), interval 14 day)"
                    f" and master_ip = '{master_ip}' and master_port = {master_port}"
                    " group by db, tbl order by db, tbl"
                ),
                # 仅 checksum-rs 有意义：跳过表会写 this_cnt < 0（-1 ~ -5 表示跳过原因），
                # checksum-go 不写负值；这类表没真正校验，按不一致处理
                (
                    f"select distinct db, tbl, this_cnt as skip_code from {INFODBA_SCHEMA}.checksum"
                    " where ts > date_sub(now(), interval 14 day)"
                    f" and master_ip = '{master_ip}' and master_port = {master_port}"
                    " and this_cnt < 0"
                ),
            ]
            if is_exist_checksum_history:
                check_cmds.append(
                    (
                        f"select count(0) as cnt from {INFODBA_SCHEMA}.{MYSQL_CHECKSUM_TABLE}"
                        f" where ts > date_sub(now(), interval 14 day)"
                        f" and ((master_ip = '{master_ip}' and master_port = {master_port}) or"
                        f" master_ip = '0.0.0.0')"
                    )
                )
                check_cmds.append(
                    (
                        f"select db, tbl, count(distinct chunk) as diff_cnt from {INFODBA_SCHEMA}.{MYSQL_CHECKSUM_TABLE}"
                        " where (this_crc <> master_crc or this_cnt <> master_cnt) and this_cnt >= 0"
                        " and ts > date_sub(now(), interval 14 day)"
                        f" and master_ip = '{master_ip}' and master_port = {master_port}"
                        " group by db, tbl order by db, tbl"
                    )
                )
                # 仅 checksum-rs 有意义：从归档表解析跳过表及原因
                check_cmds.append(
                    (
                        f"select distinct db, tbl, this_cnt as skip_code from {INFODBA_SCHEMA}.{MYSQL_CHECKSUM_TABLE}"
                        " where ts > date_sub(now(), interval 14 day)"
                        f" and master_ip = '{master_ip}' and master_port = {master_port}"
                        " and this_cnt < 0"
                    )
                )

            res = DRSApi.rpc(
                {
                    "addresses": [slave_address],
                    "cmds": check_cmds,
                    "force": False,
                    "bk_cloud_id": kwargs["bk_cloud_id"],
                }
            )

            if res[0]["error_msg"]:
                if skip_if_no_records:
                    self.log_info(_("节点 [{}] 跳过例行 checksum（DRS 失败）: {}").format(slave_address, res[0]["error_msg"]))
                    continue
                error_message_list.append(f"This node [{slave_address}] verify checksum failed: {res[0]['error_msg']}")
                continue

            for cmd_result in res[0]["cmd_results"]:
                if cmd_result.get("error_msg"):
                    if skip_if_no_records:
                        self.log_info(
                            _("节点 [{}] 跳过例行 checksum（SQL 失败）: {}").format(slave_address, cmd_result["error_msg"])
                        )
                        break
                    error_message_list.append(
                        f"This node [{slave_address}] verify checksum failed: {cmd_result['error_msg']}"
                    )
                    break
            else:
                checksum_cnt = int(res[0]["cmd_results"][0]["table_data"][0]["cnt"])
                checksum_diff_rows = res[0]["cmd_results"][1]["table_data"]
                # 仅 checksum-rs 有跳过表；checksum-go 这里为空
                checksum_skip_rows = res[0]["cmd_results"][2]["table_data"]
                if is_exist_checksum_history:
                    checksum_history_cnt = int(res[0]["cmd_results"][3]["table_data"][0]["cnt"])
                    checksum_history_diff_rows = res[0]["cmd_results"][4]["table_data"]
                    checksum_history_skip_rows = res[0]["cmd_results"][5]["table_data"]

                checksum_diff_cnt = self._calc_diff_cnt(checksum_diff_rows, checksum_skip_rows)
                checksum_history_diff_cnt = self._calc_diff_cnt(checksum_history_diff_rows, checksum_history_skip_rows)

                if checksum_cnt == 0 and checksum_history_cnt == 0:
                    if skip_if_no_records:
                        self.log_info(_("节点 [{}] 无近 14 天例行 checksum 记录，跳过").format(slave_address))
                        continue
                    error_message_list.append(
                        f"This node [{slave_address}] has not queried the verification records of the last 14 days"
                    )
                elif checksum_diff_cnt > allow_diff_cnt or (
                    checksum_cnt == 0 and checksum_history_diff_cnt > allow_diff_cnt
                ):
                    diff_rows = checksum_diff_rows if checksum_cnt > 0 else checksum_history_diff_rows
                    # 仅 checksum-rs 可能有跳过表记录，checksum-go 为空
                    skip_rows = checksum_skip_rows if checksum_cnt > 0 else checksum_history_skip_rows
                    msg = f"This node [{slave_address}] has diff chuck in the last 14 days"
                    diff_details = self._format_diff_rows(diff_rows)
                    if diff_details:
                        msg += f"; inconsistent tables: {diff_details}"
                    skip_details = self._format_skip_rows(skip_rows)
                    if skip_details:
                        msg += f"; skipped tables: {skip_details}"
                    error_message_list.append(msg)
                else:
                    self.log_info(f"The node [{slave_address}] passed the checkpoint [verify-checksum] !")

        if error_message_list:
            for error in error_message_list:
                self.log_error(error)
            return False

        return True

    @staticmethod
    def _calc_diff_cnt(diff_rows, skip_rows):
        skip_tables = {(row["db"], row["tbl"]) for row in skip_rows}
        return sum(int(row["diff_cnt"]) for row in diff_rows) + len(skip_tables)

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


class VerifyChecksumComponent(Component):
    name = __name__
    code = "verify_checksum"
    bound_service = VerifyChecksumService
