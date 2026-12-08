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
import json
import logging
from collections import defaultdict

from bamboo_engine import states
from bamboo_engine.eri import NodeType
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from pipeline.eri.models import ExecutionHistory, Process, Schedule, State
from pipeline.eri.runtime import BambooDjangoRuntime

from backend.db_services.taskflow.stuck_doctor_types import (
    SAFE_RECOVERY_KINDS,
    DiagnosticRow,
    DuplicateReport,
    Output,
    RecoveryItem,
    RecoveryReport,
    RecoveryStatus,
)

logger = logging.getLogger("root")
SCHEDULE_TYPE = {1: "CALLBACK", 2: "MULTIPLE_CALLBACK", 3: "POLL"}
# 无副作用、重新执行安全的节点类型
REPLAYABLE = {
    NodeType.ExclusiveGateway,
    NodeType.ConvergeGateway,
    NodeType.EmptyStartEvent,
}


def _validate_threshold(stuck_seconds: int) -> None:
    """查询前校验阈值，避免错误的超时参数影响诊断。"""
    if isinstance(stuck_seconds, bool) or not isinstance(stuck_seconds, int) or stuck_seconds <= 0:
        raise ValueError(_("stuck_seconds 必须为正整数"))


def _resolve_root(any_id: str) -> str:
    # 已开始的节点可通过 State.root_id 找到根流程；未开始但已有进程指针的节点走 Process。
    # 两者都不存在时按传入值就是根流程 ID 处理，不猜测尚未持久化节点的归属。
    node_state = State.objects.filter(node_id=any_id).only("root_id").first()
    if node_state and node_state.root_id:
        return node_state.root_id
    process = Process.objects.filter(current_node_id=any_id).only("root_pipeline_id").first()
    return process.root_pipeline_id if process else any_id


def _state(node_id):
    return State.objects.filter(node_id=node_id).first()


def _analyze_end_event(runtime, process, end_state, pipeline_stack, root_id):
    """
    结束事件 handler 的落库顺序：结束事件 FINISHED -> 所属流程 FINISHED -> 输出写回上层上下文 -> 出栈。
    依据所属流程状态和是否仍在栈顶判断中断位置，避免重放时多弹一层栈。
    """
    # 结束事件 State.parent_id 指向它所属的流程；必须与实际栈顶对照，不能只看事件已完成。
    owner_pipeline_id = end_state.parent_id
    owner_pipeline_state = _state(owner_pipeline_id)
    owner_pipeline_state_name = owner_pipeline_state.name if owner_pipeline_state else None
    is_stack_top = bool(pipeline_stack) and pipeline_stack[-1] == owner_pipeline_id
    if owner_pipeline_id == root_id:
        # 根流程仍在栈顶且 RUNNING，说明只完成了结束事件，重放可补完根流程收尾。
        if owner_pipeline_state_name == states.RUNNING and is_stack_top:
            return (
                _("根流程结束事件已完成但根流程未标记完成，可重放结束事件"),
                ("execute", process.id, process.current_node_id, owner_pipeline_id),
            )
        # 根流程已完成等其他组合不自动重放，防止重复触发单据完成回调。
        return (
            _("根流程已是 {owner_pipeline_state_name}，进程未正常退出，需人工确认单据状态").format(
                owner_pipeline_state_name=owner_pipeline_state_name
            ),
            None,
        )
    if is_stack_top and owner_pipeline_state_name == states.RUNNING:
        # 子流程尚未完成且没有出栈，重放结束事件不会弹错父流程。
        return (
            _("子流程结束事件已完成，子流程未标记完成且未出栈，可重放结束事件"),
            ("execute", process.id, process.current_node_id, owner_pipeline_id),
        )
    if is_stack_top and owner_pipeline_state_name == states.FINISHED:
        # 子流程完成状态已落库，但输出回写或出栈尚未完成；先置回 RUNNING 再重放，
        # 避免 FINISHED -> FINISHED 的非法状态流转；输出回写使用可重复执行的 upsert。
        return (
            _("子流程已标记完成但未出栈，需将子流程置回 RUNNING 后重放结束事件"),
            ("replay_end", process.id, process.current_node_id, owner_pipeline_id),
        )
    if owner_pipeline_id not in pipeline_stack and owner_pipeline_state_name == states.FINISHED:
        # 子流程已经出栈，绝不能再次重放结束事件，否则可能多弹一层、误结束父流程。
        # 只在子流程后继没有状态记录时补发其 execute，已有记录则交由人工确认。
        next_node_id = runtime.get_node(owner_pipeline_id).target_nodes[0]
        if not _state(next_node_id):
            return (
                _("子流程已完成且已出栈，但子流程的下一节点没有被推进"),
                ("execute", process.id, next_node_id, pipeline_stack[-1]),
            )
        return _("子流程已完成且已出栈，下一节点已有状态，需人工确认"), None
    return (
        _("结束事件状态与流程栈不一致(sub={owner_pipeline_id}:{owner_pipeline_state_name}, stack={pipeline_stack})，需人工分析").format(
            owner_pipeline_id=owner_pipeline_id,
            owner_pipeline_state_name=owner_pipeline_state_name,
            pipeline_stack=pipeline_stack,
        ),
        None,
    )


def _analyze(root_id: str, stuck_seconds: int) -> tuple[str, list[DiagnosticRow]]:  # noqa: C901
    # 本方法只读取现场并生成建议。消息丢失是根据状态推断，超时本身不能证明任务已停止。
    # 1. 读取节点定义，并固定本轮分析时间，避免同一批进程使用不同的超时判断基准。
    _validate_threshold(stuck_seconds)
    runtime = BambooDjangoRuntime()
    now = timezone.now()
    # 2. 查询所有进程并按 ID 排序；已退出的子进程也要保留，用来判断并行分支是否结束。
    processes = list(Process.objects.filter(root_pipeline_id=root_id).order_by("id"))
    # 预先建立“父进程 -> 子进程列表”映射，后续直接取用，避免为每个父进程遍历全部记录。
    children = defaultdict(list)
    for process in processes:
        children[process.parent_id].append(process)
    rows = []
    for process in processes:
        if process.dead:
            # 已退出进程不需要恢复，但仍保留在上面的父子关系映射中。
            continue
        # 心跳在开始推进节点、执行 schedule 时更新；同步长耗时任务也可能很久不刷新。
        # 所以 is_stale 只是候选条件，必须继续结合节点状态、调度记录和子进程判断。
        idle_seconds = int((now - process.last_heartbeat).total_seconds())
        is_stale = idle_seconds >= stuck_seconds
        # 栈顶是当前所属的（子）流程，补发 execute 需要它来定位上下文。
        pipeline_stack = json.loads(process.pipeline_stack)
        parent_pipeline_id = pipeline_stack[-1] if pipeline_stack else root_id
        # 进程指针说明准备推进到哪里；State 说明该节点是否真正开始、完成或失败。
        node_state = _state(process.current_node_id)
        node_state_name = node_state.name if node_state else None
        try:
            node = runtime.get_node(process.current_node_id)
            node_type = node.type
        except Exception:
            node, node_type = None, None
        # 同一节点可能经历重试或重入；取最新调度对象，轮询时还需与当前 State.version 对照。
        schedule = Schedule.objects.filter(node_id=process.current_node_id).order_by("-id").first()
        child_processes = children.get(process.id, [])
        alive_child_ids = [child_process.id for child_process in child_processes if not child_process.dead]
        # 3. 按优先级匹配：缺失定义、主动暂停和等待子进程优先于超时恢复。
        # if/elif 只命中一个分支；没有明确恢复依据时 action 保持 None。
        verdict, action = _("正常/未判定"), None
        if node is None:
            # 缺少节点定义，无法确定节点类型和后继，不自动猜测恢复目标。
            verdict = _("当前节点定义不存在（进程未真正启动或数据已被清理），需人工确认")
        elif process.suspended:
            # 这是引擎主动暂停，应走 resume，不能绕过暂停直接补发执行消息。
            verdict = _("进程被暂停(suspended_by={process_suspended_by})，需 resume").format(
                process_suspended_by=process.suspended_by
            )
        elif process.need_ack > 0:
            # 父进程还在等待子进程汇聚，先检查子进程，不能抢先推进父流程。
            verdict = _("父进程等待子进程汇聚 ack={process_ack_num}/{process_need_ack}，存活子进程={alive_child_ids}，请看子进程行").format(
                process_ack_num=process.ack_num, process_need_ack=process.need_ack, alive_child_ids=alive_child_ids
            )
        elif (
            node_type in (NodeType.ParallelGateway, NodeType.ConditionalParallelGateway)
            and node_state_name == states.FINISHED
        ):
            # 并行网关完成后会 fork 子进程，父进程进入等待。
            # 此分支先于一般心跳超时判断，不能用休眠父进程自己的旧心跳判定丢消息。
            if child_processes and not alive_child_ids:
                converge_node_id = node.converge_gateway_id
                # 父进程自 fork 后一直休眠，心跳很旧；是否超时要以最后一个子进程结束的时间为准
                children_idle_seconds = int(
                    (now - max(child_process.last_heartbeat for child_process in child_processes)).total_seconds()
                )
                if _state(converge_node_id):
                    # 汇聚节点已经有执行记录，不再补发，避免重复汇聚。
                    pass
                elif children_idle_seconds < stuck_seconds:
                    # 最后一个子进程刚结束，唤醒消息可能仍在传递，先留出正常推进时间。
                    verdict = _("子进程 {children_idle_seconds}s 前刚全部结束，等待父进程被唤醒，先观察").format(
                        children_idle_seconds=children_idle_seconds
                    )
                else:
                    # 已有子进程且全部退出，need_ack 等待已在前面排除，最后子进程也超时，
                    # 汇聚节点却没有状态，怀疑父进程唤醒消息丢失，只补发汇聚节点。
                    # 不能重放并行网关本身，否则可能再次 fork 出重复分支。
                    verdict = _("子进程已全部结束且 ack 已对齐，但父进程未被唤醒（唤醒消息丢失）")
                    action = ("execute", process.id, converge_node_id, parent_pipeline_id)
        elif not is_stale:
            # 心跳未超时，原消息可能仍在执行或正常排队，不补发。
            verdict = _("心跳 {idle_seconds}s 前，仍在推进中，先观察").format(idle_seconds=idle_seconds)
        elif node_state_name is None:
            # 指针已指向节点但没有开始执行的状态记录，怀疑首次 execute 消息丢失。
            verdict = _("已指向节点但节点从未开始（execute 消息丢失）")
            action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
        elif node_state_name == states.READY:
            # 重试或跳过后已置 READY，超时仍未执行，怀疑后续 execute 消息丢失。
            verdict = _("节点已置 READY（重试/跳过后）但 execute 消息丢失")
            action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
        elif node_state_name == states.FINISHED:
            if node_type == NodeType.ServiceActivity:
                # 当前业务动作已完成，不重跑它；后继无状态时只推进后继。
                next_node_id = node.target_nodes[0]
                if not _state(next_node_id):
                    verdict = _("当前节点已完成，但下一节点没有被推进（execute 消息丢失）")
                    action = ("execute", process.id, next_node_id, parent_pipeline_id)
            elif node_type in REPLAYABLE:
                # 这些开始事件和网关没有业务动作副作用，可重放以补完推进。
                # 此集合不包含业务活动和会 fork 子进程的并行网关。
                verdict = _("网关/开始事件已完成但未推进，可安全重放该节点")
                action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
            elif node_type in (
                NodeType.EmptyEndEvent,
                NodeType.ExecutableEndEvent,
            ):
                # 结束事件必须根据所属流程状态及出栈位置分类，不能一律重放。
                verdict, action = _analyze_end_event(runtime, process, node_state, pipeline_stack, root_id)
            else:
                # 未列入安全规则的节点，没有自动重放依据，保留人工判断。
                verdict = _("{node_type} 已完成但未推进，需人工分析 pipeline_stack={pipeline_stack}").format(
                    node_type=node_type, pipeline_stack=pipeline_stack
                )
        elif node_state_name == states.RUNNING and node_type == NodeType.ServiceActivity:
            # RUNNING 既可能是同步执行，也可能在轮询或等待外部回调，不能直接重跑业务动作。
            if schedule and not schedule.finished and not schedule.expired:
                schedule_type = SCHEDULE_TYPE.get(schedule.type, schedule.type)
                if schedule_type == "POLL" and schedule.version != node_state.version:
                    # 版本不匹配可能属于其他执行轮次，不能把旧调度对象用于当前节点。
                    verdict = _("轮询调度对象版本({schedule_version})与节点版本({node_state_version})不一致，需人工确认").format(
                        schedule_version=schedule.version, node_state_version=node_state.version
                    )
                elif schedule_type == "POLL":
                    # 有效且版本一致的轮询长时间未更新心跳，怀疑 schedule 消息丢失。
                    # 只补发 schedule，不重跑 execute；引擎仍会执行调度锁和版本校验。
                    verdict = _("轮询节点 {idle_seconds}s 没有再被调度（schedule 消息丢失），已调度 {schedule_schedule_times} 次").format(
                        idle_seconds=idle_seconds, schedule_schedule_times=schedule.schedule_times
                    )
                    action = ("schedule", process.id, process.current_node_id, schedule.id)
                else:
                    # 回调由外部调用方驱动，等待时间长不等于消息丢失，应核实回调方。
                    verdict = _("{schedule_type} 节点在等待外部回调，确认回调方是否已回调").format(schedule_type=schedule_type)
            else:
                # 无有效调度对象可能是 execute 中断，也可能是正常同步长任务。
                # 标记 forced_fail 诊断候选；模块不执行此动作，应通过人工入口处理。
                verdict = _("节点 RUNNING 但无可用调度对象，execute 阶段中断（worker 被杀等），建议强制失败后人工决定重试/跳过")
                action = (
                    "forced_fail",
                    process.id,
                    process.current_node_id,
                    parent_pipeline_id,
                )
        elif node_state_name == states.FAILED:
            # 已经明确失败，走正常页面重试或跳过，不按推进消息丢失恢复。
            verdict = _("节点失败，走页面重试/跳过即可")
        elif node_state_name == states.SUSPENDED:
            # 节点被预约暂停是主动控制状态，不应绕过它补发消息。
            verdict = _("节点被预约暂停")
        # 4. 所有判断结束后统一组装结果；action=(类型, 进程ID, 目标节点ID, 附加参数)。
        # execute/replay_end 的附加参数是所属流程 ID，schedule 的附加参数是调度对象 ID。
        rows.append(
            dict(
                pid=process.id,
                parent=process.parent_id,
                asleep=process.asleep,
                ack=f"{process.ack_num}/{process.need_ack}",
                idle=idle_seconds,
                heartbeat=process.last_heartbeat,
                node=process.current_node_id,
                type=node_type.value if node_type else None,
                name=getattr(node, "name", None) if node else None,
                state=node_state_name,
                schedule=(
                    SCHEDULE_TYPE.get(schedule.type),
                    schedule.finished,
                    schedule.schedule_times,
                )
                if schedule
                else None,
                verdict=verdict,
                action=action,
            )
        )
    return root_id, rows


def diagnose(any_id: str, stuck_seconds: int = 600, *, output: Output = print) -> list[DiagnosticRow]:
    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    root_state = _state(root_id)
    output(f"root={root_id} state={root_state.name if root_state else None} " f"alive_process={len(rows)}")
    if root_state and root_state.name == states.RUNNING and not rows:
        output(_("!! 根流程 RUNNING 但没有任何存活进程，状态已不一致，需人工处理"))
    for row in rows:
        output(json.dumps(row, ensure_ascii=False, default=str))
    return rows


def summary(any_id: str, stuck_seconds: int = 600, *, output: Output = print) -> list[DiagnosticRow]:
    from collections import Counter

    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    output(f"root={root_id} alive_process={len(rows)}")
    counter = Counter(
        (
            row["action"][0] if row["action"] else "-",
            row["verdict"].split("，")[0],
        )
        for row in rows
    )
    for (kind, verdict), count in counter.most_common():
        output(f"{count:>5}     action={kind:<14} {verdict}")
    return rows


def _unchanged(row):
    """执行前复查：进程仍存活、心跳和当前节点没变、目标节点状态没变"""
    kind, process_id, node_id, _action_parameter = row["action"]
    process = Process.objects.filter(id=process_id).first()
    # 从分析到发送期间流程可能自行推进；进程已退出、指针或心跳变化都应跳过旧建议。
    if (
        not process
        or process.dead
        or process.current_node_id != row["node"]
        or process.last_heartbeat != row["heartbeat"]
    ):
        return False
    if kind == "execute" and node_id != row["node"]:
        # 补发后继时，它必须仍未开始；一旦已有状态，就不能继续使用之前的恢复计划。
        return not State.objects.filter(node_id=node_id).exists()
    # 补发当前节点或调度时，再确认状态仍与诊断现场相同。
    node_state = _state(node_id)
    return (node_state.name if node_state else None) == row["state"]


def recover(
    any_id: str,
    stuck_seconds: int = 600,
    dry_run: bool = True,
    kinds: tuple[str, ...] = SAFE_RECOVERY_KINDS,
    *,
    output: Output = print,
) -> RecoveryReport:
    """默认预览，仅支持 execute、schedule 和 replay_end；强制失败候选仅供人工核查。"""
    if not isinstance(dry_run, bool):
        raise ValueError(_("dry_run 必须为布尔值"))
    kinds = tuple(kinds)
    if not set(kinds) <= set(SAFE_RECOVERY_KINDS):
        raise ValueError(_("仅支持消息补发；强制失败需要人工处理"))
    # 1. 解析根流程并重新分析当前现场，不直接执行此前诊断或扫描时保存的旧动作。
    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    report = RecoveryReport(root_id=root_id, dry_run=dry_run)
    runtime = BambooDjangoRuntime()
    sent_count = skipped_count = 0
    for row in rows:
        # 2. 只处理明确给出建议、且调用者允许的动作；默认白名单不包含 forced_fail。
        if not row["action"] or row["action"][0] not in kinds:
            continue
        kind, process_id, node_id, action_parameter = row["action"]
        # 3. 真正执行前逐条复查：分析后流程可能自行推进，指针、心跳或状态变化就跳过。
        # 预览不发送消息，因此不做这次临发送检查；预览结果不代表稍后一定能执行。
        if not dry_run and not _unchanged(row):
            skipped_count += 1
            report.items.append(RecoveryItem(row["action"], RecoveryStatus.SKIPPED_CHANGED))
            output(
                _("[SKIP] {kind} process={process_id} node={node_id}     状态已变化").format(
                    kind=kind, process_id=process_id, node_id=node_id
                )
            )
            continue
        output(
            f"[{'DRY' if dry_run else 'RUN'}] {kind} process={process_id} "
            f"node={node_id} extra={action_parameter}    <- {row['verdict']}"
        )
        # 预览模式统计“计划发送数”，执行模式统计走到发送步骤的动作数。
        # 这不是业务节点完成数；消息发出后仍由引擎异步推进流程。
        sent_count += 1
        if dry_run:
            # 默认仅打印建议，不修改节点状态，也不发送执行或调度消息。
            report.items.append(RecoveryItem(row["action"], RecoveryStatus.PREVIEW))
            continue
        logger.info(_("流程恢复 root_id=%s action=%s"), root_id, row["action"])
        if kind == "execute":
            # 4. 补发分析选出的目标节点，可能是当前节点、后继或汇聚节点。
            # action_parameter 是所属流程 ID，不把“已完成业务节点”一律重新执行。
            runtime.execute(
                process_id=process_id,
                node_id=node_id,
                root_pipeline_id=root_id,
                parent_pipeline_id=action_parameter,
            )
        elif kind == "schedule":
            # 补发轮询调度，action_parameter 为调度对象 ID；不重新执行节点的 execute 阶段。
            runtime.schedule(
                process_id=process_id,
                node_id=node_id,
                schedule_id=action_parameter,
            )
        elif kind == "replay_end":
            # 子流程已完成但仍在栈顶，先恢复 RUNNING，避免再次 FINISHED 的非法状态流转，
            # 再重放结束事件补完输出回写和出栈；具体位置已由结束事件分析函数判定。
            runtime.set_state(node_id=action_parameter, to_state=states.RUNNING)
            runtime.execute(
                process_id=process_id,
                node_id=node_id,
                root_pipeline_id=root_id,
                parent_pipeline_id=action_parameter,
            )
        report.items.append(RecoveryItem(row["action"], RecoveryStatus.SENT))
    output(f"{'would send' if dry_run else 'sent'}={sent_count} skipped={skipped_count}")
    return report


def scan(start: str, end: str, stuck_seconds: int = 600, *, output: Output = print) -> dict:
    """扫描心跳落在 [start, end]（北京时间）且根流程仍 RUNNING 的流程"""
    from collections import Counter
    from datetime import datetime, timedelta
    from datetime import timezone as tz

    from backend.flow.models import FlowTree

    # 1. 将输入的年月日时分明确解释为北京时间，不依赖服务器所在时区。
    # 时间窗口针对进程最后心跳，而非单据创建时间；range 查询包含两端。
    _validate_threshold(stuck_seconds)
    beijing_timezone = tz(timedelta(hours=8))
    start_at = datetime.strptime(start, "%Y-%m-%d %H:%M").replace(tzinfo=beijing_timezone)
    end_at = datetime.strptime(end, "%Y-%m-%d %H:%M").replace(tzinfo=beijing_timezone)
    if start_at > end_at:
        raise ValueError(_("开始时间不能晚于结束时间"))
    # 2. 只查事故时间窗口内仍存活的进程，并按根流程去重。
    # 同一根流程可能有很多并行进程，不能因此重复分析和恢复同一流程。
    roots = set(
        Process.objects.filter(dead=False, last_heartbeat__range=(start_at, end_at),).values_list(
            "root_pipeline_id",
            flat=True,
        )
    )
    plan = {}
    for root_id in roots:
        node_state = _state(root_id)
        # 根流程已完成、失败、暂停或状态缺失的情况不纳入本轮 RUNNING 流程扫描。
        if not node_state or node_state.name != states.RUNNING:
            continue
        # 3. 对候选根流程分析全部存活进程，不局限于心跳落入窗口的那些分支。
        _resolved_root_id, rows = _analyze(root_id, stuck_seconds)
        # 统计动作类型，供批量恢复识别是否包含需人工决定的 forced_fail。
        action_counts = Counter(row["action"][0] for row in rows if row["action"])
        # 以“无自动动作且判定文案包含人工”识别需人工处理项，只输出说明不执行。
        manual_rows = [row for row in rows if not row["action"] and "人工" in row["verdict"]]
        if action_counts or manual_rows:
            # 补充单据 ID 和类型，方便定位负责人及业务场景；找不到 FlowTree 不影响诊断。
            flow_metadata = FlowTree.objects.filter(root_id=root_id).values("uid", "ticket_type").first() or {}
            output(
                root_id,
                flow_metadata.get("uid"),
                flow_metadata.get("ticket_type"),
                dict(action_counts),
                _("需人工={len_manual_rows}").format(len_manual_rows=len(manual_rows)) if manual_rows else "",
            )
            for row in manual_rows:
                output(
                    _("    [人工] process={row_pid} node={row_node} {row_verdict}").format(
                        row_pid=row["pid"], row_node=row["node"], row_verdict=row["verdict"]
                    )
                )
        if action_counts:
            # 4. 计划仅包含有建议动作的流程，值是动作计数而非可直接执行的消息列表。
            # 仅需人工处理而没有动作的流程已在上面打印，不加入 plan。
            plan[root_id] = action_counts
    output(_("扫描流程数={len_roots} 待恢复流程数={len_plan}").format(len_roots=len(roots), len_plan=len(plan)))
    return plan


def recover_all(
    plan: dict, stuck_seconds: int = 600, dry_run: bool = True, *, output: Output = print
) -> dict[str, RecoveryReport]:
    _validate_threshold(stuck_seconds)
    if not isinstance(dry_run, bool):
        raise ValueError(_("dry_run 必须为布尔值"))
    results = {}
    # 1. 遍历 scan 返回的“根流程 -> 动作计数”计划，默认仍只预览。
    for root_id, action_counts in plan.items():
        # 2. 只有计划中的全部动作都属于这三种补发方式，才允许交给 recover。
        # 混有 forced_fail 或其他类型时整条流程跳过，不仅仅跳过其中某个节点。
        if set(action_counts) <= {"execute", "schedule", "replay_end"}:
            output("=====", root_id)
            # 3. recover 会重新分析并在实际发送前复查，不把扫描时的计数当作当前现场。
            # 这里的白名单判断依据是传入计划；批量操作不提供事务或额外锁。
            results[root_id] = recover(root_id, stuck_seconds=stuck_seconds, dry_run=dry_run, output=output)
        else:
            results[root_id] = RecoveryReport(root_id=root_id, dry_run=dry_run, skipped_unsafe=True)
            output(_("!!!!! 跳过（含 forced_fail，需人工确认）:"), root_id, dict(action_counts))
    return results


def _fmt(timestamp):
    return timezone.localtime(timestamp).strftime("%m-%d %H:%M:%S") if timestamp else "-"


def _is_activity(runtime, node_id):
    try:
        return runtime.get_node(node_id).type == NodeType.ServiceActivity
    except Exception:
        return False


def check_dup(any_id: str, *, output: Output = print) -> DuplicateReport:
    repeated_details = []
    inconclusive = False
    # 只读事后核查：结合节点重入和进程汇聚计数查找重复执行迹象，不修复或改写记录。
    # 先解析根流程，取其全部节点状态和进程；已退出进程也可能留下异常 ack，不能只查存活者。
    runtime = BambooDjangoRuntime()
    root_id = _resolve_root(any_id)
    node_states = list(State.objects.filter(root_id=root_id))
    processes = list(Process.objects.filter(root_pipeline_id=root_id))
    alive = sum(not process.dead for process in processes)
    output(
        _("root={root_id} 节点状态数={len_node_states} 进程数={len_processes} 存活进程数={alive}").format(
            root_id=root_id, len_node_states=len(node_states), len_processes=len(processes), alive=alive
        )
    )
    # 1. 重入：FINISHED 节点再次收到 execute 时 loop+1，并把上一轮写进 ExecutionHistory
    reentered_states = [node_state for node_state in node_states if node_state.loop > 1]
    output(_("\n[1] loop>1 的节点（被再次执行过）: {len_reentered_states}").format(len_reentered_states=len(reentered_states)))
    for node_state in sorted(
        reentered_states,
        key=lambda node_state: node_state.started_time or node_state.created_time,
    ):
        # 按本轮开始时间（缺失时用创建时间）排列，便于结合事故时间线核对。
        try:
            node = runtime.get_node(node_state.node_id)
            node_type, node_name = node.type.value, getattr(node, "name", None)
        except Exception:
            # 定义读取失败时仍输出记录，但无法可靠判断是否为业务活动。
            # 下方默认标签及最终“未发现”结论不代表已证明未知节点没有重复执行。
            node_type, node_name = None, None
            inconclusive = True
        # ServiceActivity 重入可能重复真实业务动作；网关/事件重入与业务动作重跑需区分。
        execution_label = _("!! 动作被重复执行") if node_type == NodeType.ServiceActivity.value else _("无副作用节点")
        output(
            _(
                " {execution_label} {node_type} {node_name} node={node_state_node_id} "
                "state={node_state_name} loop={node_state_loop} 本轮开始={fmt_node_state_started_time}"
            ).format(
                execution_label=execution_label,
                node_type=node_type,
                node_name=node_name,
                node_state_node_id=node_state.node_id,
                node_state_name=node_state.name,
                node_state_loop=node_state.loop,
                fmt_node_state_started_time=_fmt(node_state.started_time),
            )
        )
        # 输出每轮历史的 loop/retry 和时间范围，供人工核对是否正常重试、重入或恢复重放。
        histories = []
        for history in ExecutionHistory.objects.filter(node_id=node_state.node_id).order_by("id"):
            histories.append(
                dict(
                    loop=history.loop,
                    retry=history.retry,
                    started_time=history.started_time,
                    archived_time=history.archived_time,
                )
            )
            output(
                _(
                    "      历史 loop={history_loop} retry={history_retry} {fmt_history_started_time} ~ {fmt_history_archived_time}"
                ).format(
                    history_loop=history.loop,
                    history_retry=history.retry,
                    fmt_history_started_time=_fmt(history.started_time),
                    fmt_history_archived_time=_fmt(history.archived_time),
                )
            )
        repeated_details.append(
            dict(
                node_id=node_state.node_id,
                type=node_type,
                name=node_name,
                loop=node_state.loop,
                retry=node_state.retry,
                histories=histories,
            )
        )
    # 2. 多余 ack：子进程被重复拉起跑到汇聚网关，会给父进程额外 +1
    # need_ack=-1 表示当前不处于等待汇聚状态，却残留非零 ack；或正等待时 ack 超过需要数。
    # 两种情况都是需要核查的额外汇聚迹象，不自动清零或修正计数。
    unexpected_ack_processes = [process for process in processes if process.need_ack == -1 and process.ack_num != 0]
    excess_ack_processes = [
        process for process in processes if process.need_ack > 0 and process.ack_num > process.need_ack
    ]
    output(
        _(
            "\n[2] ack 异常的进程: 空闲却有 ack={len_unexpected_ack_processes}          ack 超过需要数={len_excess_ack_processes}"
        ).format(
            len_unexpected_ack_processes=len(unexpected_ack_processes),
            len_excess_ack_processes=len(excess_ack_processes),
        )
    )
    for process in unexpected_ack_processes + excess_ack_processes:
        output(
            f"   process={process.id} ack={process.ack_num}/{process.need_ack} "
            f"dead={process.dead} current={process.current_node_id}"
        )
    # 3. 重试记录：用于区分重复执行和人工重试（重试只加 retry，不加 loop）
    # retry>0 单独打印供追踪，但它本身不参与最后的重复执行判定。
    retried_states = [node_state for node_state in node_states if node_state.retry > 0]
    output(_("\n[3] 人工/自动重试过的节点: {len_retried_states}").format(len_retried_states=len(retried_states)))
    for node_state in retried_states:
        output(
            f"   node={node_state.node_id} state={node_state.name} " f"retry={node_state.retry} loop={node_state.loop}"
        )
    # 4. 没有已识别业务活动的重入，也没有上述两类异常 ack，才输出“未发现”。
    # 这是数据库证据核查，不替代业务结果和 worker 日志核对，也不保证底层动作恰好执行一次。
    has_no_duplicate_evidence = (
        not [node_state for node_state in reentered_states if _is_activity(runtime, node_state.node_id)]
        and not unexpected_ack_processes
        and not excess_ack_processes
    )
    output(
        _("\n结论:"),
        _("未发现重复执行") if has_no_duplicate_evidence else _("存在重复执行迹象，按上面明细逐个核对业务影响"),
    )
    return DuplicateReport(
        root_id=root_id,
        repeated_nodes=repeated_details,
        abnormal_processes=[
            dict(pid=process.id, ack_num=process.ack_num, need_ack=process.need_ack)
            for process in unexpected_ack_processes + excess_ack_processes
        ],
        retried_nodes=[
            dict(node_id=node_state.node_id, retry=node_state.retry, loop=node_state.loop)
            for node_state in retried_states
        ],
        duplicate_suspected=not has_no_duplicate_evidence,
        inconclusive=inconclusive,
    )


def _silent_output(*args, **kwargs) -> None:
    """工程调用默认不写标准输出，Shell 入口仍默认打印。"""


class StuckFlowDoctor:
    """流程诊断恢复服务入口，返回结构化结果，不启动自动恢复任务。
    执行异常向调用方传播，不自动重发，避免消息实际已投递时重复执行。
    """

    def __init__(self, stuck_seconds: int = 600, output: Output = _silent_output):
        _validate_threshold(stuck_seconds)
        self.stuck_seconds = stuck_seconds
        self.output = output

    def diagnose(self, any_id: str) -> list[DiagnosticRow]:
        return diagnose(any_id, self.stuck_seconds, output=self.output)

    def summary(self, any_id: str) -> list[DiagnosticRow]:
        return summary(any_id, self.stuck_seconds, output=self.output)

    def recover(self, any_id: str, dry_run: bool = True, kinds=SAFE_RECOVERY_KINDS) -> RecoveryReport:
        return recover(any_id, self.stuck_seconds, dry_run, kinds, output=self.output)

    def scan(self, start: str, end: str) -> dict:
        return scan(start, end, self.stuck_seconds, output=self.output)

    def recover_all(self, plan: dict, dry_run: bool = True) -> dict[str, RecoveryReport]:
        return recover_all(plan, self.stuck_seconds, dry_run, output=self.output)

    def check_dup(self, any_id: str) -> DuplicateReport:
        return check_dup(any_id, output=self.output)
