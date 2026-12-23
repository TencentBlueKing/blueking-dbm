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
from dataclasses import asdict

from django.utils.translation import gettext as _

from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.plugins.components.collections.mysql.dts.migrate.poll_catchup import MysqlDtsPollCatchupComponent
from backend.flow.plugins.components.collections.mysql.mysql_checksum_ticket import MySQLCheckSumTicketComponent
from backend.flow.plugins.components.collections.mysql.mysql_checksum_ticket_result_get import (
    MySQLCheckSumTicketResultComponent,
)
from backend.flow.plugins.components.collections.mysql.mysql_checksum_ticket_status import (
    MySQLCheckSumTicketProbeComponent,
)
from backend.flow.utils.mysql.dts.checksum_helper import build_dts_checksum_ticket_info
from backend.flow.utils.mysql.dts.constants import (
    MYSQL_DTS_CATCHUP_MAX_FAIL_STREAK,
    MYSQL_DTS_CATCHUP_POLL_INTERVAL,
    MYSQL_DTS_CATCHUP_REQUIRED_CONSECUTIVE,
)
from backend.flow.utils.mysql.dts.context import MysqlDtsChecksumSubflowInput
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskSpec
from backend.flow.utils.mysql.mysql_act_dataclass import MysqlCheckSumKwargs


def build_dts_checksum_subflow(
    *,
    inp: MysqlDtsChecksumSubflowInput,
    checksum_info: dict,
    result_check_act: dict,
    task_name: str = "",
    need_catchup_before_result: bool = False,
) -> SubBuilder:
    """通用 DTS 关联校验子流程骨架：创单 → 探针 → 可选等待追平 → 可插拔结果检查。

    供 TenDBHA（MYSQL_DTS_CHECKSUM）与 TenDBCluster（SYNC_TO_SPIDER_CHECKSUM）等场景复用，
    后续新增迁移类型只需组装 checksum_info 与 result_check_act 即可接入。
    """
    sub = SubBuilder(
        root_id=inp.root_id,
        data={
            "bk_biz_id": inp.bk_biz_id,
            "uid": inp.ticket_id,
            "ticket_id": inp.ticket_id,
            "creator": inp.creator,
            "created_by": inp.creator,
            "root_id": inp.root_id,
            "dts_mode": True,
        },
    )
    sub.add_act(
        act_name=MySQLCheckSumTicketComponent.node_name,
        act_component_code=MySQLCheckSumTicketComponent.code,
        kwargs=asdict(
            MysqlCheckSumKwargs(
                uid=inp.ticket_id,
                bk_biz_id=inp.bk_biz_id,
                created_by=inp.creator,
                checksum_info=checksum_info,
                dts_master_addr=inp.master_addr,
                dts_task_name=inp.task_name,
                dts_source_name_list=inp.source_name_list,
            )
        ),
    )
    sub.add_act(
        act_name=MySQLCheckSumTicketProbeComponent.node_name,
        act_component_code=MySQLCheckSumTicketProbeComponent.code,
        kwargs={},
    )
    if need_catchup_before_result:
        sub.add_act(
            act_name=_("轮询等待 DTS 追平"),
            act_component_code=MysqlDtsPollCatchupComponent.code,
            kwargs={
                "master_addr": inp.master_addr,
                "bk_cloud_id": inp.bk_cloud_id,
                "task_name": inp.task_name or task_name,
                "source_name_list": inp.source_name_list,
                "poll_interval": MYSQL_DTS_CATCHUP_POLL_INTERVAL,
                "required_consecutive": MYSQL_DTS_CATCHUP_REQUIRED_CONSECUTIVE,
                "max_fail_streak": MYSQL_DTS_CATCHUP_MAX_FAIL_STREAK,
            },
        )
    sub.add_act(**result_check_act)
    return sub


def mysql_dts_checksum_subflow(
    *,
    inp: MysqlDtsChecksumSubflowInput,
    task_spec: DtsTaskSpec,
    need_catchup_before_result: bool = False,
) -> SubBuilder:
    """追平后关联 MYSQL_DTS_CHECKSUM：源=master、目标=slave，dts_mode 跳过主从硬检查。"""
    checksum_info = build_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=inp.bk_biz_id)
    info0 = checksum_info["details"]["infos"][0]
    src_cluster = Cluster.objects.get(id=info0["cluster_id"])
    result_check_act = {
        "act_name": MySQLCheckSumTicketResultComponent.node_name,
        "act_component_code": MySQLCheckSumTicketResultComponent.code,
        "kwargs": {
            "bk_cloud_id": src_cluster.bk_cloud_id,
            "checksum_pairs": [
                {
                    "master": f"{info0['master']['ip']}{IP_PORT_DIVIDER}{info0['master']['port']}",
                    "slave": f"{info0['slaves'][0]['ip']}{IP_PORT_DIVIDER}{info0['slaves'][0]['port']}",
                }
            ],
            "cluster_id": src_cluster.id,
        },
    }
    return build_dts_checksum_subflow(
        inp=inp,
        checksum_info=checksum_info,
        result_check_act=result_check_act,
        task_name=task_spec.task_name,
        need_catchup_before_result=need_catchup_before_result,
    )
