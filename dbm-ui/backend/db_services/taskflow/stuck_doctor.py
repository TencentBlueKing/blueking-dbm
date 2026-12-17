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
from datetime import datetime, timedelta

from bamboo_engine import states
from bamboo_engine.eri import NodeType, ScheduleType
from bamboo_engine.utils.string import unique_id
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from pipeline.eri.models import ExecutionHistory, Node, Process, Schedule, State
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
    if not pipeline_stack:
        return _("找不到流程的执行位置，需人工确认结束步骤是否完成"), None
    if owner_pipeline_id == root_id:
        # 根流程仍在栈顶且 RUNNING，说明只完成了结束事件，重放可补完根流程收尾。
        if owner_pipeline_state_name == states.RUNNING and is_stack_top:
            return (
                _("主流程已执行最后一步，但仍显示运行中，可重新处理结束步骤"),
                ("execute", process.id, process.current_node_id, owner_pipeline_id),
            )
        # 根流程已完成等其他组合不自动重放，防止重复触发单据完成回调。
        return (
            _("主流程状态为 {owner_pipeline_state_name}，执行程序仍未退出，需人工确认单据状态").format(
                owner_pipeline_state_name=owner_pipeline_state_name
            ),
            None,
        )
    if is_stack_top and owner_pipeline_state_name == states.RUNNING:
        # 子流程尚未完成且没有出栈，重放结束事件不会弹错父流程。
        return (
            _("子流程已执行最后一步，但仍未标记完成，可重新处理结束步骤"),
            ("execute", process.id, process.current_node_id, owner_pipeline_id),
        )
    if is_stack_top and owner_pipeline_state_name == states.FINISHED:
        # 子流程完成状态已落库，但输出回写或出栈尚未完成；先置回 RUNNING 再重放，
        # 避免 FINISHED -> FINISHED 的非法状态流转；输出回写使用可重复执行的 upsert。
        return (
            _("子流程已完成但未返回上级流程，可重新处理结束步骤"),
            ("replay_end", process.id, process.current_node_id, owner_pipeline_id),
        )
    if owner_pipeline_id not in pipeline_stack and owner_pipeline_state_name == states.FINISHED:
        # 子流程已经出栈，绝不能再次重放结束事件，否则可能多弹一层、误结束父流程。
        # 只在子流程后继没有状态记录时补发其 execute，已有记录则交由人工确认。
        owner = runtime.get_node(owner_pipeline_id)
        if len(owner.target_nodes) != 1 or owner.parent_pipeline_id != pipeline_stack[-1]:
            return _("无法确定子流程结束后该执行哪一步，需人工确认"), None
        next_node_id = owner.target_nodes[0]
        if not _state(next_node_id):
            return (
                _("子流程已完成，下一步还没开始，可重新发送启动指令"),
                ("execute", process.id, next_node_id, pipeline_stack[-1]),
            )
        return _("子流程已完成，下一步已有运行记录，需人工确认进度"), None
    return (
        _("流程结束记录与执行位置不一致，需人工核查流程 {owner_pipeline_id} 的状态 {owner_pipeline_state_name} 和路径 {pipeline_stack}").format(
            owner_pipeline_id=owner_pipeline_id,
            owner_pipeline_state_name=owner_pipeline_state_name,
            pipeline_stack=pipeline_stack,
        ),
        None,
    )


def _fork_candidates(children, targets, converge):
    # 去重时只清空废弃进程的入口，保留汇聚边界以限制迟到消息。
    return [
        child
        for child in children
        if not (child.dead and child.current_node_id == "")
        and (child.current_node_id in targets or child.destination_id == converge)
    ]


def _completed_paths(runtime, node, gateway, owned, *, lock):
    """正常汇聚已清零 ACK。逐条核对实际启动的路径与退出进程，不能只看入口或退出标记。"""
    records = State.objects.select_for_update() if lock else State.objects

    def completed(key, owner):
        state = records.filter(node_id=key).first()
        return (
            state
            and state.name == states.FINISHED
            and state.root_id == gateway.root_id
            and state.parent_id == owner
            and state.loop == 1
            and not state.retry
            and state.started_time
            and state.started_time >= gateway.started_time
        )

    tails = set()
    for child in owned:
        key = child.current_node_id
        last = runtime.get_node(key)
        if last.type == NodeType.EmptyEndEvent:
            if not completed(key, last.parent_pipeline_id):
                return False
            key = last.parent_pipeline_id
            if runtime.get_node(key).type != NodeType.SubProcess:
                return False
        if key in tails:
            return False
        tails.add(key)

    visited = set()
    for key in node.target_nodes:
        # 条件网关只创建命中的分支，不重新计算条件。
        if node.type == NodeType.ConditionalParallelGateway and not records.filter(node_id=key).first():
            continue
        while key != node.converge_gateway_id:
            if key in visited or not completed(key, gateway.parent_id):
                return False
            visited.add(key)
            step = runtime.get_node(key)
            if step.parent_pipeline_id != gateway.parent_id or len(step.target_nodes) != 1:
                return False
            if step.target_nodes == [node.converge_gateway_id]:
                if key not in tails:
                    return False
                tails.remove(key)
            key = step.target_nodes[0]
    return bool(visited) and not tails


def _fork_snapshot(runtime, process, node, children, gateway, cutoff, *, lock=False):
    """筛选本轮分支，检查其是否完整且可恢复。"""
    targets = set(node.target_nodes)
    # 按入口或汇聚目标识别本轮子进程，排除更早网关遗留的子进程。
    owned = _fork_candidates(children, targets, node.converge_gateway_id)
    if not owned:
        return owned, [], [], True
    stack = json.loads(process.pipeline_stack)
    if (
        not stack
        or not gateway
        or gateway.name not in (states.RUNNING, states.FINISHED)
        or gateway.loop != 1
        or gateway.retry
        or not gateway.started_time
        or gateway.parent_id != stack[-1]
        or gateway.root_id != process.root_pipeline_id
        or runtime.get_node(node.converge_gateway_id).type != NodeType.ConvergeGateway
    ):
        return owned, [], [], False
    joined = (
        gateway.name == states.FINISHED
        and process.need_ack == -1
        and process.ack_num == 0
        and all(child.dead for child in owned)
    )
    if not joined and (
        node.type == NodeType.ConditionalParallelGateway
        or len(owned) != len(targets)
        or {child.current_node_id for child in owned} != targets
    ):
        return owned, [], [], False
    pending, done = [], []
    for child in owned:
        # 宽选候选，再拒绝归属冲突，避免过滤掉异常分支后误判为完整集合。
        if (
            child.destination_id != node.converge_gateway_id
            or child.pipeline_stack != process.pipeline_stack
            or child.root_pipeline_id != process.root_pipeline_id
            or child.suspended
            or child.frozen
            or not gateway.started_time <= child.last_heartbeat <= cutoff
        ):
            return owned, [], [], False
        if joined:
            continue
        state = _state(child.current_node_id)
        if child.dead:
            # 入口已完成不能证明整条分支完成，只有直接通往汇聚点才可计入 ACK。
            if (
                not state
                or state.name != states.FINISHED
                or state.loop != 1
                or state.retry
                or state.parent_id != stack[-1]
                or state.root_id != process.root_pipeline_id
                or not state.started_time
                or state.started_time < gateway.started_time
                or runtime.get_node(child.current_node_id).target_nodes != [node.converge_gateway_id]
            ):
                return owned, [], [], False
            done.append(child)
        elif state is None:
            pending.append(child)
        else:
            return owned, [], [], False
    if joined:
        if not _completed_paths(runtime, node, gateway, owned, lock=lock):
            return owned, [], [], False
        return owned, [], owned, True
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
    owned = _fork_candidates(children, targets, converge)
    waiting = process.need_ack > 0
    # 2 excess_ack：正常情况下确认数达到目标时就会清零。超额可能伴随重复执行，改计数无法消除业务影响。
    if waiting and process.ack_num > process.need_ack:
        return "excess_ack", _("收到的完成通知多于分支总数，请检查是否重复通知"), None
    # 8 converge_already_started：普通并行网关先完成，再派发分支。汇聚已有状态时需排查重入或旧消息。
    if state.name == states.RUNNING and _state(converge):
        return "converge_already_started", _("分支还没分配完，汇总步骤已有运行记录"), None
    if not owned:
        # 4 join_without_children：join 用已创建的子进程设置等待数。等待数为正却找不到分支，无法推断执行进度。
        if waiting:
            return "join_without_children", _("流程在等待分支完成，但查不到本轮分支"), None
        # 9 finished_without_fork：引擎先 fork 再标记网关完成，缺少记录不能证明分支从未执行，禁止重新 fork。
        if state.name == states.FINISHED:
            return "finished_without_fork", _("分支分配显示完成，但查不到本轮分支"), None
        return None
    # 6 duplicate_fork：分支总数超出定义，或多个进程指向同一入口，可能发生了重复创建或跨轮次匹配。
    # 多节点分支可能已经离开入口，不能仅凭入口集合变化断定重复创建。
    entries = [c.current_node_id for c in owned if c.current_node_id in targets]
    if len(owned) > len(targets) or len(entries) != len(set(entries)):
        return "duplicate_fork", _("分支数量过多或重复，请核对执行记录（duplicate_fork）"), None
    # 5 partial_fork：按定义应当每个入口对应一个进程。记录偏少也可能是数据丢失，补建可能重复下发作业。
    if len(owned) < len(targets):
        return "partial_fork", _("分支记录不全，无法判断缺少的分支是否已执行"), None
    # 仍有存活分支时，父进程等待可能是正常行为，先由各子进程自己的诊断行判断是否卡住。
    if any(not c.dead for c in owned):
        return None
    branch_states = [_state(c.current_node_id) for c in owned]
    # 7 dead_branch_without_state：撤销等路径也能让进程退出。缺少末节点状态时不能将死亡等同于正常完成。
    if any(s is None for s in branch_states):
        return "dead_branch_without_state", _("分支已退出，但缺少步骤记录，无法确认是否成功"), None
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
    return case, _("所有分支均已退出，上级流程仍在等待，已收到 {}/{} 条完成通知").format(process.ack_num, process.need_ack), action


def _sub_entry_case(runtime, process, state, stack, children, start, entry):
    """只补发已入栈子流程的入口或唯一未启动后继，不重复执行子流程处理器。"""
    current = process.current_node_id
    root = process.root_pipeline_id
    ready = start.name == states.READY
    case = "sub_start_ready" if ready else "sub_start_finished"

    def blocked(reason):
        return case, reason, None

    if len(stack) < 2 or stack[-2:] != [state.parent_id, current]:
        return blocked(_("子流程的执行位置与上级流程不匹配"))
    if children:
        return blocked(_("子流程已创建分支，请核对分支进度"))
    if start.parent_id != current or start.root_id != root:
        return blocked(_("起始步骤记录的所属流程与预期不符"))
    if start.loop != 1 or start.retry:
        return blocked(_("起始步骤可能重复执行，当前为第 {} 轮，已重试 {} 次").format(start.loop, start.retry))
    target = entry.target_nodes[0]
    successor = runtime.get_node(target)
    for definition in (entry, successor):
        if definition.parent_pipeline_id != current or definition.root_pipeline_id != root:
            return blocked(_("起始步骤或下一步不属于这个子流程"))
    if State.objects.filter(parent_id=current).exclude(node_id=start.node_id).exists():
        return blocked(_("子流程中其他步骤已有运行记录"))
    if ExecutionHistory.objects.filter(node_id__in=[start.node_id, target]).exists():
        return blocked(_("起始步骤或下一步已有执行记录"))
    if Schedule.objects.filter(node_id=target).exists():
        return blocked(_("下一步已有调度记录，请核实是否已启动"))
    reason = _("子流程已准备好，可重新发送启动指令") if ready else _("起始步骤已完成，可启动下一步")
    return case, reason, ("execute", process.id, start.node_id if ready else target, current)


def _subprocess_case(runtime, process, node, state, stack, children, details):
    """新增 case 10～14：先核对流程栈和内部进度，禁止从入口重跑已启动的活动。"""
    current = process.current_node_id
    count = stack.count(current)
    start = _state(node.start_event_id)
    details.update(
        stack=stack,
        stack_top=stack[-1] if stack else None,
        start_id=node.start_event_id,
        start_state=getattr(start, "name", None),
        start_version=getattr(start, "version", None),
    )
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
        return "duplicate_stack", _("同一子流程被重复记录，请核对执行进度"), action
    # 11 sub_not_on_top：子流程上方可能还有合法的嵌套流程。截断栈会丢失其上下文，需核对实际层级。
    if count and stack[-1] != current:
        return "sub_not_on_top", _("已进入该子流程，但当前执行位置在更深一层"), None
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
        return "sub_finished_pointer_stale", _("子流程已完成，但流程仍停在这一步"), action
    if state.name != states.RUNNING:
        return None
    # 12 sub_popped_early：内部开始事件已有状态，说明子流程曾入栈。仍在运行却缺少栈帧，重放可能重复执行。
    if not count and start:
        return "sub_popped_early", _("子流程已开始，但当前执行路径中找不到它"), None
    # 13 sub_activity_started：入口记录缺失但内部有状态，或入口已完成而指针仍在子流程，都不能从头重放。
    # 入口完成只能说明可能已推进，实际业务是否下发仍需核对内部活动。
    if not start and State.objects.filter(parent_id=current).exists():
        return "sub_activity_started", _("子流程内部已有执行记录，请勿重复启动"), None
    if count:
        entry = runtime.get_node(node.start_event_id)
        details["successors"] = {key: getattr(_state(key), "name", None) for key in entry.target_nodes}
        if len(entry.target_nodes) != 1:
            return "sub_start_blocked", _("子流程起点应只连接一个步骤，实际连接了 {} 个").format(len(entry.target_nodes)), None
        target = entry.target_nodes[0]
        if details["successors"][target] is not None:
            return (
                "sub_activity_started",
                _("下一步已有运行记录，步骤 {} 的状态为 {}").format(target, details["successors"][target]),
                None,
            )
        if entry.type != NodeType.EmptyStartEvent:
            return "sub_start_blocked", _("起始步骤可能执行额外操作，不能直接重试"), None
        if start and start.name in (states.READY, states.FINISHED):
            return _sub_entry_case(runtime, process, state, stack, children, start, entry)
        if start and start.name != states.RUNNING:
            return "sub_start_blocked", _("起始步骤当前不能重新执行，状态为 {}").format(start.name), None


def _finished_subprocess_end(runtime, owner, root):
    internal = State.objects.filter(root_id=root, parent_id=owner)
    return not internal.exclude(name=states.FINISHED).exists() and any(
        runtime.get_node(node_id).type == NodeType.EmptyEndEvent
        for node_id in internal.values_list("node_id", flat=True)
    )


def _unstarted_duplicates(runtime, process, node, state, stack, children, processes, cutoff):
    """仅允许测试流程首次 fork 出两套完整、未启动的子流程。"""
    root = process.root_pipeline_id
    targets = set(node.target_nodes)
    join_id = node.converge_gateway_id
    if (
        not stack
        or stack[0] != root
        or stack[-1] != state.parent_id
        or node.root_pipeline_id != root
        or process.dead
        or process.asleep
        or process.frozen
        or process.suspended
        or process.need_ack != -1
        or process.ack_num
        or process.last_heartbeat > cutoff
        or state.name != states.RUNNING
        or not _clean_round(state)
        or not state.started_time
        or state.archived_time
        or len(targets) < 2
        or len(targets) != len(node.target_nodes)
        or len(children) != 2 * len(targets)
        or not join_id
        or join_id in targets
        or _state(join_id)
    ):
        return False
    groups = defaultdict(list)
    ids = {c.id for c in children}
    for c in children:
        if (
            c.root_pipeline_id != root
            or c.destination_id != join_id
            or c.current_node_id not in targets
            or c.dead
            or c.suspended
            or c.frozen
            or not c.asleep
            or c.ack_num
            or c.need_ack != -1
            or json.loads(c.pipeline_stack) != stack
            or not state.started_time <= c.last_heartbeat <= cutoff
        ):
            return False
        groups[c.current_node_id].append(c.id)
    if set(groups) != targets or any(len(group) != 2 for group in groups.values()):
        return False
    if any(p.parent_id in ids or (p.id not in ids and p.current_node_id in targets) for p in processes):
        return False
    if (
        Schedule.objects.filter(process_id__in=ids).exists()
        or Schedule.objects.filter(process_id=process.id).exclude(finished=True, scheduling=False).exists()
    ):
        return False
    from backend.flow.models import FlowTree
    from backend.ticket.models import Ticket

    uid = (
        FlowTree.objects.filter(root_id=root, ticket_type="FAKE_TICKET", is_expired=False)
        .values_list("uid", flat=True)
        .first()
    )
    if (
        not uid
        or not str(uid).isdecimal()
        or not Ticket.objects.filter(pk=int(uid), ticket_type="FAKE_TICKET", status="RUNNING").exists()
    ):
        return False
    join = runtime.get_node(join_id)
    if join.type != NodeType.ConvergeGateway or join.parent_pipeline_id != stack[-1] or join.root_pipeline_id != root:
        return False
    for key in targets:
        sub = runtime.get_node(key)
        if (
            sub.type != NodeType.SubProcess
            or sub.root_pipeline_id != root
            or sub.parent_pipeline_id != stack[-1]
            or list(sub.target_nodes) != [join_id]
            or _state(key)
            or _state(sub.start_event_id)
            or State.objects.filter(parent_id=key).exists()
        ):
            return False
    return True


@transaction.atomic
def _resume_duplicates(runtime, root, row, seconds):
    processes = list(Process.objects.select_for_update().filter(root_pipeline_id=root).order_by("id"))
    list(State.objects.select_for_update().filter(root_id=root).values_list("id", flat=True))
    list(
        Schedule.objects.select_for_update()
        .filter(process_id__in=[p.id for p in processes])
        .values_list("id", flat=True)
    )
    if not any(
        r["case"] == row["case"]
        and r["action"] == row["action"]
        and r["version"] == row["version"]
        and r["heartbeat"] == row["heartbeat"]
        for r in _analyze(root, seconds)[1]
    ):
        return False
    _kind, pid, key, owner = row["action"]
    keep = {}
    redundant = {}
    for child in processes:
        if child.parent_id == pid:
            if child.current_node_id in keep:
                redundant[child.id] = child.current_node_id
            else:
                keep[child.current_node_id] = child.id
    # 废弃分支不发 ACK。保留终点，避免迟到的执行消息越过汇聚点。
    logger.info(_("未启动重复分支 root=%s keep=%s retired=%s"), root, keep, redundant)
    Process.objects.filter(id__in=list(redundant)).update(dead=True, current_node_id="")
    Process.objects.filter(id=pid).update(need_ack=len(keep), ack_num=0, asleep=True, last_heartbeat=timezone.now())
    Process.objects.filter(id__in=list(keep.values())).update(last_heartbeat=timezone.now())
    runtime.set_state(node_id=key, version=row["version"], to_state=states.FINISHED, set_archive_time=True)
    for target, child_id in keep.items():
        transaction.on_commit(
            lambda target=target, child_id=child_id: runtime.execute(
                process_id=child_id, node_id=target, root_pipeline_id=root, parent_pipeline_id=owner
            )
        )
    return True


def _finished_duplicate_fork(runtime, process, node, state, stack, children, processes, cutoff):
    """仅放行测试画布根网关：重复进程均退出，且每条逻辑分支都有独立的完成证据。"""
    root = process.root_pipeline_id
    targets = set(node.target_nodes)
    converge = node.converge_gateway_id
    # 只处理 fork 后未 join 的首次运行。ACK 只能证明收到多少次退出通知，
    # 不能证明哪些分支完成；历史网关留下的其他直属进程也会使本次判定失败。
    if (
        process.parent_id != -1
        or stack != [root]
        or process.frozen
        or process.asleep
        or process.need_ack != -1
        or process.ack_num != len(children)
        or state.name != states.RUNNING
        or state.loop != 1
        or state.retry
        or not state.started_time
        or state.parent_id != root
        or node.root_pipeline_id != root
        or len(targets) < 2
        or len(targets) != len(node.target_nodes)
        or len(children) <= len(targets)
        or not converge
        or converge in targets
    ):
        return False

    return _completed_root_branches(runtime, process, node, state, stack, children, processes, cutoff, duplicate=True)


def _nested_ack_ready(runtime, process, node, state, stack, children, processes, cutoff):
    """根网关已 join，嵌套子流程退出后进程指针停在内部结束事件。"""
    count = len(node.target_nodes)
    root = process.root_pipeline_id
    if (
        process.parent_id != -1
        or stack != [root]
        or not process.asleep
        or process.dead
        or not 0 <= process.ack_num < process.need_ack == count
        or len(children) != count
        or count < 2
        or len(set(node.target_nodes)) != count
        or not node.converge_gateway_id
        or node.converge_gateway_id in node.target_nodes
        or state.name != states.FINISHED
        or not state.started_time
        or not state.archived_time
        or state.parent_id != root
        or node.root_pipeline_id != root
    ):
        return False
    return _completed_root_branches(runtime, process, node, state, stack, children, processes, cutoff, duplicate=False)


def _completed_root_branches(  # noqa: C901
    runtime, process, node, state, stack, children, processes, cutoff, *, duplicate
):
    root = process.root_pipeline_id
    targets = set(node.target_nodes)
    converge = node.converge_gateway_id
    # 不能只检查直属子进程。禁止仍有活跃、暂停、冻结或近期有心跳的进程，
    # 也不允许把另一轮分支、仍未出栈的子流程算作本轮完成。
    if any(
        p.suspended or p.frozen or p.last_heartbeat > cutoff or (p.id != process.id and not p.dead) for p in processes
    ) or any(
        c.destination_id != converge or json.loads(c.pipeline_stack) != stack or c.last_heartbeat < state.started_time
        for c in children
    ):
        return False

    from backend.flow.models import FlowTree
    from backend.ticket.models import Ticket

    # 重复进程可能执行过同一业务。只对可核实的 FAKE_TICKET 开放，生产单据仍转人工。
    uid = (
        FlowTree.objects.filter(root_id=root, is_expired=False, ticket_type="FAKE_TICKET")
        .values_list("uid", flat=True)
        .first()
    )
    if (
        not uid
        or not str(uid).isdecimal()
        or not Ticket.objects.filter(pk=int(uid), ticket_type="FAKE_TICKET", status="RUNNING").exists()
    ):
        return False
    join = runtime.get_node(converge)
    if (
        join.type != NodeType.ConvergeGateway
        or join.root_pipeline_id != root
        or join.parent_pipeline_id != root
        or len(join.target_nodes) != 1
        or _state(converge)
        or _state(join.target_nodes[0])
    ):
        return False
    schedules = Schedule.objects.filter(process_id__in=[p.id for p in processes])
    if schedules.filter(scheduling=True).exists() or schedules.filter(finished=False, expired=False).exists():
        return False

    # 批量读取状态和定义。根流程及异常网关之外的节点必须已正常结束且静默超过阈值。
    # 排除重试、跳过、忽略错误以及有执行历史的现场，避免把旧版本的结束事件当作证据。
    snapshot = {s.node_id: s for s in State.objects.filter(root_id=root)}
    if root not in snapshot or process.current_node_id not in snapshot:
        return False
    if ExecutionHistory.objects.filter(node_id__in=list(snapshot)).exists():
        return False
    definitions = {}
    for key, raw in Node.objects.filter(node_id__in=list(snapshot)).values_list("node_id", "detail"):
        if key in definitions:
            return False
        definitions[key] = json.loads(raw)
    for key, st in snapshot.items():
        if st.loop != 1 or st.retry or st.skip or st.error_ignored or not st.started_time:
            return False
        if key == root or (duplicate and key == process.current_node_id):
            if st.name != states.RUNNING or st.archived_time:
                return False
            continue
        detail = definitions.get(key)
        if (
            st.name != states.FINISHED
            or not st.archived_time
            or st.archived_time > cutoff
            or not detail
            or detail["root_pipeline_id"] != root
            or detail["parent_pipeline_id"] != st.parent_id
        ):
            return False
        # 仅允许测试定时器和结构节点，其他业务组件即使显示完成也不推断其副作用安全。
        if detail["type"] == "ServiceActivity":
            if detail.get("code") != "sleep_timer":
                return False
        elif detail["type"] not in {
            "EmptyStartEvent",
            "EmptyEndEvent",
            "SubProcess",
            "ParallelGateway",
            "ConvergeGateway",
        }:
            return False

    # 2025 的四个进程中，两条停在各自的 EmptyEndEvent，另两条只指向尚未启动的汇聚点。
    # 后者不算完成证据。必须恰好为每个入口找到一个独立结束事件，禁止用重复 ACK 补缺。
    completed = set()
    for child in children:
        end_id = child.current_node_id
        if end_id == converge:
            continue
        end = snapshot.get(end_id)
        if not end or definitions[end_id]["type"] != "EmptyEndEvent":
            return False
        entry = end.parent_id
        if entry not in targets or entry in completed or entry not in snapshot:
            return False
        branch = snapshot[entry]
        detail = definitions[entry]
        if (
            detail["type"] != "SubProcess"
            or branch.parent_id != root
            or list(detail["targets"].values()) != [converge]
            or branch.started_time < state.started_time
            or not branch.started_time <= end.started_time <= end.archived_time <= branch.archived_time
        ):
            return False
        completed.add(entry)
    return completed == targets


def _new_case(runtime, process, node, state, schedule, stack, children, processes, cutoff, details):  # noqa: C901
    """新增扫描 case 1～22，返回场景标识、判断依据和可选恢复动作。"""
    current = process.current_node_id
    # 18 dead_process_running_activity：调用方已筛出死亡且关联 RUNNING 服务节点的进程。
    # worker 退出本身不会设置 dead，需排查撤销、旧轮次或并发推进，并核实外部作业结果。
    if process.dead:
        return "dead_process_running_activity", _("执行程序已退出，但步骤仍显示运行中，请核实外部任务结果"), None
    if not current:
        return "missing_pointer", _("流程没有记录当前步骤，请核对是否已启动"), _first_start(runtime, process, stack, processes)
    if not node or not state:
        return None
    if node.type == NodeType.ParallelGateway and state.name in (states.RUNNING, states.FINISHED):
        finding = _gateway_case(runtime, process, node, state, children, stack, cutoff)
        if finding and finding[0] == "lost_ack" and not finding[2]:
            if _nested_ack_ready(runtime, process, node, state, stack, children, processes, cutoff):
                return (
                    "nested_lost_ack",
                    _("子流程都已完成，但上级流程未收到全部通知，可补齐记录并继续"),
                    ("repair_ack", process.id, node.converge_gateway_id, process.root_pipeline_id),
                )
        if not finding or finding[0] != "duplicate_fork":
            return finding
        try:
            if _unstarted_duplicates(runtime, process, node, state, stack, children, processes, cutoff):
                return (
                    "duplicate_fork_unstarted",
                    _("同一组分支被创建了两次，均未启动，可为每个分支只保留一份并启动"),
                    ("resume_fork", process.id, process.current_node_id, stack[-1]),
                )
            safe = _finished_duplicate_fork(runtime, process, node, state, stack, children, processes, cutoff)
        except (ObjectDoesNotExist, MultipleObjectsReturned, AttributeError, KeyError, TypeError, ValueError):
            # 元数据缺损也要保留原 duplicate_fork，避免失去整棵子树的禁止补发保护。
            return finding
        if safe:
            # 复用既有 repair_ack 白名单和父进程派发路径，绝不重建分支或重放子流程。
            return (
                "duplicate_fork_all_finished",
                _("重复分支均已退出，子流程都已完成，可修复上级流程的进度并继续"),
                ("repair_ack", process.id, node.converge_gateway_id, process.root_pipeline_id),
            )
        return finding
    if process.need_ack > 0:
        return None
    if node.type == NodeType.SubProcess and state.name in (states.RUNNING, states.FINISHED):
        return _subprocess_case(runtime, process, node, state, stack, children, details)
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
            return "end_running", _("流程停在结束步骤，尚未完成收尾"), action
        # 16 end_popped_early：正常持久化出栈前所属流程应已完成。此时重放结束事件可能误弹父流程。
        if state.name == states.FINISHED and state.parent_id not in stack:
            owner = _state(state.parent_id)
            if owner and owner.name == states.RUNNING:
                return "end_popped_early", _("最后一步已完成，但流程退出后仍显示运行中"), None
    if node.type != NodeType.ServiceActivity:
        return None
    # 19 finished_pointer_stale：引擎先移动进程指针再写后继状态。后继已有记录时补发可能导致重入。
    if state.name == states.FINISHED and node.target_nodes and _state(node.target_nodes[0]):
        return "finished_pointer_stale", _("当前步骤已完成且下一步已有记录，请检查是否重复执行"), None
    # 新增 case 20～22：等待回调也可能是正常人工等待，心跳无法证明回调丢失或尚未被消费。
    if state.name == states.RUNNING and schedule and not schedule.expired and not schedule.finished:
        kind = SCHEDULE_TYPE.get(schedule.type, schedule.type)
        # 20 poll_version_mismatch：重试或重入会刷新版本，旧调度可能引用上一轮作业，不能用于本轮轮询。
        if kind == "POLL" and schedule.version != state.version:
            return "poll_version_mismatch", _("定时检查记录与当前步骤版本不符，不能沿用旧记录"), None
        if (
            kind == "POLL"
            and not schedule.scheduling
            and getattr(node, "code", None) == "sleep_timer"
            and schedule.schedule_times > 0
        ):
            outputs = runtime.get_execution_data_outputs(current)
            eta = outputs.get("timing_time") if isinstance(outputs, dict) else None
            if not isinstance(eta, datetime) or timezone.is_naive(eta):
                return "timer_unknown", _("无法确认定时任务的唤醒时间，请人工核查"), None
            if eta >= min(cutoff, timezone.now() - timedelta(seconds=600)):
                return None, _("定时任务仍在等待或刚到唤醒时间，请稍后再查"), None
        if kind == "POLL" and schedule.scheduling:
            # scheduling 没有持有者或租期。只允许重入无业务副作用的定时器，不能仅凭心跳解业务锁。
            safe = (
                node.code == "sleep_timer"
                and process.asleep
                and process.last_heartbeat <= timezone.now() - timedelta(seconds=600)
                and schedule.process_id == process.id
                and schedule.schedule_times > 0
                and stack
                and state.parent_id == stack[-1]
                and not any(not child.dead for child in children)
            )
            if not safe:
                return "stale_poll_lock", _("定时检查一直被占用，无法确认上次检查是否已结束"), None
            # 到点唤醒先加锁后更新心跳。按计划唤醒时间再留出完整超时窗口，领取时也会重新检查。
            outputs = runtime.get_execution_data_outputs(current)
            eta = outputs.get("timing_time") if isinstance(outputs, dict) else None
            if not isinstance(eta, datetime) or timezone.is_naive(eta):
                return "stale_poll_lock", _("无法核实定时任务的唤醒时间，保留调度锁"), None
            if eta >= min(cutoff, timezone.now() - timedelta(seconds=600)):
                return "stale_poll_lock", _("定时任务尚未到期或仍在正常唤醒时段，暂不解锁"), None
            return (
                "stale_poll_lock",
                _("定时器一直被占用，可解除占用并恢复定时检查"),
                ("schedule", process.id, current, schedule.id),
            )
        # 21 callback_lost：外部尚未回调与回调落库后消息丢失都可能表现为等待，不能凭超时构造回调结果。
        if kind == "CALLBACK":
            return "callback_lost", _("等待结果超时，请核实是否仍需人员操作或外部系统未返回结果"), None
        # 22 multi_callback_incomplete：调度次数无法说明应收多少次、缺哪一条，重放可能重复消费已处理的结果。
        if kind == "MULTIPLE_CALLBACK":
            return "multi_callback_incomplete", _("等待多条结果超时，请核对需要和已收到的结果数量"), None


def _block_duplicate_fork_descendants(rows, children):
    """重复分支无法可靠归属时，保留诊断证据，撤销整棵异常子树的恢复建议。"""
    # 同一入口的不同进程可能共享节点状态。即便单看某个子进程符合 execute、
    # schedule 或 advance_subprocess 的条件，补发仍可能造成业务重复执行或重复 ACK。
    # 等所有进程完成判定再处理，避免依赖父子进程的返回顺序。
    unsafe = {row["pid"] for row in rows if row["case"] in ("unsafe_fork", "partial_fork", "inconsistent_metadata")}
    pending = [row["pid"] for row in rows if row["case"] in ("duplicate_fork", "duplicate_fork_unstarted")]
    pending.extend(unsafe)
    if not pending:
        return

    # 用完整的进程父子关系向下遍历，不能只遍历诊断行。已结束的中间进程可能
    # 没有诊断行，但它的后代仍可能存活。记录来源 PID 便于定位，并防止异常环路。
    blocked = {pid: pid for pid in pending}
    while pending:
        pid = pending.pop()
        for child in children.get(pid, ()):
            if child.id not in blocked:
                blocked[child.id] = blocked[pid]
                pending.append(child.id)

    for row in rows:
        ancestor = blocked.get(row["pid"])
        if ancestor is None:
            continue
        if row["pid"] == ancestor and row["case"] == "duplicate_fork_unstarted":
            continue
        # 取消所有动作，不改原 case、节点状态或异常证据。其他并行子树仍可正常恢复。
        row["action"] = None
        if row["pid"] != ancestor:
            if ancestor in unsafe:
                row["verdict"] = _("上级分支状态不一致，需人工确认。原诊断：{}").format(row["verdict"])
                continue
            row["verdict"] = _("上级流程 {pid} 可能重复创建了分支，需人工确认，暂不自动恢复（duplicate_fork）。原诊断为“{reason}”").format(
                pid=ancestor, reason=row["verdict"]
            )


def _clean_round(state):
    return state and state.loop == 1 and not (state.retry or state.skip or state.error_ignored)


def _subprocess_completed(runtime, node, state, snapshot):
    """要求子流程的完整可达图均已完成，且唯一空结束事件早于外部后继。"""
    if len(node.target_nodes) != 1:
        return False
    successor = snapshot.get(list(node.target_nodes)[0])
    if not successor or not successor.started_time or not state.started_time:
        return False
    direct = {s.node_id for s in snapshot.values() if s.parent_id == state.node_id}
    pending, visited, ends = [node.start_event_id], set(), []
    while pending:
        key = pending.pop()
        if key in visited:
            continue
        if key not in direct:
            return False
        visited.add(key)
        item = snapshot[key]
        if (
            not _clean_round(item)
            or item.name != states.FINISHED
            or not item.started_time
            or not item.archived_time
            or not state.started_time <= item.started_time <= item.archived_time <= successor.started_time
        ):
            return False
        child = runtime.get_node(key)
        if child.parent_pipeline_id != state.node_id or child.root_pipeline_id != state.root_id:
            return False
        if key == node.start_event_id and child.type != NodeType.EmptyStartEvent:
            return False
        if not child.target_nodes:
            if child.type != NodeType.EmptyEndEvent:
                return False
            ends.append(item)
        pending.extend(child.target_nodes)
    return (
        visited == direct
        and len(ends) == 1
        and all(snapshot[key].archived_time <= ends[0].archived_time for key in direct)
    )


def _completion_bound(node, state, snapshot, schedules=(), runtime=None, *, allow_locked=False):
    """只在同轮完成证据齐全时返回完成时间上界，绝不重跑节点。"""
    if not _clean_round(state) or not state.started_time or state.archived_time or state.name != states.RUNNING:
        return None
    owner = snapshot.get(state.parent_id)
    if not _clean_round(owner) or owner.name != states.FINISHED or not owner.archived_time:
        return None
    if not owner.started_time or not owner.started_time <= state.started_time <= owner.archived_time:
        return None
    targets = list(node.target_nodes)
    if node.type == NodeType.ServiceActivity:
        if (
            len(schedules) != 1
            or len(targets) != 1
            or getattr(node, "code", None) != "sleep_timer"
            or getattr(node, "error_ignorable", True)
        ):
            return None
        poll = schedules[0]
        if not (
            poll.version == state.version
            and SCHEDULE_TYPE.get(poll.type) == "POLL"
            and poll.finished
            and not poll.expired
            and (allow_locked or not poll.scheduling)
            and poll.schedule_times > 0
        ):
            return None
    elif schedules:
        return None
    elif node.type == NodeType.SubProcess:
        if not runtime or not _subprocess_completed(runtime, node, state, snapshot):
            return None
    elif node.type == NodeType.EmptyEndEvent:
        return None if targets else owner.archived_time
    elif node.type == NodeType.ParallelGateway and targets:
        targets.append(node.converge_gateway_id)
    elif node.type != NodeType.EmptyStartEvent or len(targets) != 1:
        return None
    evidence = [snapshot.get(key) for key in targets]
    if not all(
        _clean_round(item)
        and item.name == states.FINISHED
        and item.parent_id == state.parent_id
        and item.started_time
        and item.archived_time
        and state.started_time <= item.started_time <= item.archived_time <= owner.archived_time
        for item in evidence
    ):
        return None
    return min(item.started_time for item in evidence)


def _finished_rows(root, processes, cutoff, lock=False):
    """终态残留可能已不在任何进程指针上，按根流程读取状态和调度。"""
    from backend.flow.models import FlowTree
    from backend.ticket.models import Ticket

    def records(model):
        return model.objects.select_for_update() if lock else model.objects

    snapshot = {s.node_id: s for s in records(State).filter(root_id=root)}
    terminal = snapshot.get(root)
    if not terminal or terminal.name != states.FINISHED:
        return []
    by_pid = {p.id: p for p in processes}
    anchor = next((p for p in processes if p.parent_id == -1), None)
    if not anchor:
        return []
    pending = [s for s in snapshot.values() if s.name == states.RUNNING]
    schedules = records(Schedule).filter(process_id__in=list(by_pid))
    locks = list(schedules.filter(finished=True, scheduling=True))
    if not pending and not locks:
        return []
    uid = (
        records(FlowTree)
        .filter(root_id=root, is_expired=False, ticket_type="FAKE_TICKET")
        .values_list("uid", flat=True)
        .first()
    )
    safe = (
        uid
        and str(uid).isdecimal()
        and records(Ticket).filter(pk=int(uid), ticket_type="FAKE_TICKET", status="SUCCEEDED").exists()
        and _clean_round(terminal)
        and terminal.archived_time
        and terminal.archived_time <= cutoff
        and all(p.dead and p.last_heartbeat <= cutoff for p in processes)
        and not schedules.filter(finished=False, expired=False).exists()
    )
    runtime = BambooDjangoRuntime()
    rows = []

    def add(state, schedule=None):
        process = by_pid[schedule.process_id] if schedule else anchor
        key = schedule.node_id if schedule else state.node_id
        action = None
        case = "finished_schedule_locked" if schedule else "finished_root_running_node"
        reason = _("检查已完成，但仍显示占用中") if schedule else _("流程已完成，但仍有步骤显示运行中")
        try:
            node = runtime.get_node(key)
        except (ObjectDoesNotExist, MultipleObjectsReturned, KeyError, ValueError, TypeError):
            node = None
        if (
            safe
            and node
            and _clean_round(state)
            and node.root_pipeline_id == root
            and node.parent_pipeline_id == state.parent_id
        ):
            if schedule:
                if (
                    state.name == states.FINISHED
                    and state.archived_time
                    and state.archived_time <= cutoff
                    and schedule.version == state.version
                    and not schedule.expired
                    and SCHEDULE_TYPE.get(schedule.type) == "POLL"
                    and node.type == NodeType.ServiceActivity
                ):
                    action = ("clear_finished_lock", process.id, key, schedule.id)
            else:
                polls = list(schedules.filter(node_id=key))
                try:
                    bound = _completion_bound(node, state, snapshot, polls, runtime, allow_locked=True)
                except (ObjectDoesNotExist, MultipleObjectsReturned, AttributeError, KeyError, TypeError, ValueError):
                    bound = None
                if bound and bound <= terminal.archived_time:
                    kind = "finish_service" if node.type == NodeType.ServiceActivity else "finish_control"
                    if polls and polls[0].scheduling:
                        case = "finished_service_locked"
                        reason = _("检查已完成，但步骤仍显示运行中，检查仍被占用")
                        process = by_pid[polls[0].process_id]
                        schedule = polls[0]
                    action = (kind, process.id, key, bound.isoformat())
        rows.append(
            dict(
                pid=process.id,
                parent=process.parent_id,
                dead=process.dead,
                asleep=process.asleep,
                ack=f"{process.ack_num}/{process.need_ack}",
                heartbeat=process.last_heartbeat,
                idle=int((timezone.now() - process.last_heartbeat).total_seconds()),
                node=key,
                type=node.type.value if node else None,
                name=getattr(node, "name", None),
                state=state.name if state else None,
                version=state.version if state else None,
                schedule=(SCHEDULE_TYPE.get(schedule.type), True, schedule.schedule_times) if schedule else None,
                subprocess=None,
                case=case,
                action=action,
                verdict=_("{}，仅修正记录，不重新执行任务").format(reason) if action else _("{}，需人工确认").format(reason),
            )
        )

    for state in pending:
        add(state)
    for schedule in locks:
        if not any(r["case"] == "finished_service_locked" and r["node"] == schedule.node_id for r in rows):
            add(snapshot.get(schedule.node_id), schedule)
    return rows


@transaction.atomic
def _repair_finished(root, row, stuck_seconds):
    processes = list(Process.objects.select_for_update().filter(root_pipeline_id=root).order_by("id"))
    latest = _finished_rows(root, processes, timezone.now() - timedelta(seconds=stuck_seconds), lock=True)
    if not any(
        r["action"] == row["action"] and r["version"] == row["version"] and r["case"] == row["case"] for r in latest
    ):
        return False
    kind, pid, key, extra = row["action"]
    if kind == "clear_finished_lock":
        return (
            Schedule.objects.filter(
                pk=extra, process_id=pid, node_id=key, version=row["version"], finished=True, scheduling=True
            ).update(scheduling=False)
            == 1
        )
    if row["case"] == "finished_service_locked":
        if (
            Schedule.objects.filter(
                process_id=pid, node_id=key, version=row["version"], finished=True, scheduling=True, expired=False
            ).update(scheduling=False)
            != 1
        ):
            raise RuntimeError(_("调度锁发生变化，回滚联合修复"))
    updated = (
        State.objects.filter(
            root_id=root, node_id=key, version=row["version"], name=states.RUNNING, archived_time__isnull=True
        ).update(name=states.FINISHED, archived_time=extra)
        == 1
    )
    if not updated and row["case"] == "finished_service_locked":
        raise RuntimeError(_("节点状态发生变化，回滚联合修复"))
    if updated:
        from backend.flow.models import FlowNode

        # 只同步同一轮的展示记录，不触发流程结束信号或覆盖其他版本。
        FlowNode.objects.filter(
            root_id=root, node_id=key, version_id=row["version"], status=states.RUNNING, is_expired=False
        ).update(status=states.FINISHED, updated_at=timezone.now())
    return updated


def _recovery_blocker(root_id, process, node, node_state, pipeline_stack, case, action, *, allow_retry=False):
    blocker = None
    if not pipeline_stack or pipeline_stack[0] != root_id:
        blocker = _("执行路径缺失或与主流程不符")
    elif process.frozen:
        blocker = _("流程已冻结，请核实冻结原因")
    elif case != "duplicate_stack" and len(set(pipeline_stack)) != len(pipeline_stack):
        blocker = _("执行路径中重复记录了同一流程")
    elif node_state and node.parent_pipeline_id != node_state.parent_id:
        blocker = _("步骤配置与运行记录指向不同的上级流程")
    elif process.need_ack > 0 and action[0] != "repair_ack":
        blocker = _("仍在等待各分支完成")
    elif node_state and node_state.root_id != root_id:
        blocker = _("这一步的记录属于其他主流程")
    elif node_state and (node_state.loop != 1 or (node_state.retry and not allow_retry)):
        blocker = _("这一步有重复执行或重试记录")
    else:
        for owner in pipeline_stack:
            if getattr(_state(owner), "name", None) != states.RUNNING:
                blocker = _("找不到流程 {} 的状态，或该流程未在运行").format(owner)
                break
    return blocker


def _dispatch_blocker(root_id, process, node, state, stack, action):
    # 子流程结束后可能已出栈，或尚待补写输出。只校验仍应运行的上级流程。
    if node.type == NodeType.EmptyEndEvent and state and state.name == states.FINISHED:
        if process.frozen or not stack or stack[0] != root_id or len(set(stack)) != len(stack):
            return _("流程已冻结或执行路径不完整")
        if state.root_id != root_id or state.parent_id != node.parent_pipeline_id or state.loop != 1 or state.retry:
            return _("结束步骤的所属流程或执行次数异常")
        owners = stack[:-1] if action[0] == "replay_end" else stack
        if not owners or any(getattr(_state(key), "name", None) != states.RUNNING for key in owners):
            return _("上级流程未在运行")
        return None
    # READY 允许用户主动重试，只补发本次已经批准的执行。
    if state and state.name == states.READY:
        if state.root_id != root_id or state.parent_id != node.parent_pipeline_id:
            return _("待执行步骤与所属流程不匹配")
        state = None
    # 仅继续当前版本的轮询或启动未执行的后继，不重放重试过的业务步骤。
    allow_retry = (
        node.type == NodeType.ServiceActivity
        and state is not None
        and (
            (action[0] == "schedule" and state.name == states.RUNNING)
            or (action[0] == "execute" and state.name == states.FINISHED and action[2] != process.current_node_id)
        )
    )
    return _recovery_blocker(root_id, process, node, state, stack, None, action, allow_retry=allow_retry)


def _analyze(root_id: str, stuck_seconds: int) -> tuple[str, list[DiagnosticRow]]:  # noqa: C901
    # 本方法只读取现场并生成建议。消息丢失是根据状态推断，超时本身不能证明任务已停止。
    # 1. 读取节点定义，并固定本轮分析时间，避免同一批进程使用不同的超时判断基准。
    _validate_threshold(stuck_seconds)
    runtime = BambooDjangoRuntime()
    now = timezone.now()
    cutoff = now - timedelta(seconds=stuck_seconds)
    # 2. 查询所有进程并按 ID 排序；已退出的子进程也要保留，用来判断并行分支是否结束。
    processes = list(Process.objects.filter(root_pipeline_id=root_id).order_by("id"))
    finished = processes and getattr(_state(root_id), "name", None) == states.FINISHED
    if finished and all(p.dead for p in processes):
        return root_id, _finished_rows(root_id, processes, cutoff)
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
        if process.dead and (finished or process.current_node_id not in dead_running):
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
        verdict, action = _("暂时无法判断是否异常，请稍后再查"), None
        if process.dead and node_type != NodeType.ServiceActivity:
            continue
        case = None
        finding = None
        details = {}
        if finished:
            finding = ("finished_root_live_process", _("主流程已完成，但进程未正常退出，请核实单据状态"), None)
        elif is_stale and not process.suspended:
            try:
                finding = _new_case(
                    runtime,
                    process,
                    node,
                    node_state,
                    schedule,
                    pipeline_stack,
                    child_processes,
                    processes,
                    cutoff,
                    details,
                )
            except (
                ObjectDoesNotExist,
                MultipleObjectsReturned,
                AttributeError,
                IndexError,
                KeyError,
                ValueError,
            ) as exc:
                finding = ("inconsistent_metadata", _("流程信息不完整，缺失或异常的信息为 {}").format(exc), None)
        # 网关完成后、登记等待数前中断。先恢复父进程等待关系，禁止分支单独启动。
        missing_join = (
            not finished
            and node_type == NodeType.ParallelGateway
            and node_state_name == states.FINISHED
            and process.need_ack == -1
            and alive_child_ids
        )
        if missing_join and not finding and is_stale and not process.suspended:
            owned, pending, done, valid = _fork_snapshot(runtime, process, node, child_processes, node_state, cutoff)
            if (
                valid
                and pending
                and len(pending) == len(alive_child_ids)
                and not _state(node.converge_gateway_id)
                and 0 <= process.ack_num <= len(done)
            ):
                action = ("resume_fork", process.id, process.current_node_id, parent_pipeline_id)
                if not _recovery_blocker(root_id, process, node, node_state, pipeline_stack, case, action):
                    pending_fork_children.update(child.id for child in pending)
                else:
                    action = None
        if missing_join and action:
            verdict = _("并行网关已完成，但未登记等待分支数，可恢复等待并启动剩余分支")
        elif missing_join and not finding:
            case = "unsafe_fork"
            verdict = _("并行分支尚未登记等待，暂不单独启动分支，请稍后复查")
        elif finding:
            case, reason, action = finding
            if action:
                blocker = _recovery_blocker(root_id, process, node, node_state, pipeline_stack, case, action)
                if blocker:
                    reason = blocker
                    action = None
            verdict = str(reason)
            if not action and case:
                verdict += str(_("，需人工确认"))
        elif node is None:
            # 缺少节点定义，无法确定节点类型和后继，不自动猜测恢复目标。
            verdict = _("找不到当前步骤的配置，需人工确认流程是否已启动或记录已清理")
        elif process.suspended:
            # 这是引擎主动暂停，应走 resume，不能绕过暂停直接补发执行消息。
            verdict = _("流程已暂停，请核实暂停原因后再恢复（暂停来源为 {process_suspended_by}）").format(
                process_suspended_by=process.suspended_by
            )
        elif process.need_ack > 0:
            # 父进程还在等待子进程汇聚，先检查子进程，不能抢先推进父流程。
            verdict = _(
                "流程正在等待其他分支，已收到 {process_ack_num}/{process_need_ack} 条完成通知，未结束的分支编号（最多列出 10 个）为 {alive_child_ids}"
            ).format(
                process_ack_num=process.ack_num,
                process_need_ack=process.need_ack,
                alive_child_ids=alive_child_ids[:10],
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
                    verdict = _("所有分支刚刚结束，距今 {children_idle_seconds} 秒，请稍候再查").format(
                        children_idle_seconds=children_idle_seconds
                    )
                else:
                    # 已退出不代表走完了业务步骤。复用同一套分支完成证明与事务领取。
                    verdict = _("分支已退出，但无法确认每一步都已完成，需人工核查")
                    if is_stale and process.need_ack == -1:
                        owned, pending, done, valid = _fork_snapshot(
                            runtime, process, node, child_processes, node_state, cutoff
                        )
                        if valid and done and not pending and 0 <= process.ack_num <= len(done):
                            verdict = _("分支均已完成，可继续执行汇总步骤")
                            action = ("wake_converge", process.id, converge_node_id, process.current_node_id)
        elif not is_stale:
            # 心跳未超时，原消息可能仍在执行或正常排队，不补发。
            verdict = _("尚未超时，最近一次更新在 {idle_seconds} 秒前，请继续观察").format(idle_seconds=idle_seconds)
        elif node_state_name is None:
            # 指针已指向节点但没有开始执行的状态记录，怀疑首次 execute 消息丢失。
            verdict = _("流程已到这一步，但尚无启动记录，可重新发送启动指令")
            action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
        elif node_state_name == states.READY:
            # 重试或跳过后已置 READY，超时仍未执行，怀疑后续 execute 消息丢失。
            verdict = _("这一步已准备好但尚未执行，可重新发送启动指令")
            action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
        elif node_state_name == states.FINISHED:
            if node_type == NodeType.ServiceActivity:
                # 当前业务动作已完成，不重跑它；后继无状态时只推进后继。
                next_node_id = node.target_nodes[0] if len(node.target_nodes) == 1 else None
                if not next_node_id:
                    verdict = _("无法确定唯一的下一步，需人工核查流程配置")
                elif not _state(next_node_id):
                    verdict = _("当前步骤已完成，下一步尚未启动，可重新发送下一步的启动指令")
                    action = ("execute", process.id, next_node_id, parent_pipeline_id)
            elif node_type in REPLAYABLE:
                if not node.target_nodes or any(_state(key) for key in node.target_nodes):
                    verdict = _("无法确认后续步骤尚未执行，需人工核查，避免重复执行")
                else:
                    verdict = _("起始或分支步骤已完成，但流程没有继续，可重新处理这一步")
                    action = ("execute", process.id, process.current_node_id, parent_pipeline_id)
            elif node_type == NodeType.ExecutableEndEvent:
                verdict = _("结束步骤可能已执行外部操作，需人工确认结果，避免重复执行")
            elif node_type == NodeType.EmptyEndEvent:
                # 结束事件必须根据所属流程状态及出栈位置分类，不能一律重放。
                verdict, action = _analyze_end_event(runtime, process, node_state, pipeline_stack, root_id)
            else:
                # 未列入安全规则的节点，没有自动重放依据，保留人工判断。
                verdict = _("步骤已完成但流程没有继续，需人工核查步骤类型 {node_type} 和执行路径 {pipeline_stack}").format(
                    node_type=node_type, pipeline_stack=pipeline_stack
                )
        elif node_state_name == states.RUNNING and node_type == NodeType.ServiceActivity:
            # RUNNING 既可能是同步执行，也可能在轮询或等待外部回调，不能直接重跑业务动作。
            if schedule and not schedule.finished and not schedule.expired:
                schedule_type = SCHEDULE_TYPE.get(schedule.type, schedule.type)
                if schedule_type == "POLL" and schedule.version != node_state.version:
                    # 版本不匹配可能属于其他执行轮次，不能把旧调度对象用于当前节点。
                    verdict = _("定时检查与当前步骤版本不一致，需人工核对检查版本 {schedule_version} 和步骤版本 {node_state_version}").format(
                        schedule_version=schedule.version, node_state_version=node_state.version
                    )
                elif schedule_type == "POLL" and schedule.process_id != process.id:
                    verdict = _("定时检查属于其他分支，需人工核对执行记录")
                elif schedule_type == "POLL":
                    # 有效且版本一致的轮询长时间未更新心跳，怀疑 schedule 消息丢失。
                    # 只补发 schedule，不重跑 execute；引擎仍会执行调度锁和版本校验。
                    verdict = _("定时检查长时间未更新，距上次进度更新已过 {idle_seconds} 秒，已检查 {schedule_schedule_times} 次，可恢复检查").format(
                        idle_seconds=idle_seconds, schedule_schedule_times=schedule.schedule_times
                    )
                    action = ("schedule", process.id, process.current_node_id, schedule.id)
                else:
                    # 回调由外部调用方驱动，等待时间长不等于消息丢失，应核实回调方。
                    verdict = _("正在等待外部系统返回结果，请核实对方是否已发送（{schedule_type}）").format(schedule_type=schedule_type)
            else:
                # 无有效调度对象可能是 execute 中断，也可能是正常同步长任务。
                # 标记 forced_fail 诊断候选；模块不执行此动作，应通过人工入口处理。
                verdict = _("步骤仍显示运行中，但没有后续检查记录。请先核实任务是否已执行，再决定是否标记失败并重试或跳过")
                action = (
                    "forced_fail",
                    process.id,
                    process.current_node_id,
                    parent_pipeline_id,
                )
        elif node_state_name == states.FAILED:
            # 已经明确失败，走正常页面重试或跳过，不按推进消息丢失恢复。
            verdict = _("这一步执行失败，请查看失败原因后在页面选择重试或跳过")
        elif node_state_name == states.SUSPENDED:
            # 这一步已设置暂停，请核对暂停安排是主动控制状态，不应绕过它补发消息。
            verdict = _("这一步已设置暂停，请核对暂停安排")
        elif node_state_name == states.RUNNING:
            # 此处已排除暂停、等待汇聚和心跳未超时，服务节点由上面的调度分支处理。
            if node_type in (NodeType.EmptyStartEvent, NodeType.ConvergeGateway):
                # 引擎先写 RUNNING 再执行处理器。开始事件预渲染可重复，汇聚处理器无业务副作用。
                verdict = _("流程停在起点或分支汇总处，可重新处理这一步")
                action = ("replay_running", process.id, process.current_node_id, parent_pipeline_id)
            elif node_type == NodeType.ParallelGateway:
                # 条件并行网关的分支取决于运行时选择，不能用静态入口集合校验。
                owned, pending, done, valid = _fork_snapshot(
                    runtime, process, node, child_processes, node_state, cutoff
                )
                if not owned:
                    # 引擎先创建分支再校验版本。超时或再次查空都不能证明原 Worker 已退出。
                    case = "running_without_fork"
                    verdict = _("暂未发现并行分支，原任务可能仍在创建分支。为避免重复执行，需人工确认原任务是否已停止")
                elif valid and process.need_ack == -1 and not _state(node.converge_gateway_id):
                    # 尚未进入 join 等待且汇聚节点无状态，才允许补完并行网关的收尾。
                    if done and not pending:
                        # 全部结束后直接唤醒汇聚，重放网关会重复创建分支。
                        verdict = _("所有分支已结束但流程未继续，可启动汇总步骤")
                        action = ("wake_converge", process.id, node.converge_gateway_id, process.current_node_id)
                    elif pending:
                        pending_fork_children.update(child.id for child in pending)
                        # 只补发入口无状态的分支，已完成分支保留其确认计数。
                        verdict = _("部分分支尚未启动，可单独启动这些分支")
                        action = ("resume_fork", process.id, process.current_node_id, parent_pipeline_id)
                else:
                    case = "unsafe_fork"
                    verdict = _("各分支的执行记录不一致，需人工确认进度")
            elif node_type == NodeType.SubProcess:
                start_id = node.start_event_id
                start_state = _state(start_id)
                count = pipeline_stack.count(process.current_node_id)
                verdict = _("子流程的执行位置与启动记录不符，需人工确认")
                if count == 0 and start_state is None:
                    # 子流程写入上下文和流程栈时不校验版本，即使没有输入也无法排除原 Worker 仍在执行。
                    case = "sub_start_blocked"
                    verdict = _("子流程尚无启动记录，原任务可能仍在准备中。为避免重复执行，需人工确认原任务是否已停止")
                elif count == 1 and pipeline_stack[-1] == process.current_node_id:
                    # 已在栈顶时只推进内部开始事件，避免再次压入同一个子流程。
                    # _subprocess_case 已核对空开始事件及唯一后继，使用同一次诊断快照。
                    if start_state is None and details["start_state"] is None:
                        verdict = _("已进入子流程，可启动第一步")
                        action = ("execute", process.id, start_id, process.current_node_id)
                    elif start_state and start_state.name == details["start_state"] == states.RUNNING:
                        verdict = _("已进入子流程，可重新处理起始步骤")
                        action = ("replay_running", process.id, start_id, process.current_node_id)
        if action and not case and action[0] != "forced_fail":
            blocker = _dispatch_blocker(root_id, process, node, node_state, pipeline_stack, action)
            if blocker:
                case = "unsafe_fork" if node_type == NodeType.ParallelGateway else "unsafe_running"
                verdict = _("{}，需人工确认").format(blocker)
                action = None
        # 判断结束后统一组装结果。schedule 使用调度对象 ID，wake_converge 使用原并行网关 ID。
        rows.append(
            dict(
                pid=process.id,
                subprocess=details or None,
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
            row["verdict"] = _("这条分支尚未启动，将由上级流程统一处理")
    # 统一在诊断出口拦截，使单流程诊断、扫描、恢复预览及实际发送使用同一规则。
    _block_duplicate_fork_descendants(rows, children)
    if finished:
        rows.extend(_finished_rows(root_id, processes, cutoff))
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
def _claim_new_case(row, root_id, stuck_seconds):  # noqa: C901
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
    if row["case"] in ("duplicate_fork_all_finished", "nested_lost_ack"):
        # 两个恢复请求先争用同一父进程锁。首个请求会更新指针，后来的请求在上方直接退出。
        # 这两类场景锁住整树进程、节点状态和调度，再由下方 _analyze 重做全部校验。
        # 防止子进程复活、汇聚点已启动或出现新调度时仍使用诊断阶段的旧结论。
        if kind != "repair_ack" or process.parent_id != -1 or parent != root_id:
            return False
        pids = list(Process.objects.select_for_update().filter(root_pipeline_id=root_id).values_list("id", flat=True))
        list(State.objects.select_for_update().filter(root_id=root_id).values_list("id", flat=True))
        list(Schedule.objects.select_for_update().filter(process_id__in=pids).values_list("id", flat=True))
    elif kind == "repair_ack":
        list(Process.objects.select_for_update().filter(parent_id=pid).values_list("id", flat=True))
    if row["case"] in ("sub_start_ready", "sub_start_finished"):
        entry = State.objects.select_for_update().filter(node_id=row["subprocess"]["start_id"]).first()
        if not entry or entry.version != row["subprocess"]["start_version"]:
            return False
    if process.current_node_id:
        state = State.objects.select_for_update().filter(node_id=process.current_node_id).first()
        if not state or state.version != row["version"] or state.name != row["state"]:
            return False
    if row["case"] == "stale_poll_lock":
        # 和进程、节点一起锁定本轮调度。若 Worker 已释放锁或推进过轮询，旧诊断失效。
        if kind != "schedule" or target != process.current_node_id:
            return False
        locked = (
            Schedule.objects.select_for_update()
            .filter(
                id=row["action"][3],
                process_id=pid,
                node_id=target,
                version=row["version"],
                type=ScheduleType.POLL.value,
                finished=False,
                expired=False,
                scheduling=True,
                schedule_times=row["schedule"][2],
            )
            .first()
        )
        if not locked:
            return False
    _, latest = _analyze(root_id, stuck_seconds)
    if not any(
        item["pid"] == pid
        and item["case"] == row["case"]
        and item["action"] == row["action"]
        and item["ack"] == row["ack"]
        and item.get("subprocess") == row.get("subprocess")
        for item in latest
    ):
        return False
    # 记录已领取的目标，发送中断后可在下次超时按 READY 或未开始节点继续补发。
    fields = {"current_node_id": target, "last_heartbeat": timezone.now()}
    if row["case"] == "stale_poll_lock":
        if Schedule.objects.filter(id=locked.id, scheduling=True).update(scheduling=False) != 1:
            return False
    elif kind == "repair_ack":
        if row["case"] == "duplicate_fork_all_finished":
            # 常规 repair_ack 的并行网关已 FINISHED；此特例在 fork 后、join 前中断，
            # 需要调用引擎完成原并行网关。与父指针和 ACK 同事务提交，不删分支、不再执行 join。
            BambooDjangoRuntime().set_state(
                node_id=row["node"], version=row["version"], to_state=states.FINISHED, set_archive_time=True
            )
        fields.update(ack_num=0, need_ack=-1)
    elif kind == "deduplicate_stack":
        fields["pipeline_stack"] = json.dumps(json.loads(process.pipeline_stack)[:-1])
    elif kind == "replay_running":
        # 重放结束事件时同步换版，阻止旧 Worker 用原版本提交完成状态。
        running = State.objects.filter(node_id=target, version=row["version"], name=states.RUNNING)
        if running.update(name=states.READY, version=unique_id("v")) != 1:
            return False
    elif kind == "execute" and row["case"] in ("sub_start_ready", "sub_start_finished"):
        pass  # 仅更新进程指针和心跳，保留入口原有状态。
    elif kind not in ("start_root", "advance_subprocess"):
        return False
    updated = Process.objects.filter(id=pid).update(**fields)
    if updated != 1:
        raise RuntimeError(f"process update failed: {pid}")
    return True


@transaction.atomic
def _claim_running_replay(runtime, root_id, row, stuck_seconds):
    """锁定原进程及目标版本，提交后再派发，避免旧版本继续提交完成状态。"""
    _kind, pid, target, parent = row["action"]
    process = Process.objects.select_for_update().filter(id=pid, root_pipeline_id=root_id).first()
    if (
        not process
        or process.dead
        or process.suspended
        or process.need_ack > 0
        or process.current_node_id != row["node"]
        or process.last_heartbeat != row["heartbeat"]
    ):
        return False

    # 子流程已入栈时，重放目标是内部开始事件，不能用子流程自身的版本更新它。
    version = row["version"]
    if target != row["node"]:
        details = row.get("subprocess") or {}
        if details.get("start_id") != target:
            return False
        version = details.get("start_version")
    if not version:
        return False
    running = State.objects.filter(node_id=target, root_id=root_id, name=states.RUNNING, version=version)
    if not running.select_for_update().first():
        return False
    _, latest = _analyze(root_id, stuck_seconds)
    if not any(
        item["pid"] == pid
        and item["action"] == row["action"]
        and item["version"] == row["version"]
        and item.get("subprocess") == row.get("subprocess")
        and not item.get("case")
        for item in latest
    ):
        return False
    if running.update(name=states.READY, version=unique_id("v")) != 1:
        return False
    process.last_heartbeat = timezone.now()
    process.save(update_fields=["last_heartbeat"])
    transaction.on_commit(
        lambda: runtime.execute(process_id=pid, node_id=target, root_pipeline_id=root_id, parent_pipeline_id=parent)
    )
    return True


@transaction.atomic
def _claim_fork(runtime, root_id, row, stuck_seconds):
    """锁定本轮分支，网关完成与父子进度一并提交，提交后才派发。"""
    kind, pid, target, extra = row["action"]
    gateway_id = row["node"]
    parent = Process.objects.select_for_update().filter(id=pid, root_pipeline_id=root_id).first()
    if not parent or parent.current_node_id != gateway_id or parent.last_heartbeat != row["heartbeat"]:
        return False
    children = list(Process.objects.select_for_update().filter(parent_id=pid).order_by("id"))
    node = runtime.get_node(gateway_id)
    keys = [gateway_id, node.converge_gateway_id, *node.target_nodes, *json.loads(parent.pipeline_stack)]
    locked = {st.node_id: st for st in State.objects.select_for_update().filter(node_id__in=keys)}
    gateway = locked.get(gateway_id)
    if (
        not gateway
        or gateway.version != row["version"]
        or gateway.name != row["state"]
        or row["ack"] != f"{parent.ack_num}/{parent.need_ack}"
        or node.converge_gateway_id in locked
    ):
        return False
    _, latest = _analyze(root_id, stuck_seconds)
    if not any(item["pid"] == pid and item["action"] == row["action"] and not item["case"] for item in latest):
        return False
    now = timezone.now()
    owned, pending, done, valid = _fork_snapshot(
        runtime, parent, node, children, gateway, now - timedelta(seconds=stuck_seconds), lock=True
    )
    if (
        not valid
        or not owned
        or parent.need_ack != -1
        or not 0 <= parent.ack_num <= len(done)
        or bool(pending) != (kind == "resume_fork")
    ):
        return False
    if gateway.name == states.RUNNING:
        runtime.set_state(node_id=gateway_id, version=gateway.version, to_state=states.FINISHED, set_archive_time=True)
    if kind == "wake_converge":
        fields = dict(ack_num=0, need_ack=-1, asleep=False, current_node_id=target)
        dispatch = [(pid, target, json.loads(parent.pipeline_stack)[-1])]
    else:
        fields = dict(ack_num=len(done), need_ack=len(owned), asleep=True)
        dispatch = [(child.id, child.current_node_id, extra) for child in pending]
        updated = Process.objects.filter(id__in=[c.id for c in pending], dead=False).update(last_heartbeat=now)
        if updated != len(pending):
            raise RuntimeError(f"fork children changed: {pid}")
    if Process.objects.filter(id=pid).update(last_heartbeat=now, **fields) != 1:
        raise RuntimeError(f"fork parent changed: {pid}")
    for process_id, node_id, owner in dispatch:
        transaction.on_commit(
            lambda pid=process_id, key=node_id, sub=owner: runtime.execute(
                process_id=pid, node_id=key, root_pipeline_id=root_id, parent_pipeline_id=sub
            )
        )
    return True


@transaction.atomic
def _claim_dispatch(row, stuck_seconds, root_id, runtime):
    """复核普通补发，刷新心跳以避免消息尚在排队时再次补发。"""
    kind, pid, target, owner = row["action"]
    process = Process.objects.select_for_update().filter(id=pid, root_pipeline_id=root_id).first()
    if (
        not process
        or process.dead
        or process.suspended
        or process.frozen
        or process.need_ack > 0
        or process.current_node_id != row["node"]
        or process.last_heartbeat != row["heartbeat"]
    ):
        return False
    keys = [process.current_node_id, target, *json.loads(process.pipeline_stack)]
    locked = {st.node_id: st for st in State.objects.select_for_update().filter(node_id__in=keys)}
    if kind == "schedule":
        schedule = (
            Schedule.objects.select_for_update()
            .filter(
                id=owner,
                process_id=pid,
                node_id=target,
                version=row["version"],
                scheduling=False,
                finished=False,
                expired=False,
                schedule_times=row["schedule"][2],
            )
            .first()
        )
        if not schedule:
            return False
    _, latest = _analyze(root_id, stuck_seconds)
    if not any(
        item["pid"] == pid
        and item["action"] == row["action"]
        and item.get("case") == row.get("case")
        and item["version"] == row["version"]
        and item["state"] == row["state"]
        and item.get("subprocess") == row.get("subprocess")
        for item in latest
    ):
        return False
    if kind == "replay_end":
        runtime.set_state(node_id=owner, version=locked[owner].version, to_state=states.RUNNING)
    if Process.objects.filter(id=pid).update(last_heartbeat=timezone.now()) != 1:
        raise RuntimeError(f"process update failed: {pid}")
    return True


def recover(  # noqa: C901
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
        raise ValueError(_("仅支持白名单恢复动作；强制失败需要人工处理"))
    # 1. 解析根流程并重新分析当前现场，不直接执行此前诊断或扫描时保存的旧动作。
    root_id, rows = _analyze(_resolve_root(any_id), stuck_seconds)
    report = RecoveryReport(root_id=root_id, dry_run=dry_run)
    runtime = BambooDjangoRuntime()
    sent_count = skipped_count = repaired_count = 0
    for row in rows:
        # 2. 只处理明确给出建议、且调用者允许的动作；默认白名单不包含 forced_fail。
        if not row["action"] or row["action"][0] not in kinds:
            continue
        kind, process_id, node_id, action_parameter = row["action"]
        if kind in ("finish_control", "finish_service", "clear_finished_lock"):
            status = RecoveryStatus.PREVIEW
            if not dry_run:
                if _repair_finished(root_id, row, stuck_seconds):
                    status = RecoveryStatus.REPAIRED
                    logger.info(_("终态修复 root_id=%s action=%s"), root_id, row["action"])
                else:
                    status = RecoveryStatus.SKIPPED_CHANGED
            skipped_count += status == RecoveryStatus.SKIPPED_CHANGED
            repaired_count += status != RecoveryStatus.SKIPPED_CHANGED
            report.items.append(RecoveryItem(row["action"], status))
            output(f"[{status.value}] {kind} node={node_id} extra={action_parameter}")
            continue
        # 3. 真正执行前逐条复查：分析后流程可能自行推进，指针、心跳或状态变化就跳过。
        # 预览不发送消息，因此不做这次临发送检查；预览结果不代表稍后一定能执行。
        if not dry_run and not (
            _resume_duplicates(runtime, root_id, row, stuck_seconds)
            if row.get("case") == "duplicate_fork_unstarted"
            else _claim_new_case(row, root_id, stuck_seconds)
            if row.get("case")
            else _claim_running_replay(runtime, root_id, row, stuck_seconds)
            if kind == "replay_running"
            else _claim_fork(runtime, root_id, row, stuck_seconds)
            if kind in ("wake_converge", "resume_fork")
            else _claim_dispatch(row, stuck_seconds, root_id, runtime)
        ):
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
        if row.get("case") == "duplicate_fork_unstarted" or (
            kind in ("replay_running", "wake_converge", "resume_fork") and not row.get("case")
        ):
            report.items.append(RecoveryItem(row["action"], RecoveryStatus.SENT))
            continue
        if kind == "schedule":
            transaction.on_commit(
                lambda pid=process_id, target=node_id, sid=action_parameter: runtime.schedule(
                    process_id=pid, node_id=target, schedule_id=sid
                )
            )
        else:
            transaction.on_commit(
                lambda pid=process_id, target=node_id, owner=action_parameter: runtime.execute(
                    process_id=pid, node_id=target, root_pipeline_id=root_id, parent_pipeline_id=owner
                )
            )
        report.items.append(RecoveryItem(row["action"], RecoveryStatus.SENT))
    output(f"{'would send' if dry_run else 'sent'}={sent_count} skipped={skipped_count} repairs={repaired_count}")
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
    # 终态扫描沿用进程心跳窗口，限定测试单据，避免漏掉已离开异常节点的进程。
    finished = State.objects.filter(
        name=states.FINISHED,
        node_id__in=FlowTree.objects.filter(ticket_type="FAKE_TICKET", is_expired=False).values("root_id"),
    ).values("node_id")
    roots.update(
        Process.objects.filter(
            root_pipeline_id__in=finished, parent_id=-1, dead=True, last_heartbeat__range=(start_at, end_at)
        ).values_list("root_pipeline_id", flat=True)
    )
    plan = {}
    for root_id in roots:
        node_state = _state(root_id)
        if not node_state or node_state.name not in (states.RUNNING, states.FINISHED):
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
