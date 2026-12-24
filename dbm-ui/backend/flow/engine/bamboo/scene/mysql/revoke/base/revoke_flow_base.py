# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

MySQL / Spider 系单据主机退回公共基类。

模块职责：
  - 承载 MySQL / Spider 系（HA / Single / MigrateCluster / TenDBCluster 等）单据 TERMINATED 后的主机退回编排：
      · 顶层 try/except 兜底，避免阻塞 RECYCLE_APPLY_HOST 主单据
      · Extractor 提取资源组列表，每组构造一个子流程，顶层 pipeline 并行执行
  - 各单据类型平级继承本基类，覆盖 ``EXTRACTOR_CLASS`` + ``_LOG_PREFIX`` 两个类属性即可接入

接入注意：
  - 子类之间不要互相继承（如继承 ``MysqlHaApplyRevokeFlow``）：旧实现靠 ``revoke_flow.__qualname__``
    推断类名，子类不覆盖 ``revoke_flow`` 时会反射出父类实例，拿到错误的 ``EXTRACTOR_CLASS`` → TypeError。
    现已改为装饰器显式挂载 ``revoke_flow_class``，但平级继承的约定仍需保持
  - 本基类不是抽象类，未覆盖 ``EXTRACTOR_CLASS`` 时首次 revoke 会抛 ``TypeError``

模块边界：
  - ticket_data 缺 ``uid`` / ``bk_biz_id`` / ``ticket_type`` → ``KeyError``，由 ``revoke_flow`` 顶层兜底
  - Extractor 返回空列表 → 抛 Exception "单据获取不到对应的申请资源组"
  - 任何未处理异常 → 以 ``[{_LOG_PREFIX}][{root_id}]`` 前缀封装后抛出，便于按子类前缀检索日志
"""
import logging
import traceback
from typing import Any, Dict, List, Type

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_services.ipchooser.constants import BkOsTypeCode
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.mysql.common.exceptions import NormalTenDBFlowException
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup
from backend.flow.engine.bamboo.scene.mysql.revoke.base.resource_group_revoke_subflow import build_group_revoke_subflow
from backend.flow.engine.bamboo.scene.mysql.revoke.base.trans_data import RevokeTransData
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors.base import HostExtractor
from backend.flow.engine.revoke.base import RevokeFlowBase

logger = logging.getLogger("flow")


class MysqlRevokeFlowBase(RevokeFlowBase):
    """
    MySQL / Spider 系单据主机退回公共基类（模块职责见文件头 docstring）。
    """

    #: Extractor 类：子类必须覆盖以绑定对应单据类型的候选资源组提取逻辑
    EXTRACTOR_CLASS: Type[HostExtractor] = None

    #: 日志前缀：子类覆盖以在日志中区分单据类型（HA / Single / MigrateCluster / TenDBCluster）
    _LOG_PREFIX: str = "MysqlRevokeFlowBase"

    def revoke_flow(self) -> None:
        """执行 revoke 主链路：Extractor → 每组编排「4 段合并子流程」→ 并行运行。

        :return: None
        边界：
          - 顶层任何异常均在此处兜底：以 ``[{_LOG_PREFIX}][{root_id}]`` 前缀封装后 re-raise，
            避免阻塞 RECYCLE_APPLY_HOST 主单据
        """
        try:
            self._do_revoke_flow()
        except Exception as err:
            raise Exception(
                "[{}][{}] revoke_flow unexpected error: {}\n{}".format(
                    self._LOG_PREFIX, self.root_id, err, traceback.format_exc(limit=5)
                )
            )

    def _do_revoke_flow(self) -> None:
        """真正执行 revoke 编排。异常由顶层 revoke_flow 兜底捕获。

        :return: None
        边界：
          - Extractor 返回空列表 → 抛 Exception "单据获取不到对应的申请资源组"
          - ticket_data 缺 ``uid`` / ``bk_biz_id`` / ``ticket_type`` → KeyError
        """
        if not isinstance(self.data, dict):
            raise NormalTenDBFlowException(message="ticket_data is not dict: type={}".format(type(self.data).__name__))

        ticket_id: int = int(self.data["uid"])
        bk_biz_id: int = int(self.data["bk_biz_id"])

        # ---- 1. Extractor 提取候选资源组 ----
        groups: List[ResourceGroup] = self.EXTRACTOR_CLASS().extract(self.data)
        if not groups:
            raise Exception(_("单据获取不到对应的申请资源组"))

        # ---- 2. 顶层 pipeline 并行编排每组的合并子流程 ----
        #
        # global_data 各字段作用（取值全部来自 self.data，即原单据的 ticket_data）：
        #   - ``uid``：单据 ID，bamboo 要求的字段，写 FlowTree.uid / FlowNode.uid 用
        #   - ``bk_biz_id``：业务 ID，写 FlowTree 用；子流程内清理 Service 也读它
        #   - ``ticket_type``：单据类型，写 FlowTree 用
        #   - ``created_by``：单据创建人，写 FlowTree 用（缺失时为 None）
        #   - ``db_type``：清机时据此选清机脚本和执行账号，固定传 MySQL 即可
        #     （MySQL / TenDBCluster 的脚本和账号实际相同）
        #   - ``os_type``：清机时据此选脚本类型，固定传 Linux
        # 以上字段缺 ``uid`` / ``bk_biz_id`` / ``ticket_type`` / ``created_by`` 时 run_pipeline 会报错
        #
        # 执行步骤：
        #   1) Extractor 提取候选资源组（步骤 1）
        #   2) 每组构造一个 4 段串行子流程（见 build_group_revoke_subflow）：
        #      进程扫描 → 组级判定 → 元数据清理 → 机器脚本清理
        #   3) 各组子流程通过 add_parallel_sub_pipeline 并行执行
        #   4) run_pipeline 启动流程
        global_data: Dict[str, Any] = {
            "uid": ticket_id,
            "bk_biz_id": bk_biz_id,
            "ticket_type": self.data["ticket_type"],
            "created_by": self.data.get("created_by"),
            "db_type": DBType.MySQL.value,
            "os_type": BkOsTypeCode.LINUX.value,
        }
        # 说明：清理 Service 会往 trans_data.recycle_hosts 累计结果，它已有默认值 []，无需在这里声明
        top_pipeline = Builder(root_id=self.root_id, data=global_data)

        # 每组构造一个"计算 → 清理"合并子流程；顶层将各组子流程并行执行
        # 合并到同一 SubProcess 是必需的：跨 SubProcess 时 trans_data 无法回写
        group_sub_pipelines: List[Any] = [
            build_group_revoke_subflow(
                root_id=self.root_id,
                ticket_id=ticket_id,
                group=group,
                global_data=global_data,
            )
            for group in groups
        ]

        top_pipeline.add_parallel_sub_pipeline(sub_flow_list=group_sub_pipelines)

        # 关键：显式注入 RevokeTransData 作为 trans_data 初值
        top_pipeline.run_pipeline(init_trans_data_class=RevokeTransData())
