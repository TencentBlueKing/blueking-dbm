# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

主机退回资源池 · 一组资源的退回子流程（"进程扫描 → 组级判定 → 条件网关 → 清洗分支"）。

模块职责：
  - 暴露 :func:`build_group_revoke_subflow` 供顶层 revoke_flow 编排"每组一个子流程"
  - 编排结构（前两段在组子流程内串行，清洗两段放在网关的清洗分支里）：
      1) 单 act 下发 :class:`MySQLHostProcessCheckComponent`（多 IP 一次 Job + APPEND 模式），
         产出 ``trans_data.host_process_check`` = ``{ip: <ctx_dict>}``
      2) :class:`ResourceGroupJudgeComponent`：读段 1 + 跑 F1~F4 + G1/G2 + 决策矩阵，
         产出 ``trans_data.group_verdict`` + ``trans_data.group_verdict_decision``；
         同时按组决策把本组机器写入摘要表（退回资源池 / 判定保留 / 未退回且非保留），
         并输出路由变量 ``group_route``（整组退回 = 1）
      3) 条件网关：整组退回进入清洗分支；整组保留走默认分支（空节点）直接结束。
         需人工处理 / 不属本单的组在段 2 就已节点失败，不会走到网关
      4) 清洗分支（嵌套子流程）：
         a) :class:`ResourceGroupCleanupComponent`：按 verdict evidence 精确清元数据；
            不写 trans_data、不写 FlowSummary（职责纯粹化）
         b) :class:`ResourceGroupMachineClearComponent`：GROUP_RECYCLE 契约下先复跑
            F2 全量红线（F2.a~F2.d 按角色路由，与段 2 判定同源同口径；fail-closed，
            命中/无法确认则节点挂起），复检通过后对组内全部机器下发清机脚本
            （不按 F4 筛选：清机脚本为全量幂等清理，"进程没起来但目录已铺"
            的 F4=NO 机器同样需要清理）

设计要点：
  - **段 1 / 段 2 必须在同一 SubProcess**：bamboo SubProcess 之间 ``trans_data`` 无法回写，
    段 1 / 段 2 写入的字段在跨 SubProcess 时读不到；同 SubProcess 内则天然可传
  - **清洗分支是嵌套在组子流程内的 SubProcess**：子流程通过 params 拼接外层 ``trans_data``，
    能读到段 1 / 段 2 写入的字段；它自己的写入只在内层可见，外层不依赖
  - **条件网关的目的**：让 DBA 在流程图上直接看出哪些机器组进入了清洗阶段、哪些没有
  - **静态字段名 + SubProcess 隔离**：每组一个独立 SubProcess，各自持有独立的
    :class:`RevokeTransData` 副本 → 字段用**静态名**（无需 ``__{group_id}`` 后缀）
    组间字段互不干扰，契约清晰、可静态检查
  - **段 1 从"并行 N 台 act"塌陷为"单 act 多 IP"**：BK Job 天然支持多 IP 一次下发，
    节省 N-1 次 Job 实例创建 + 状态轮询开销，pipeline 拓扑更清晰
  - **APPEND 写入模式**（``kwargs["write_op"] = WriteContextOpType.APPEND.value``）：
    段 1 完成后 ``trans_data.host_process_check`` = ``{ip: <ctx>}``；
    段 2 判定 Service 按 IP 索引即可
  - **act 名 / 日志主标识使用组内 IP 列表**（:func:`format_group_ips`）：
    DBA 从 bamboo 引擎控制台可直接看到本 act 处理的机器集合
  - **子流程名使用"组标识 + 集群主域名"**（:func:`format_group_clusters`）：
    表示该组资源分配到了哪些集群；``cluster_domains`` 为空时回退为 IP 列表
  - **不引入 Pause 节点**：需要人工介入的结论由段 2 判定节点主动失败来表达，
    本子流程只做"决定并动手"

模块边界：
  - group.units 为空 -> raise（Extractor 已保证非空，此处兜底）
  - group.group_id 为空 -> raise（Extractor 保证生成 apply_info_{idx}）
  - global_data 缺 bk_biz_id -> raise（顶层 _do_revoke_flow 已保证传入）
  - 段 2 失败（需人工处理 / 不属本单 / 摘要写入异常）：网关及清洗分支不会执行
"""
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from bamboo_engine.builder import SubProcess
from django.utils.translation import gettext as _

from backend.flow.consts import DBA_ROOT_USER, WriteContextOpType
from backend.flow.engine.bamboo.scene.common.builder import Conditions, SubBuilder
from backend.flow.engine.bamboo.scene.mysql.revoke.base.log_utils import format_group_clusters, format_group_ips
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup
from backend.flow.engine.revoke.exception import RevokeFlowBaseException
from backend.flow.plugins.components.collections.mysql.host_process_check import MySQLHostProcessCheckComponent
from backend.flow.plugins.components.collections.mysql.revoke.group_cleanup import (
    ResourceGroupCleanupComponent,
    ResourceGroupMachineClearComponent,
)
from backend.flow.plugins.components.collections.mysql.revoke.group_judge import (
    GROUP_ROUTE_PARAM,
    GROUP_ROUTE_RECYCLE,
    ResourceGroupJudgeComponent,
)

#: MySQL 家族进程白名单：F4 判据的默认扫描目标（覆盖 mysqld / mysql-proxy / mariadbd）
_DEFAULT_PROCESS_WHITELIST: List[str] = ["mysqld", "mysql-proxy", "mariadbd"]


def _build_clean_sub_flow(
    *,
    root_id: str,
    sub_data: Dict[str, Any],
    ticket_id: int,
    group: ResourceGroup,
) -> SubProcess:
    """构建清洗分支子流程（元数据清理 → 机器脚本清理，嵌套在组子流程内）。

    功能说明 / 怎么做：
      - 作为组级判定之后条件网关的清洗分支，仅整组退回（GROUP_RECYCLE）的组会进入；
      - 两个清洗节点的参数与串行执行时的写法保持一致；
      - 嵌套子流程通过 params 拼接外层的 trans_data，能读到进程扫描、组级判定写入的字段。

    :param root_id: bamboo root pipeline id
    :param sub_data: 组子流程的全局数据，原样传给嵌套子流程
    :param ticket_id: 当前 revoke 所属的原单据 id，供段 4 红线复检使用
    :param group: 待处理的 :class:`ResourceGroup`
    :return: :class:`SubProcess` 清洗子流程，交给 :meth:`SubBuilder.add_conditional_subs` 使用

    边界：
      - sub_data 缺 bk_biz_id -> KeyError（外层 :func:`build_group_revoke_subflow` 已校验）
    """
    clean_pipeline = SubBuilder(root_id=root_id, data=sub_data)

    # ---- 段 3：元数据精确清理（非 GROUP_RECYCLE 自动 no-op）----
    # 段 3 直接读 trans_data.group_verdict / group_verdict_decision；
    # 本节点不向 trans_data 写入任何字段，也不写 FlowSummary
    # （摘要写入在段 2 判定节点完成；清理失败通过 return False 挂起节点）
    clean_pipeline.add_act(
        act_name=_("元数据清理"),
        act_component_code=ResourceGroupCleanupComponent.code,
        kwargs={
            "bk_biz_id": int(sub_data["bk_biz_id"]),
            "cluster_domains": list(group.cluster_domains),
        },
    )

    # ---- 段 4：机器脚本清理（GROUP_RECYCLE 全组下发 + 清理前 F2 红线全量复检）----
    # 不按 F4 筛选：清机脚本是"杀进程 + 清目录 + 清 crontab + 清配置"的全量幂等清理，
    # 门控依据是组决策（机器要还池），F4=NO 只能证明无需杀进程、不能证明机器干净
    # 下发前复跑 F2 全量红线（F2.a~F2.d 按角色路由，与段 2 同源），fail-closed 拦截判定异常
    clean_pipeline.add_act(
        act_name=_("机器脚本清理"),
        act_component_code=ResourceGroupMachineClearComponent.code,
        kwargs={
            # 红线复检器构造需要原单据对象（与段 2 判定同源）
            "ticket_id": ticket_id,
            # 红线复检输入：units / clb_regions / access_layer_proxies 与段 2 完全同源
            "group_dict": asdict(group),
        },
    )

    return clean_pipeline.build_sub_process(sub_name=_("清洗相关数据"))


def build_group_revoke_subflow(
    root_id: str,
    ticket_id: int,
    group: ResourceGroup,
    global_data: Optional[Dict[str, Any]] = None,
) -> SubProcess:
    """构建一组资源的"退回子流程"（进程扫描 → 组级判定 → 条件网关 → 清洗分支）。

    :param root_id: bamboo root pipeline id
    :param ticket_id: 当前 revoke 所属的原单据 id，供 F1 所有权判据使用
    :param group: 待处理的 :class:`ResourceGroup`；组内 units 必须同云区域（部署单 apply_info 天然满足）
    :param global_data: 子流程全局数据；由顶层 revoke_flow 组装，
        **必须包含**：``uid`` / ``ticket_id`` / ``bk_biz_id`` / ``db_type`` / ``os_type``。
        本函数不再对这些字段做 setdefault 兜底（顶层已保证传入）。
    :return: :class:`SubProcess` 子流程对象，交给顶层 Builder.add_parallel_sub_pipeline 使用

    边界：
      - group.units 为空 -> raise :class:`RevokeFlowBaseException`
      - global_data 缺 bk_biz_id -> raise :class:`RevokeFlowBaseException`
      - 组内多云区域 -> 只取第 0 台的 bk_cloud_id（Extractor 保证组内同云）
      - group.group_id 空校验由 :meth:`ResourceGroup.__post_init__` 在构造期拦截，本处不再重复
    """
    if not group.units:
        raise RevokeFlowBaseException(
            "build_group_revoke_subflow: group.units is empty (group_id={})".format(group.group_id)
        )

    # 顶层 global_data 契约由 _do_revoke_flow 保证；本处仅做一层不变量断言
    sub_data: Dict[str, Any] = dict(global_data or {})
    if "bk_biz_id" not in sub_data:
        raise RevokeFlowBaseException(
            "build_group_revoke_subflow: global_data.bk_biz_id is required (group_id={})".format(group.group_id)
        )

    sub_pipeline = SubBuilder(root_id=root_id, data=sub_data)

    # 组内所有 IP + 共享云区域（约束：组内同云；Extractor 已保证）
    exec_ips: List[str] = [u.ip for u in group.units]
    bk_cloud_id: int = int(group.units[0].bk_cloud_id)

    # 生成节点名 / 日志共用的 IP 列表字符串（全量展示，`, ` 分隔，不折叠）
    ips_display: str = format_group_ips(group)

    # ---- 段 1：单 act 多 IP 下发进程扫描（APPEND 模式汇聚为 {ip: <ctx>}）----
    sub_pipeline.add_act(
        act_name=_("进程扫描 [{ips}]").format(ips=ips_display),
        act_component_code=MySQLHostProcessCheckComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": exec_ips,  # List[str]，父类 splice_exec_ips_list 内部会展开
            "expected_proc_names": _DEFAULT_PROCESS_WHITELIST,
            "account_alias": DBA_ROOT_USER,
            # 关键：APPEND 模式让每台机器的 <ctx> 汇聚为 {ip: <ctx>}，
            # 而不是最后一台覆盖前面所有（REWRITE 语义）
            "write_op": WriteContextOpType.APPEND.value,
        },
        # 静态字段名：与 RevokeTransData.host_process_check 一一对应
        write_payload_var="host_process_check",
    )

    # ---- 段 2：组级判定汇聚 F1~F4 + Group决策矩阵 ----
    # 段 2 直接读 trans_data.host_process_check，无需通过 kwargs 传字段名；
    # 不自动接线（extend=False），由下方条件网关接在其后
    judge_act = sub_pipeline.add_act(
        act_name=_("组级判定 [{ips}]").format(ips=ips_display),
        act_component_code=ResourceGroupJudgeComponent.code,
        kwargs={
            "group_dict": asdict(group),
            "ticket_id": ticket_id,
        },
        extend=False,
    )

    # ---- 清洗分支：仅整组退回（GROUP_RECYCLE）进入 ----
    clean_sub_flow = _build_clean_sub_flow(
        root_id=root_id,
        sub_data=sub_data,
        ticket_id=ticket_id,
        group=group,
    )

    # ---- 组决策网关：让 DBA 在流程图上直接看出本组是否进入了清洗阶段 ----
    # GROUP_MANUAL / GROUP_SKIP 的组在段 2 就已节点失败，不会走到这里
    sub_pipeline.add_conditional_subs(
        source_act=judge_act,
        conditions=[
            Conditions(act_object=clean_sub_flow, express=f"=={GROUP_ROUTE_RECYCLE}"),
        ],
        name=_("组决策 [{ips}]：整组退回 -> 清洗，其余 -> 不清洗").format(ips=ips_display),
        conditions_param=GROUP_ROUTE_PARAM,
        default_node_name=_("未进入清洗 [{ips}]").format(ips=ips_display),
    )

    # 子流程名展示"组标识 + 承载集群主域名"：说明这组资源分配到了哪些集群；
    # 机器明细由子流程内各 act 名（IP 列表）展示，此处不再重复
    return sub_pipeline.build_sub_process(
        sub_name=_("主机退回组-[{group_id}]: {clusters}").format(
            group_id=group.group_id, clusters=format_group_clusters(group)
        )
    )
