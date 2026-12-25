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
from datetime import timedelta

from bamboo_engine import states
from bamboo_engine.eri import NodeType
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import transaction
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


def _fork_snapshot(process, node, children):
    """筛选本轮分支，检查其是否完整且可恢复。"""
    targets = set(node.target_nodes)
    # 按入口或汇聚目标识别本轮子进程，排除更早网关遗留的子进程。
    owned = [
        child
        for child in children
        if child.current_node_id in targets or child.destination_id == node.converge_gateway_id
    ]
    if not owned:
        return owned, [], [], True
    # 数量和入口集合都必须匹配，排除部分创建、重复创建和已推进到内部的分支。
    if len(owned) != len(targets) or {child.current_node_id for child in owned} != targets:
        return owned, [], [], False
    pending, done = [], []
    for child in owned:
        state = _state(child.current_node_id)
        if child.dead and state and state.name == states.FINISHED:
            done.append(child)
        elif not child.dead and not child.suspended and state is None:
            pending.append(child)
        else:
            return owned, [], [], False
    return owned, pending, done, True


def _first_start(runtime, process, stack, processes):
    """新增 case 17：只有根流程初始化完成、所有内部节点均未开始时，才能补发默认入口。"""
    from backend.flow.models import FlowTree

    root = process.root_pipeline_id
    # 17 missing_pointer：根进程先落库，首次 execute 推进时才写当前节点，首条消息丢失可留下空指针。
    # fork 创建子进程时已写分支入口，所以子进程指针为空不能按根流程首次启动处理。
    if process.parent_id != -1 or stack != [root] or len(processes) != 1 or process.current_node_id:
        return None
    # 任一内部 State 都表明流程可能已推进。仅在流程树和引擎定义都指向本根流程的空开始事件时补发。
    if State.objects.filter(root_id=root).exclude(node_id=root).exists():
        return None
    tree = FlowTree.objects.filter(root_id=root, is_expired=False).values_list("tree", flat=True).first()
    if not isinstance(tree, dict) or tree.get("id") != root:
        return None
    start = (tree.get("start_event") or {}).get("id")
    if not start or tree.get("start_node_id", start) != start or _state(start):
        return None
    event = runtime.get_node(start)
    if event.type == NodeType.EmptyStartEvent and event.parent_pipeline_id == root and event.root_pipeline_id == root:
        return ("start_root", process.id, start, root)


def _gateway_case(runtime, process, node, state, children, stack, cutoff):
    """新增 case 1～9：区分等待、分支缺失、重复创建和汇聚异常。"""
    targets = set(node.target_nodes)
    converge = node.converge_gateway_id
    # 同一父进程可先后经过多个网关。子进程推进后会离开入口，但 destination_id 仍指向汇聚点。
    # 任一条件匹配只算候选分支，后续还要排除历史轮次、重复记录和目标错位。
    owned = [c for c in children if c.destination_id == converge or c.current_node_id in targets]
    waiting = process.need_ack > 0
    # 2 excess_ack：正常情况下确认数达到目标时就会清零。超额可能伴随重复执行，改计数无法消除业务影响。
    if waiting and process.ack_num > process.need_ack:
        return "excess_ack", _("确认数超过分支数，检查重复汇聚"), None
    # 8 converge_already_started：普通并行网关先完成，再派发分支。汇聚已有状态时需排查重入或旧消息。
    if state.name == states.RUNNING and _state(converge):
        return "converge_already_started", _("并行网关未完成，汇聚节点却已有状态"), None
    if not owned:
        # 4 join_without_children：join 用已创建的子进程设置等待数。等待数为正却找不到分支，无法推断执行进度。
        if waiting:
            return "join_without_children", _("等待汇聚但本轮没有子进程"), None
        # 9 finished_without_fork：引擎先 fork 再标记网关完成，缺少记录不能证明分支从未执行，禁止重新 fork。
        if state.name == states.FINISHED:
            return "finished_without_fork", _("网关已完成但本轮没有分支记录"), None
        return None
    # 6 duplicate_fork：分支总数超出定义，或多个进程指向同一入口，可能发生了重复创建或跨轮次匹配。
    # 多节点分支可能已经离开入口，不能仅凭入口集合变化断定重复创建。
    entries = [c.current_node_id for c in owned if c.current_node_id in targets]
    if len(owned) > len(targets) or len(entries) != len(set(entries)):
        return "duplicate_fork", _("分支数量超出定义或入口重复，检查历史轮次"), None
    # 5 partial_fork：按定义应当每个入口对应一个进程。记录偏少也可能是数据丢失，补建可能重复下发作业。
    if len(owned) < len(targets):
        return "partial_fork", _("网关分支记录不完整，无法确定缺失分支是否执行"), None
    # 仍有存活分支时，父进程等待可能是正常行为，先由各子进程自己的诊断行判断是否卡住。
    if any(not c.dead for c in owned):
        return None
    branch_states = [_state(c.current_node_id) for c in owned]
    # 7 dead_branch_without_state：撤销等路径也能让进程退出。缺少末节点状态时不能将死亡等同于正常完成。
    if any(s is None for s in branch_states):
        return "dead_branch_without_state", _("已退出分支缺少节点状态，无法证明正常完成"), None
    if not waiting:
        return None
    # 1 lost_ack：所有候选分支都已退出，确认数仍不足，已没有活分支能补齐差额。
    # 3 ack_complete_still_waiting：确认数已齐但等待数仍为正。正常情况下，child_process_finish
    # 在同一事务内标记分支退出、累加确认并在达标时重置计数，不能仅凭计数相等就再次唤醒。
    case = "lost_ack" if process.ack_num < process.need_ack else "ack_complete_still_waiting"
    # 只修复首次执行、入口直接通向汇聚点的完整分支。旧轮次、近期退出或目标错位均不改计数。
    safe = (
        state.name == states.FINISHED
        and state.loop == 1
        and not state.retry
        and state.started_time
        and process.need_ack == len(targets)
        and set(entries) == targets
        and not _state(converge)
        and state.parent_id == stack[-1]
        and process.ack_num >= 0
        and runtime.get_node(converge).type == NodeType.ConvergeGateway
        and not any(not c.dead for c in children)
        # 每条分支都要属于同一流程栈、启动时间不早于网关，且完成后唯一的下一跳就是汇聚点。
        # 这些条件可以排除只完成了入口活动、后续还有业务节点未执行的情况。
        and all(
            child.destination_id == converge
            and child.last_heartbeat <= cutoff
            and child.pipeline_stack == process.pipeline_stack
            and st.name == states.FINISHED
            and st.loop == 1
            and not st.retry
            and st.parent_id == stack[-1]
            and st.root_id == process.root_pipeline_id
            and st.started_time
            and st.started_time >= state.started_time
            and runtime.get_node(child.current_node_id).target_nodes == [converge]
            for child, st in zip(owned, branch_states)
        )
    )
    action = ("repair_ack", process.id, converge, stack[-1]) if safe else None
    return case, _("本轮分支均已退出，父进程仍等待汇聚，确认数 {}/{}").format(process.ack_num, process.need_ack), action


def _subprocess_case(runtime, process, node, state, stack, children):
    """新增 case 10～14：先核对流程栈和内部进度，禁止从入口重跑已启动的活动。"""
    current = process.current_node_id
    count = stack.count(current)
    start = _state(node.start_event_id)
    if count > 1:
        # 10 duplicate_stack：子流程处理器先注入上下文再压栈，压栈后重复进入可能多写一层。
        # 仅当栈顶连续两项相同、下一层是正确父流程、无输入和内部进度时，弹掉一层并直接推进开始事件。
        safe = (
            count == 2
            and stack[-2:] == [current, current]
            and len(stack) >= 3
            and stack[-3] == state.parent_id
            and state.name == states.RUNNING
            and not start
            and not children
            and not State.objects.filter(parent_id=current).exists()
            and not runtime.get_data_inputs(current)
            and runtime.get_node(node.start_event_id).type == NodeType.EmptyStartEvent
        )
        action = ("deduplicate_stack", process.id, node.start_event_id, current) if safe else None
        return "duplicate_stack", _("子流程重复压栈，检查上下文注入和内部进度"), action
    # 11 sub_not_on_top：子流程上方可能还有合法的嵌套流程。截断栈会丢失其上下文，需核对实际层级。
    if count and stack[-1] != current:
        return "sub_not_on_top", _("当前子流程已入栈但不在栈顶"), None
    if state.name == states.FINISHED and not count:
        # 14 sub_finished_pointer_stale：子流程完成标记早于输出回写和持久化出栈，单看 FINISHED 不足以推进。
        # 栈已回到父流程、内部状态全部完成且存在空结束事件、无需回写输出时，才补发唯一且未启动的后继。
        safe = (
            stack
            and stack[-1] == state.parent_id
            and len(node.target_nodes) == 1
            and not _state(node.target_nodes[0])
            and not any(not c.dead for c in children)
            and start
            and start.name == states.FINISHED
            and not runtime.get_data_outputs(current)
            and not runtime.get_context_outputs(current)
            and _finished_subprocess_end(runtime, current, process.root_pipeline_id)
        )
        action = ("advance_subprocess", process.id, node.target_nodes[0], stack[-1]) if safe else None
        return "sub_finished_pointer_stale", _("子流程已完成并出栈，指针仍停在子流程"), action
    if state.name != states.RUNNING:
        return None
    # 12 sub_popped_early：内部开始事件已有状态，说明子流程曾入栈。仍在运行却缺少栈帧，重放可能重复执行。
    if not count and start:
        return "sub_popped_early", _("子流程内部已开始，流程栈缺少该子流程"), None
    # 13 sub_activity_started：入口记录缺失但内部有状态，或入口已完成而指针仍在子流程，都不能从头重放。
    # 入口完成只能说明可能已推进，实际业务是否下发仍需核对内部活动。
    if not start and State.objects.filter(parent_id=current).exists():
        return "sub_activity_started", _("开始事件无状态但内部已有执行记录，禁止重放入口"), None
    if count and start and start.name == states.FINISHED:
        return "sub_activity_started", _("子流程入口已完成，核查内部活动和进程指针"), None


def _finished_subprocess_end(runtime, owner, root):
    internal = State.objects.filter(root_id=root, parent_id=owner)
    return not internal.exclude(name=states.FINISHED).exists() and any(
        runtime.get_node(node_id).type == NodeType.EmptyEndEvent
        for node_id in internal.values_list("node_id", flat=True)
    )


def _new_case(runtime, process, node, state, schedule, stack, children, processes, cutoff):
    """新增扫描 case 1～22，返回场景标识、判断依据和可选恢复动作。"""
    current = process.current_node_id
    # 18 dead_process_running_activity：调用方已筛出死亡且关联 RUNNING 服务节点的进程。
    # worker 退出本身不会设置 dead，需排查撤销、旧轮次或并发推进，并核实外部作业结果。
    if process.dead:
        return "dead_process_running_activity", _("进程已退出，活动仍在运行，检查外部作业"), None
    if not current:
        return "missing_pointer", _("进程当前节点为空，核对首次启动入口"), _first_start(runtime, process, stack, processes)
    if not node or not state:
        return None
    if node.type == NodeType.ParallelGateway and state.name in (states.RUNNING, states.FINISHED):
        return _gateway_case(runtime, process, node, state, children, stack, cutoff)
    if process.need_ack > 0:
        return None
    if node.type == NodeType.SubProcess and state.name in (states.RUNNING, states.FINISHED):
        return _subprocess_case(runtime, process, node, state, stack, children)
    # 15 end_running：空结束事件先计算并保存输出，再标完成，最后才持久化出栈。
    # 栈顶与节点定义、状态归属一致且无存活子进程时可重算输出。可执行结束事件可能已调用外部逻辑。
    if node.type in (NodeType.EmptyEndEvent, NodeType.ExecutableEndEvent):
        if state.name == states.RUNNING:
            safe = (
                node.type == NodeType.EmptyEndEvent
                and stack
                and state.parent_id == stack[-1]
                and node.parent_pipeline_id == stack[-1]
                and not any(not c.dead for c in children)
            )
            action = ("replay_running", process.id, current, stack[-1]) if safe else None
            return "end_running", _("结束事件停在 RUNNING，核对所属流程和栈顶"), action
        # 16 end_popped_early：正常持久化出栈前所属流程应已完成。此时重放结束事件可能误弹父流程。
        if state.name == states.FINISHED and state.parent_id not in stack:
            owner = _state(state.parent_id)
            if owner and owner.name == states.RUNNING:
                return "end_popped_early", _("结束事件已完成，所属流程仍运行却已出栈"), None
    if node.type != NodeType.ServiceActivity:
        return None
    # 19 finished_pointer_stale：引擎先移动进程指针再写后继状态。后继已有记录时补发可能导致重入。
    if state.name == states.FINISHED and node.target_nodes and _state(node.target_nodes[0]):
        return "finished_pointer_stale", _("活动已完成，后继已有状态，核查进程指针和重入历史"), None
    # 新增 case 20～22：等待回调也可能是正常人工等待，心跳无法证明回调丢失或尚未被消费。
    if state.name == states.RUNNING and schedule and not schedule.expired and not schedule.finished:
        kind = SCHEDULE_TYPE.get(schedule.type, schedule.type)
        # 20 poll_version_mismatch：重试或重入会刷新版本，旧调度可能引用上一轮作业，不能用于本轮轮询。
        if kind == "POLL" and schedule.version != state.version:
            return "poll_version_mismatch", _("轮询调度与节点版本不一致，禁止复用旧调度"), None
        # 21 callback_lost：外部尚未回调与回调落库后消息丢失都可能表现为等待，不能凭超时构造回调结果。
        if kind == "CALLBACK":
            return "callback_lost", _("回调等待超时，核实是否仍在等待人工操作或回调丢失"), None
        # 22 multi_callback_incomplete：调度次数无法说明应收多少次、缺哪一条，重放可能重复消费已处理的结果。
        if kind == "MULTIPLE_CALLBACK":
            return "multi_callback_incomplete", _("多次回调等待超时，核对预期数量和已消费记录"), None


def _analyze(root_id: str, stuck_seconds: int) -> tuple[str, list[DiagnosticRow]]:  # noqa: C901
    # 本方法只读取现场并生成建议。消息丢失是根据状态推断，超时本身不能证明任务已停止。
    # 1. 读取节点定义，并固定本轮分析时间，避免同一批进程使用不同的超时判断基准。
    _validate_threshold(stuck_seconds)
    runtime = BambooDjangoRuntime()
    now = timezone.now()
    cutoff = now - timedelta(seconds=stuck_seconds)
    # 2. 查询所有进程并按 ID 排序；已退出的子进程也要保留，用来判断并行分支是否结束。
    processes = list(Process.objects.filter(root_pipeline_id=root_id).order_by("id"))
    # 预先建立“父进程 -> 子进程列表”映射，后续直接取用，避免为每个父进程遍历全部记录。
    children = defaultdict(list)
    for process in processes:
        children[process.parent_id].append(process)
    # 新增 case 18：只补查死亡进程指向的运行中节点，避免为每条正常历史分支单独查询。
    dead_nodes = {p.current_node_id for p in processes if p.dead and p.last_heartbeat <= cutoff}
    dead_running = (
        set(
            State.objects.filter(root_id=root_id, node_id__in=dead_nodes, name=states.RUNNING).values_list(
                "node_id", flat=True
            )
        )
        if dead_nodes
        else set()
    )
    rows = []
    pending_fork_children = set()
    for process in processes:
        if process.dead and process.current_node_id not in dead_running:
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
        if process.dead and node_type != NodeType.ServiceActivity:
            continue
        case = None
        finding = None
        if is_stale and not process.suspended:
            try:
                finding = _new_case(
                    runtime, process, node, node_state, schedule, pipeline_stack, child_processes, processes, cutoff
                )
            except (
                ObjectDoesNotExist,
                MultipleObjectsReturned,
                AttributeError,
                IndexError,
                KeyError,
                ValueError,
            ) as exc:
                finding = ("inconsistent_metadata", _("流程元数据不完整：{}").format(exc), None)
        if finding:
            case, reason, action = finding
            if action:
                # 新增恢复只处理运行中的单次执行链，暂停、冻结、重入或归属不明时降级为人工。
                if (
                    not pipeline_stack
                    or pipeline_stack[0] != root_id
                    or process.frozen
                    or (case != "duplicate_stack" and len(set(pipeline_stack)) != len(pipeline_stack))
                    or (node_state and node.parent_pipeline_id != node_state.parent_id)
                    or (process.need_ack > 0 and action[0] != "repair_ack")
                    or (node_state and (node_state.root_id != root_id or node_state.loop != 1 or node_state.retry))
                    or any(getattr(_state(owner), "name", None) != states.RUNNING for owner in pipeline_stack)
                ):
                    action = None
            verdict = _("[新增 case: {}] {}").format(case, reason)
            if not action:
                verdict += str(_("，需人工确认"))
        elif node is None:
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
        elif node_state_name == states.RUNNING:
            # 此处已排除暂停、等待汇聚和心跳未超时，服务节点由上面的调度分支处理。
            if node_type in (NodeType.EmptyStartEvent, NodeType.ConvergeGateway):
                # 引擎先写 RUNNING 再执行处理器。开始事件预渲染可重复，汇聚处理器无业务副作用。
                verdict = _("开始事件/汇聚网关停在 RUNNING，可重放")
                action = ("replay_running", process.id, process.current_node_id, parent_pipeline_id)
            elif node_type == NodeType.ParallelGateway:
                # 条件并行网关的分支取决于运行时选择，不能用静态入口集合校验。
                owned, pending, done, valid = _fork_snapshot(process, node, child_processes)
                if not owned:
                    # 本轮尚未创建子进程，更早的死子进程不参与引擎的存活分支计数。
                    verdict = _("并行网关尚未 fork，可重放")
                    action = ("replay_running", process.id, process.current_node_id, parent_pipeline_id)
                elif valid and process.need_ack == -1 and not _state(node.converge_gateway_id):
                    # 尚未进入 join 等待且汇聚节点无状态，才允许补完并行网关的收尾。
                    if done and not pending:
                        # 全部结束后直接唤醒汇聚，重放网关会重复创建分支。
                        verdict = _("分支已全部结束但未 join，唤醒汇聚网关")
                        action = ("wake_converge", process.id, node.converge_gateway_id, process.current_node_id)
                    elif pending:
                        pending_fork_children.update(child.id for child in pending)
                        # 只补发入口无状态的分支，已完成分支保留其确认计数。
                        verdict = _("完整分支集合中存在未开始分支，补发分支")
                        action = ("resume_fork", process.id, process.current_node_id, parent_pipeline_id)
                else:
                    verdict = _("并行分支状态不一致，需人工确认")
            elif node_type == NodeType.SubProcess:
                start_id = node.start_event_id
                start_state = _state(start_id)
                count = pipeline_stack.count(process.current_node_id)
                verdict = _("子流程栈异常或内部节点已有状态，需人工确认")
                if count == 0 and start_state is None:
                    # 尚未压栈且开始事件未启动，可以重放以补完上下文注入和压栈。
                    verdict = _("子流程尚未压栈，可重放")
                    action = ("replay_running", process.id, process.current_node_id, parent_pipeline_id)
                elif count == 1 and pipeline_stack[-1] == process.current_node_id:
                    # 已在栈顶时只推进内部开始事件，避免再次压入同一个子流程。
                    start = runtime.get_node(start_id)
                    if start.target_nodes and not _state(start.target_nodes[0]):
                        # 后继无状态才允许恢复入口，避免内部业务已启动时重走入口。
                        if start_state is None:
                            verdict = _("子流程已压栈，推进开始事件")
                            action = ("execute", process.id, start_id, process.current_node_id)
                        elif start_state.name == states.RUNNING and start.type == NodeType.EmptyStartEvent:
                            verdict = _("子流程已压栈，重放开始事件")
                            action = ("replay_running", process.id, start_id, process.current_node_id)
        # 判断结束后统一组装结果。schedule 使用调度对象 ID，wake_converge 使用原并行网关 ID。
        rows.append(
            dict(
                pid=process.id,
                case=case,
                dead=process.dead,
                version=getattr(node_state, "version", None),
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
    # 子进程也超时时，入口补发由父进程统一负责，避免同一批恢复重复派发。
    for row in rows:
        if row["pid"] in pending_fork_children and row["action"] and row["action"][0] == "execute":
            row["action"] = None
            row["verdict"] = _("未开始分支由父进程 resume_fork 统一补发")
    return root_id, rows


def diagnose(any_id: str, stuck_seconds: int = 600, *, output: Output = print) -> list[DiagnosticRow]:
    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    root_state = _state(root_id)
    alive = sum(not row["dead"] for row in rows)
    output(f"root={root_id} state={root_state.name if root_state else None} alive_process={alive}")
    if root_state and root_state.name == states.RUNNING and not alive:
        output(_("!! 根流程 RUNNING 但没有任何存活进程，状态已不一致，需人工处理"))
    for row in rows:
        output(json.dumps(row, ensure_ascii=False, default=str))
    return rows


def summary(any_id: str, stuck_seconds: int = 600, *, output: Output = print) -> list[DiagnosticRow]:
    from collections import Counter

    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    output(f"root={root_id} alive_process={sum(not row['dead'] for row in rows)}")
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


@transaction.atomic
def _claim_new_case(row, root_id, stuck_seconds):
    """新增 case 恢复：锁定现场复判，事务提交后再由调用方派发，避免重复领取。"""
    kind, pid, target, parent = row["action"]
    process = Process.objects.select_for_update().filter(id=pid, root_pipeline_id=root_id).first()
    if (
        not process
        or process.dead
        or process.last_heartbeat != row["heartbeat"]
        or process.current_node_id != row["node"]
    ):
        return False
    if kind == "repair_ack":
        list(Process.objects.select_for_update().filter(parent_id=pid).values_list("id", flat=True))
    if process.current_node_id:
        state = State.objects.select_for_update().filter(node_id=process.current_node_id).first()
        if not state or state.version != row["version"] or state.name != row["state"]:
            return False
    _, latest = _analyze(root_id, stuck_seconds)
    if not any(
        item["pid"] == pid
        and item["case"] == row["case"]
        and item["action"] == row["action"]
        and item["ack"] == row["ack"]
        for item in latest
    ):
        return False
    # 记录已领取的目标，发送中断后可在下次超时按 READY 或未开始节点继续补发。
    fields = {"current_node_id": target, "last_heartbeat": timezone.now()}
    if kind == "repair_ack":
        fields.update(ack_num=0, need_ack=-1)
    elif kind == "deduplicate_stack":
        fields["pipeline_stack"] = json.dumps(json.loads(process.pipeline_stack)[:-1])
    elif kind == "replay_running":
        if (
            State.objects.filter(node_id=target, version=row["version"], name=states.RUNNING).update(name=states.READY)
            != 1
        ):
            return False
    elif kind not in ("start_root", "advance_subprocess"):
        return False
    Process.objects.filter(id=pid).update(**fields)
    return True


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
    if process.suspended or process.need_ack > 0:
        return False
    if kind in ("replay_running", "wake_converge", "resume_fork"):
        current = _state(process.current_node_id)
        if not current or current.name != states.RUNNING:
            return False
        # 原诊断已确认超时。复查时重新应用相同规则，核对心跳及完整动作是否仍匹配。
        _, rows = _analyze(process.root_pipeline_id, 1)
        return any(
            candidate["pid"] == process_id
            and candidate["heartbeat"] == row["heartbeat"]
            and candidate["action"] == row["action"]
            for candidate in rows
        )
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
    """默认预览，支持白名单内的恢复动作。强制失败候选仅供人工核查。"""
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
        if not dry_run and not (_claim_new_case(row, root_id, stuck_seconds) if row.get("case") else _unchanged(row)):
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
        if kind == "execute" or row.get("case"):
            # 4. 补发分析选出的目标节点，可能是当前节点、后继或汇聚节点。
            # action_parameter 是所属流程 ID，不把“已完成业务节点”一律重新执行。
            runtime.execute(
                process_id=process_id,
                node_id=node_id,
                root_pipeline_id=root_id,
                parent_pipeline_id=action_parameter,
            )
        elif kind == "replay_running":
            # 引擎会忽略 RUNNING 节点的补发，且状态接口不允许 RUNNING 回到 READY。
            updated = State.objects.filter(node_id=node_id, name=states.RUNNING).update(name=states.READY)
            if updated != 1:
                raise RuntimeError(f"reset READY failed: {node_id}")
            runtime.execute(
                process_id=process_id,
                node_id=node_id,
                root_pipeline_id=root_id,
                parent_pipeline_id=action_parameter,
            )
        elif kind in ("wake_converge", "resume_fork"):
            # 动作元组未保存分支集合，改状态前再次读取并校验，避免使用过期计数。
            process = Process.objects.get(id=process_id)
            gateway_id = action_parameter if kind == "wake_converge" else node_id
            node = runtime.get_node(gateway_id)
            owned, pending, done, valid = _fork_snapshot(
                process, node, list(Process.objects.filter(parent_id=process_id))
            )
            if (
                not valid
                or not owned
                or process.need_ack != -1
                or _state(node.converge_gateway_id)
                or (kind == "wake_converge" and pending)
                or (kind == "resume_fork" and not pending)
            ):
                raise RuntimeError(f"fork recovery aborted: {process_id}")
            gateway_state = _state(gateway_id)
            runtime.set_state(
                node_id=gateway_id,
                version=gateway_state.version,
                to_state=states.FINISHED,
                set_archive_time=True,
            )
            if kind == "wake_converge":
                runtime.execute(
                    process_id=process_id,
                    node_id=node_id,
                    root_pipeline_id=root_id,
                    parent_pipeline_id=json.loads(process.pipeline_stack)[-1],
                )
            else:
                # join 会清零已累加的 ack，直接恢复已完成数和总分支数，以便父进程等齐。
                Process.objects.filter(id=process_id).update(ack_num=len(done), need_ack=len(owned))
                for child in pending:
                    runtime.execute(
                        process_id=child.id,
                        node_id=child.current_node_id,
                        root_pipeline_id=root_id,
                        parent_pipeline_id=json.loads(child.pipeline_stack)[-1],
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
    # 新增 case 18：窗口内也查死亡进程关联的 RUNNING 节点，避免整条流程无活进程时漏扫。
    # 同一根流程可能有很多并行进程，不能因此重复分析和恢复同一流程。
    roots = set(
        Process.objects.filter(dead=False, last_heartbeat__range=(start_at, end_at),).values_list(
            "root_pipeline_id",
            flat=True,
        )
    )
    roots.update(
        Process.objects.filter(
            dead=True,
            last_heartbeat__range=(start_at, end_at),
            current_node_id__in=State.objects.filter(name=states.RUNNING).values("node_id"),
        ).values_list("root_pipeline_id", flat=True)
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
        # 新增 case 按结构化标识识别，旧规则兼容原有中文提示。
        manual_rows = [row for row in rows if not row["action"] and (row["case"] or "人工" in row["verdict"])]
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
            for row in rows:
                if row["case"] and row["action"]:
                    output(f"    [{row['action'][0]}] process={row['pid']} node={row['node']} {row['verdict']}")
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
        # 2. 只有计划中的全部动作都在安全恢复白名单中，才允许交给 recover。
        # 混有 forced_fail 或其他类型时整条流程跳过，不仅仅跳过其中某个节点。
        if set(action_counts) <= set(SAFE_RECOVERY_KINDS):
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
