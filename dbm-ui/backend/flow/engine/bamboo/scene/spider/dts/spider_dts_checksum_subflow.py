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
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_checksum_subflow import build_dts_checksum_subflow
from backend.flow.plugins.components.collections.spider.dts.checksum_result import SpiderDtsChecksumResultComponent
from backend.flow.utils.mysql.dts.context import MysqlDtsChecksumSubflowInput
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskSpec
from backend.flow.utils.spider.dts.checksum_helper import (
    build_spider_dts_checksum_ticket_info,
    resolve_spider_dts_checksum_target,
)


def spider_dts_checksum_subflow(
    *,
    inp: MysqlDtsChecksumSubflowInput,
    task_spec: DtsTaskSpec,
    need_catchup_before_result: bool = True,
) -> SubBuilder:
    """TenDBCluster DTS 关联 SYNC_TO_SPIDER_CHECKSUM 校验子流程。

    发起子单仅传源端对象（不传 target_address）；目标 Spider 与全部分片期望主库仅注入父单
    SpiderDtsChecksumResultComponent，复用 build_dts_checksum_subflow 共享 4 节点编排。
    """
    checksum_info = build_spider_dts_checksum_ticket_info(task_spec=task_spec, bk_biz_id=inp.bk_biz_id)
    target = resolve_spider_dts_checksum_target(task_spec)
    result_check_act = {
        "act_name": SpiderDtsChecksumResultComponent.node_name,
        "act_component_code": SpiderDtsChecksumResultComponent.code,
        "kwargs": {
            "bk_cloud_id": target.target_bk_cloud_id,
            "target_address": target.target_address,
            "expected_masters": target.expected_masters,
        },
    }
    return build_dts_checksum_subflow(
        inp=inp,
        checksum_info=checksum_info,
        result_check_act=result_check_act,
        task_name=task_spec.task_name,
        need_catchup_before_result=need_catchup_before_result,
    )
