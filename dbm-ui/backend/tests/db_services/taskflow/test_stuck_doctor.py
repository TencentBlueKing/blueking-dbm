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
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from bamboo_engine import states
from bamboo_engine.eri import NodeType
from bamboo_engine.exceptions import StateVersionNotMatchError
from django.db import connections, transaction
from django.db.utils import ConnectionHandler
from django.utils import timezone
from pipeline.eri.imp.state import StateMixin

from backend.db_services.taskflow import stuck_doctor as doctor


class ProcessQuery(list):
    """提供测试使用的进程查询集及数据库排序行为。"""

    def order_by(self, field):
        assert field == "id"
        return ProcessQuery(sorted(self, key=lambda process: process.id))

    def only(self, *fields):
        return self

    def first(self):
        return self[0] if self else None


@pytest.fixture
def engine():
    with patch.object(doctor.transaction, "on_commit", side_effect=lambda callback: callback()), patch.multiple(
        doctor,
        Process=MagicMock(),
        State=MagicMock(),
        Schedule=MagicMock(),
        ExecutionHistory=MagicMock(),
        BambooDjangoRuntime=MagicMock(),
    ):
        now = timezone.now()
        process = NS(
            id=1,
            dead=False,
            parent_id=-1,
            current_node_id="node",
            root_pipeline_id="root",
            last_heartbeat=now - timedelta(hours=1),
            pipeline_stack='["root", "sub"]',
            asleep=True,
            suspended_by=None,
            suspended=False,
            frozen=False,
            need_ack=0,
            ack_num=0,
        )
        state = NS(
            node_id="node", root_id="root", name=states.FINISHED, parent_id="sub", version="v1", loop=1, retry=0
        )
        records = {
            "node": state,
            "root": NS(name=states.RUNNING, root_id="root"),
            "sub": NS(name=states.RUNNING, root_id="root"),
        }

        def state_query(**kwargs):
            query = MagicMock()
            if "parent_id" in kwargs:
                query.exists.return_value = any(
                    getattr(record, "parent_id", None) == kwargs["parent_id"] for record in records.values()
                )
                return query
            if "node_id__in" in kwargs:
                query.values_list.return_value = [
                    key for key in kwargs["node_id__in"] if key in records and records[key].name == kwargs["name"]
                ]
                return query
            query.first.return_value = records.get(kwargs["node_id"])
            query.exists.return_value = kwargs["node_id"] in records
            query.only.return_value = query
            return query

        doctor.State.objects.filter.side_effect = state_query
        doctor.Process.objects.filter.return_value = ProcessQuery([process])
        doctor.Schedule.objects.filter.return_value.order_by.return_value.first.return_value = None
        runtime = doctor.BambooDjangoRuntime.return_value
        runtime.get_node.return_value = NS(
            type=NodeType.EmptyEndEvent, target_nodes=["next"], parent_pipeline_id="sub"
        )
        yield process, state, records, runtime


@pytest.mark.parametrize("state_name,target", [(None, "node"), (states.READY, "node"), (states.FINISHED, "next")])
def test_original_execute_actions(engine, state_name, target):
    _, state, records, runtime = engine
    runtime.get_node.return_value.type = NodeType.ServiceActivity
    if state_name is None:
        records.pop("node")
    else:
        state.name = state_name
    root, rows = doctor._analyze("root", 600)
    assert root == "root"
    assert rows[0]["action"] == ("execute", 1, target, "sub")
    assert rows[0]["ack"] == "0/0"


@pytest.mark.parametrize(
    "status,stack,kind,target",
    [
        (states.RUNNING, ["root", "sub"], "execute", "node"),
        (states.FINISHED, ["root", "sub"], "replay_end", "node"),
        (states.FINISHED, ["root"], "execute", "next"),
    ],
)
def test_original_end_actions(engine, status, stack, kind, target):
    process, state, records, runtime = engine
    runtime.get_node.return_value.parent_pipeline_id = "root"
    records["sub"].name = status
    _, action = doctor._analyze_end_event(runtime, process, state, stack, "root")
    assert action[:3] == (kind, 1, target)


def test_original_diagnose_and_summary_return_rows(engine, capsys):
    assert isinstance(doctor.diagnose("node"), list)
    assert isinstance(doctor.summary("node"), list)
    assert "root=root" in capsys.readouterr().out


def test_original_recovery_preview_and_dispatch(engine):
    _, _, _, runtime = engine
    doctor.recover("node")
    runtime.execute.assert_not_called()
    with patch.object(doctor, "_claim_dispatch", return_value=True):
        doctor.recover("node", dry_run=False)
    runtime.execute.assert_called_once_with(
        process_id=1, node_id="node", root_pipeline_id="root", parent_pipeline_id="sub"
    )


def test_original_batch_skips_forced_fail():
    with patch.object(doctor, "recover") as recover:
        doctor.recover_all({"unsafe": {"forced_fail": 1}, "safe": {"execute": 1}})
    recover.assert_called_once_with("safe", stuck_seconds=600, dry_run=True, output=print)


def test_service_is_silent_and_returns_preview_report(engine, capsys):
    service = doctor.StuckFlowDoctor()
    assert service.diagnose("node")[0]["action"][0] == "execute"
    report = service.recover("node")
    assert report.root_id == "root" and report.dry_run
    assert report.items[0].status == doctor.RecoveryStatus.PREVIEW
    assert report.to_dict()["items"][0]["action"] == ("execute", 1, "node", "sub")
    engine[3].execute.assert_not_called()
    assert capsys.readouterr().out == ""


def test_recovery_changed_state_report(engine):
    with patch.object(doctor, "_claim_dispatch", return_value=False):
        report = doctor.StuckFlowDoctor().recover("node", dry_run=False)
    assert report.items[0].status == doctor.RecoveryStatus.SKIPPED_CHANGED
    engine[3].execute.assert_not_called()


def test_dispatch_error_propagates_without_retry(engine):
    engine[3].execute.side_effect = RuntimeError("broker error")
    with patch.object(doctor, "_claim_dispatch", return_value=True), pytest.raises(RuntimeError):
        doctor.StuckFlowDoctor().recover("node", dry_run=False)
    assert engine[3].execute.call_count == 1


@pytest.mark.parametrize("threshold", [True, 0, -1, "600"])
def test_invalid_threshold_rejected(threshold):
    with pytest.raises(ValueError):
        doctor.StuckFlowDoctor(threshold)


def test_unsafe_batch_has_structured_skip_result():
    result = doctor.StuckFlowDoctor().recover_all({"root": {"forced_fail": 1}})
    assert result["root"].skipped_unsafe
    assert result["root"].items == []


def test_duplicate_report_distinguishes_unknown_node(engine):
    _, state, _, runtime = engine
    state.loop = 2
    state.started_time = state.created_time = timezone.now()
    doctor.State.objects.filter.side_effect = None
    doctor.State.objects.filter.return_value = [state]
    doctor.ExecutionHistory.objects.filter.return_value.order_by.return_value = []
    runtime.get_node.side_effect = RuntimeError("missing node")
    with patch.object(doctor, "_resolve_root", return_value="root"):
        report = doctor.StuckFlowDoctor().check_dup("root")
    assert report.inconclusive
    assert report.repeated_nodes[0]["node_id"] == "node"


def test_scan_rejects_reversed_time_before_process_query(engine):
    with pytest.raises(ValueError):
        doctor.StuckFlowDoctor().scan("2026-11-11 04:00", "2026-11-11 03:00")
    doctor.Process.objects.filter.assert_not_called()


@pytest.mark.parametrize("node_type", [NodeType.EmptyStartEvent, NodeType.ConvergeGateway])
def test_running_event_replay(engine, node_type):
    process, state, _, runtime = engine
    state.name = states.RUNNING
    runtime.get_node.return_value.type = node_type
    _, rows = doctor._analyze("root", 600)
    assert rows[0]["action"] == ("replay_running", process.id, "node", "sub")


@pytest.mark.parametrize("inputs", [{}, {"key": "value"}])
def test_running_subprocess_before_stack_requires_manual_check(engine, inputs):
    process, state, _, runtime = engine
    process.last_heartbeat = timezone.now() - timedelta(days=3)
    state.name = states.RUNNING
    runtime.get_node.return_value = NS(
        type=NodeType.SubProcess, start_event_id="start", parent_pipeline_id="sub", data=NS(inputs=inputs)
    )
    runtime.get_data_inputs.return_value = inputs

    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "sub_start_blocked"
    assert row["action"] is None and "人工确认" in row["verdict"]
    assert not doctor.recover("root", dry_run=False).items
    doctor.Process.objects.select_for_update.assert_not_called()
    runtime.execute.assert_not_called()


@pytest.fixture
def stacked_entry(engine):
    process, state, records, runtime = engine
    process.pipeline_stack = '["root", "sub", "node"]'
    state.name = states.RUNNING
    records["start"] = NS(
        node_id="start", name=states.READY, version="s1", parent_id="node", root_id="root", loop=1, retry=0
    )
    nodes = {
        "node": NS(type=NodeType.SubProcess, start_event_id="start", parent_pipeline_id="sub"),
        "start": NS(
            type=NodeType.EmptyStartEvent, target_nodes=["next"], parent_pipeline_id="node", root_pipeline_id="root"
        ),
        "next": NS(type=NodeType.ServiceActivity, parent_pipeline_id="node", root_pipeline_id="root"),
    }
    runtime.get_node.side_effect = nodes.__getitem__
    original = doctor.State.objects.filter.side_effect

    def query(**kwargs):
        result = original(**kwargs)
        if "parent_id" in kwargs:
            result.exclude.return_value.exists.return_value = False
        return result

    doctor.State.objects.filter.side_effect = query
    doctor.State.objects.select_for_update.return_value.filter.side_effect = query
    doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = process
    doctor.Process.objects.filter.return_value.update = MagicMock(return_value=1)
    doctor.ExecutionHistory.objects.filter.return_value.exists.return_value = False
    doctor.Schedule.objects.filter.return_value.exists.return_value = False
    return process, records, runtime


@pytest.mark.parametrize("status,target", [(states.READY, "start"), (states.FINISHED, "next")])
def test_sub_entry_dispatch(stacked_entry, status, target):
    process, records, runtime = stacked_entry
    records["start"].name = status
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "sub_start_" + status.lower()
    assert row["action"] == ("execute", 1, target, "node")
    assert row["subprocess"]["successors"] == {"next": None}
    assert doctor.recover("root").items[0].action == row["action"]
    runtime.execute.assert_not_called()
    with patch.object(doctor, "_claim_new_case", doctor._claim_new_case.__wrapped__):
        doctor.recover("root", dry_run=False)
    assert doctor.Process.objects.filter.return_value.update.call_args.kwargs["current_node_id"] == target
    runtime.execute.assert_called_once_with(
        process_id=process.id, node_id=target, root_pipeline_id="root", parent_pipeline_id="node"
    )


def test_sub_entry_recheck_and_blockers(stacked_entry):
    process, records, runtime = stacked_entry
    row = doctor._analyze("root", 600)[1][0]
    records["start"].version = "s2"
    assert not doctor._claim_new_case.__wrapped__(row, "root", 600)
    records["start"].version = "s1"
    process.frozen = True
    blocked = doctor._analyze("root", 600)[1][0]
    assert blocked["action"] is None and "冻结" in blocked["verdict"]
    process.frozen = False
    records["next"] = NS(name=states.RUNNING)
    assert not doctor._claim_new_case.__wrapped__(row, "root", 600)
    for status in (states.READY, states.FINISHED):
        records["start"].name = status
        blocked = doctor._analyze("root", 600)[1][0]
        assert blocked["action"] is None and "next" in blocked["verdict"] and "RUNNING" in blocked["verdict"]
    runtime.execute.assert_not_called()


def test_running_subprocess_already_stacked(engine):
    process, _, records, runtime = engine
    process.current_node_id = "sub"
    records.pop("node")
    vars(records["sub"]).update(parent_id="root", loop=1, retry=0)
    node = NS(type=NodeType.SubProcess, start_event_id="start", parent_pipeline_id="root")
    start = NS(type=NodeType.EmptyStartEvent, target_nodes=["activity"])
    runtime.get_node.side_effect = lambda node_id: node if node_id == "sub" else start
    assert doctor._analyze("root", 600)[1][0]["action"] == ("execute", 1, "start", "sub")
    records["activity"] = NS(name=states.RUNNING)
    assert doctor._analyze("root", 600)[1][0]["action"] is None


@pytest.mark.parametrize("targets,valid", [(["a", "b"], True), (["a", "b", "c"], False)])
def test_fork_requires_complete_unique_branches(fork_scene, targets, valid):
    process, state, records, runtime, node, children = fork_scene
    node.target_nodes = targets
    children.append(NS(current_node_id="old", destination_id="old_join", dead=True))
    owned, pending, done, actual_valid = doctor._fork_snapshot(runtime, process, node, children, state, timezone.now())
    assert len(owned) == 2
    assert actual_valid is valid
    if valid:
        assert pending == [children[1]]
        assert done == [children[0]]


@pytest.fixture
def finished_duplicate(engine):
    """按单据 2025 构造两条真实结束事件和两条仅指向汇聚点的重复进程。"""
    parent, state, records, runtime = engine
    parent.pipeline_stack = '["root"]'
    parent.asleep = False
    parent.ack_num, parent.need_ack = 4, -1
    state.parent_id = "root"
    state.name = states.RUNNING
    now = parent.last_heartbeat
    records.pop("sub")
    nodes = {
        "node": NS(
            type=NodeType.ParallelGateway,
            target_nodes=["a", "b"],
            converge_gateway_id="join",
            root_pipeline_id="root",
            parent_pipeline_id="root",
        ),
        "join": NS(
            type=NodeType.ConvergeGateway, target_nodes=["next"], root_pipeline_id="root", parent_pipeline_id="root"
        ),
    }
    runtime.get_node.side_effect = nodes.__getitem__
    definitions = {}
    for entry in ("a", "b"):
        for key, owner, kind in ((entry, "root", "SubProcess"), (entry + "_end", entry, "EmptyEndEvent")):
            records[key] = NS(name=states.FINISHED, parent_id=owner, root_id="root")
            definitions[key] = dict(
                type=kind, root_pipeline_id="root", parent_pipeline_id=owner, targets={"line": "join"}
            )
    for key, st in records.items():
        vars(st).update(
            node_id=key,
            loop=1,
            retry=0,
            skip=False,
            error_ignored=False,
            started_time=now,
            archived_time=now if st.name == states.FINISHED else None,
        )
    children = [
        NS(
            **{
                **vars(parent),
                "id": pid,
                "parent_id": 1,
                "dead": True,
                "current_node_id": key,
                "destination_id": "join",
                "ack_num": 0,
            }
        )
        for pid, key in enumerate(("a_end", "join", "join", "b_end"), 2)
    ]
    query = ProcessQuery([parent, *children])
    query.update = MagicMock(return_value=1)
    doctor.Process.objects.filter.return_value = query
    doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = parent
    doctor.State.objects.select_for_update.return_value.filter.return_value.first.return_value = state
    original = doctor.State.objects.filter.side_effect

    def state_query(**kwargs):
        return list(records.values()) if set(kwargs) == {"root_id"} else original(**kwargs)

    doctor.State.objects.filter.side_effect = state_query
    doctor.Schedule.objects.filter.return_value.filter.return_value.exists.return_value = False
    doctor.ExecutionHistory.objects.filter.return_value.exists.return_value = False
    with patch("backend.flow.models.FlowTree") as tree, patch("backend.ticket.models.Ticket") as ticket, patch.object(
        doctor, "Node"
    ) as model:
        tree.objects.filter.return_value.values_list.return_value.first.return_value = "2025"
        ticket.objects.filter.return_value.exists.return_value = True
        model.objects.filter.return_value.values_list.side_effect = lambda *a: [
            (key, json.dumps(value)) for key, value in definitions.items()
        ]
        yield query, runtime, records, ticket, definitions


def test_finished_duplicate_repairs_parent_only(finished_duplicate):
    query, runtime, records, ticket, definitions = finished_duplicate
    action = ("repair_ack", 1, "join", "root")
    preview = doctor.recover("root")
    assert [item.action for item in preview.items] == [action]
    runtime.set_state.assert_not_called()
    query.update.assert_not_called()
    with patch.object(doctor, "_claim_new_case", doctor._claim_new_case.__wrapped__), patch.object(
        doctor.transaction, "on_commit"
    ) as commit:
        report = doctor.recover("root", dry_run=False)
    assert [item.action for item in report.items] == [action]
    runtime.set_state.assert_called_once_with(
        node_id="node", version="v1", to_state=states.FINISHED, set_archive_time=True
    )
    update = query.update.call_args.kwargs
    assert (update["current_node_id"], update["ack_num"], update["need_ack"]) == ("join", 0, -1)
    runtime.execute.assert_not_called()
    commit.assert_called_once()
    commit.call_args.args[0]()
    runtime.execute.assert_called_once_with(
        process_id=1, node_id="join", root_pipeline_id="root", parent_pipeline_id="root"
    )


@pytest.mark.parametrize(
    "change",
    ["ticket", "ack", "live", "missing", "recent", "retry", "schedule", "join", "activity", "claimed", "next"],
)
def test_finished_duplicate_rechecks_before_writing(finished_duplicate, change):
    query, runtime, records, ticket, definitions = finished_duplicate
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "duplicate_fork_all_finished"
    if change == "ticket":
        ticket.objects.filter.return_value.exists.return_value = False
    elif change == "ack":
        query[0].ack_num = 3
    elif change == "live":
        query.append(NS(**{**vars(query[1]), "id": 6, "parent_id": 2, "dead": False}))
    elif change == "missing":
        query[1].current_node_id = "b_end"
    elif change == "recent":
        query[1].last_heartbeat = timezone.now()
    elif change == "retry":
        records["b"].retry = 1
    elif change == "schedule":
        doctor.Schedule.objects.filter.return_value.filter.return_value.exists.return_value = True
    elif change == "join":
        records["join"] = NS(name=states.RUNNING)
    elif change == "claimed":
        # 模拟另一个请求已提交父进程指针，旧快照不得再次领取。
        query[0].current_node_id = "join"
    elif change == "next":
        records["next"] = NS(name=states.RUNNING)
    elif change == "activity":
        definitions["a_end"].update(type="ServiceActivity", code="other")
    assert not doctor._claim_new_case.__wrapped__(row, "root", 600)
    query.update.assert_not_called()
    runtime.set_state.assert_not_called()
    runtime.execute.assert_not_called()


def test_duplicate_fork_blocks_all_descendants(engine):
    # 复现单据 2025：两个入口各创建两次，不得因入口没有 State 就补发四次 execute。
    parent, state, records, runtime = engine
    state.name = states.RUNNING
    parent.need_ack = -1
    gateway = NS(type=NodeType.ParallelGateway, target_nodes=["a", "b"], converge_gateway_id="join")
    runtime.get_node.side_effect = lambda key: gateway if key == "node" else NS(type=NodeType.ServiceActivity)
    children = [
        NS(**{**vars(parent), "id": pid, "parent_id": 1, "current_node_id": key, "destination_id": "join"})
        for pid, key in enumerate(["a", "b", "a", "b"], 2)
    ]
    doctor.Process.objects.filter.return_value = ProcessQuery([parent, *children])
    _, rows = doctor._analyze("root", 600)
    assert rows[0]["case"] == "duplicate_fork"
    assert len(rows) == 5
    assert all(row["action"] is None and "duplicate_fork" in row["verdict"] for row in rows)
    with patch.object(doctor, "_resolve_root", return_value="root"):
        assert not doctor.recover("root", dry_run=False).items
    runtime.execute.assert_not_called()


def test_duplicate_fork_crosses_hidden_process_and_preserves_sibling():
    # 进程 3 已退出，没有诊断行。仍应拦截孙进程 4，但不能影响兄弟分支 5。
    children = {1: [NS(id=2), NS(id=5)], 2: [NS(id=3)], 3: [NS(id=4)]}
    rows = [
        dict(pid=4, case="sub_finished_pointer_stale", action=("advance_subprocess",), verdict="指针未推进"),
        dict(pid=2, case="duplicate_fork", action=None, verdict="入口重复"),
        dict(pid=5, case=None, action=("schedule",), verdict="正常建议"),
    ]
    doctor._block_duplicate_fork_descendants(rows, children)
    assert rows[0]["action"] is None and rows[0]["case"] == "sub_finished_pointer_stale"
    assert "duplicate_fork" in rows[0]["verdict"] and "指针未推进" in rows[0]["verdict"]
    assert rows[2]["action"] == ("schedule",)


@pytest.mark.parametrize("kind", ["execute", "schedule"])
def test_duplicate_fork_invalidates_old_action_before_send(engine, kind):
    process, *_ = engine
    process.parent_id = 42
    row = dict(action=(kind, 1, "node", "sub"), node="node", heartbeat=process.last_heartbeat)
    with patch.object(doctor, "_analyze", return_value=("root", [dict(pid=1, action=None)])):
        doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = process
        row.update(version="v1", state=states.RUNNING, schedule=(kind, False, 1))
        assert not doctor._claim_dispatch.__wrapped__(row, 600, "root", engine[3])


def test_running_gateway_without_children_requires_manual_check(engine):
    process, state, _, runtime = engine
    process.need_ack = -1
    process.last_heartbeat = timezone.now() - timedelta(days=3)
    state.name = states.RUNNING
    runtime.get_node.return_value = NS(
        type=NodeType.ParallelGateway, target_nodes=["a", "b"], converge_gateway_id="join"
    )

    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "running_without_fork"
    assert row["action"] is None and "人工确认" in row["verdict"]
    assert not doctor.recover("root", dry_run=False).items
    doctor.Process.objects.select_for_update.assert_not_called()
    runtime.execute.assert_not_called()


@pytest.fixture
def fork_scene(engine):
    parent, state, records, runtime = engine
    parent.need_ack = -1
    state.name = states.RUNNING
    state.started_time = parent.last_heartbeat - timedelta(minutes=1)
    gateway = NS(type=NodeType.ParallelGateway, target_nodes=["a", "b"], converge_gateway_id="join")
    gateway.parent_pipeline_id = "sub"
    nodes = {"node": gateway, "join": NS(type=NodeType.ConvergeGateway)}
    nodes.update({key: NS(type=NodeType.ServiceActivity, target_nodes=["join"]) for key in ("a", "b")})
    runtime.get_node.side_effect = nodes.__getitem__
    records["a"] = NS(**{**vars(state), "node_id": "a", "name": states.FINISHED})
    children = [
        NS(
            **{
                **vars(parent),
                "id": pid,
                "parent_id": 1,
                "current_node_id": key,
                "destination_id": "join",
                "dead": pid == 2,
            }
        )
        for pid, key in enumerate(("a", "b"), 2)
    ]
    doctor.Process.objects.filter.return_value = ProcessQuery([parent, *children])
    return parent, state, records, runtime, gateway, children


@pytest.mark.parametrize("pending", [True, False])
def test_fork_cannot_skip_business_step(fork_scene, pending):
    parent, state, records, runtime, gateway, children = fork_scene
    if not pending:
        children[1].dead = True
        records["b"] = NS(**{**vars(records["a"]), "node_id": "b"})
    expected = "resume_fork" if pending else "wake_converge"
    assert doctor._analyze("root", 600)[1][0]["action"][0] == expected
    runtime.get_node("a").target_nodes = ["a2"]
    rows = doctor._analyze("root", 600)[1]
    assert rows[0]["case"] == "unsafe_fork"
    assert all(row["action"] is None for row in rows)
    assert not doctor.recover("root", dry_run=False).items
    runtime.set_state.assert_not_called()
    runtime.execute.assert_not_called()


@pytest.mark.parametrize("field,value", [("loop", 2), ("retry", 1), ("started_time", None), ("parent_id", "other")])
def test_fork_rejects_invalid_completion(fork_scene, field, value):
    parent, state, records, runtime, gateway, children = fork_scene
    setattr(records["a"], field, value)
    assert doctor._analyze("root", 600)[1][0]["action"] is None


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "field,value", [("pipeline_stack", "[]"), ("destination_id", "other"), ("last_heartbeat", None)]
)
def test_fork_rejects_wrong_owner_or_recent_child(fork_scene, index, field, value):
    parent, state, records, runtime, gateway, children = fork_scene
    setattr(children[index], field, value or timezone.now())
    assert all(row["action"] is None for row in doctor._analyze("root", 600)[1])


def test_resume_fork_owns_stale_pending_child(fork_scene):
    _, rows = doctor._analyze("root", 600)
    assert [row["action"] for row in rows] == [("resume_fork", 1, "node", "sub"), None]


def test_end_running_invalidates_old_version(engine):
    process, state, records, runtime = engine
    state.name = states.RUNNING
    runtime.get_node.return_value = NS(type=NodeType.EmptyEndEvent, parent_pipeline_id="sub")
    row = doctor._analyze("root", 600)[1][0]
    doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = process
    doctor.Process.objects.filter.return_value.update = MagicMock(return_value=1)
    query = doctor.State.objects.filter.side_effect
    doctor.State.objects.select_for_update.return_value.filter.side_effect = query

    def update(**fields):
        vars(state).update(fields)
        return 1

    def state_query(**filters):
        result = query(**filters)
        if "version" in filters:
            assert filters == dict(node_id="node", name=states.RUNNING, version="v1")
            result.update.side_effect = update
        return result

    doctor.State.objects.filter.side_effect = state_query
    assert doctor._claim_new_case.__wrapped__(row, "root", 600)
    assert state.name == states.READY and state.version != row["version"]
    state.name = states.RUNNING
    assert not doctor._claim_new_case.__wrapped__(row, "root", 600)
    doctor.Process.objects.filter.return_value.update.assert_called_once()


@pytest.mark.parametrize("executable", [False, True])
def test_new_end_running_only_replays_empty_event(engine, executable):
    process, state, records, runtime = engine
    state.name = states.RUNNING
    runtime.get_node.return_value = NS(
        type=NodeType.ExecutableEndEvent if executable else NodeType.EmptyEndEvent, parent_pipeline_id="sub"
    )
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "end_running"
    assert row["action"] == (None if executable else ("replay_running", 1, "node", "sub"))
    records["sub"].name = states.FINISHED
    assert doctor._analyze("root", 600)[1][0]["action"] is None


def test_new_dead_running_activity_is_diagnostic_only(engine):
    process, state, _, runtime = engine
    process.dead = True
    state.name = states.RUNNING
    runtime.get_node.return_value.type = NodeType.ServiceActivity
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "dead_process_running_activity"
    assert row["action"] is None


@pytest.mark.parametrize(
    "kind,case", [(1, "callback_lost"), (2, "multi_callback_incomplete"), (3, "poll_version_mismatch")]
)
def test_new_schedule_cases_never_resend_without_evidence(engine, kind, case):
    _, state, _, runtime = engine
    state.name = states.RUNNING
    runtime.get_node.return_value.type = NodeType.ServiceActivity
    doctor.Schedule.objects.filter.return_value.order_by.return_value.first.return_value = NS(
        type=kind, version="old", expired=False, finished=False, schedule_times=1
    )
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == case
    assert row["action"] is None


@pytest.fixture
def locked_timer(engine):
    process, state, _, runtime = engine
    state.name = states.RUNNING
    runtime.get_node.return_value = NS(type=NodeType.ServiceActivity, parent_pipeline_id="sub", code="sleep_timer")
    schedule = NS(
        id=42, process_id=1, type=3, version="v1", expired=False, finished=False, scheduling=True, schedule_times=1
    )
    doctor.Schedule.objects.filter.return_value.order_by.return_value.first.return_value = schedule
    doctor.Schedule.objects.select_for_update.return_value.filter.return_value.first.return_value = schedule
    doctor.Schedule.objects.filter.return_value.update.return_value = 1
    doctor.State.objects.select_for_update.return_value.filter.side_effect = doctor.State.objects.filter.side_effect
    doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = process
    doctor.Process.objects.filter.return_value.update = MagicMock(return_value=1)
    runtime.get_execution_data_outputs.return_value = {"timing_time": timezone.now() - timedelta(minutes=30)}
    return process, schedule, runtime


@pytest.mark.parametrize("age,threshold", [(-3600, 600), (0, 600), (599, 1), (600, 600), (899, 900)])
def test_timer_lock_protects_wakeup_window(locked_timer, age, threshold):
    _, schedule, runtime = locked_timer
    now = timezone.now()
    row = doctor._analyze("root", threshold)[1][0]
    assert row["action"] == ("schedule", 1, "node", schedule.id)
    runtime.get_execution_data_outputs.return_value = {"timing_time": now - timedelta(seconds=age)}
    with patch.object(doctor.timezone, "now", return_value=now):
        assert doctor._analyze("root", threshold)[1][0]["action"] is None
        assert not doctor._claim_new_case.__wrapped__(row, "root", threshold)
    doctor.Schedule.objects.filter.return_value.update.assert_not_called()
    runtime.schedule.assert_not_called()


@pytest.mark.parametrize(
    "outputs", [{}, {"timing_time": "invalid"}, {"timing_time": timezone.now().replace(tzinfo=None)}]
)
def test_timer_lock_requires_verified_wakeup_time(locked_timer, outputs):
    _, _, runtime = locked_timer
    runtime.get_execution_data_outputs.return_value = outputs
    assert not doctor.recover("root", dry_run=False).items
    doctor.Schedule.objects.filter.return_value.update.assert_not_called()
    runtime.schedule.assert_not_called()


def test_stale_lock_dispatch_after_commit(locked_timer):
    _, schedule, runtime = locked_timer
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "stale_poll_lock"
    assert doctor.recover("root").items[0].action == ("schedule", 1, "node", 42)
    doctor.Schedule.objects.filter.return_value.update.assert_not_called()
    with patch.object(doctor, "_claim_new_case", doctor._claim_new_case.__wrapped__), patch.object(
        doctor.transaction, "on_commit"
    ) as commit:
        doctor.recover("root", dry_run=False)
        runtime.schedule.assert_not_called()
        commit.call_args.args[0]()
    doctor.Schedule.objects.filter.return_value.update.assert_called_once_with(scheduling=False)
    runtime.schedule.assert_called_once_with(process_id=1, node_id="node", schedule_id=schedule.id)
    runtime.execute.assert_not_called()


@pytest.mark.parametrize("change", ["business", "recent", "wrong_owner", "released", "advanced"])
def test_stale_lock_guard(locked_timer, change):
    process, schedule, runtime = locked_timer
    row = doctor._analyze("root", 600)[1][0]
    if change == "business":
        runtime.get_node.return_value.code = "external_job"
    elif change == "recent":
        process.last_heartbeat = timezone.now() - timedelta(seconds=30)
    elif change == "wrong_owner":
        schedule.process_id = 99
    elif change == "released":
        schedule.scheduling = False
    else:
        schedule.schedule_times += 1
    if change in ("released", "advanced"):
        doctor.Schedule.objects.select_for_update.return_value.filter.return_value.first.return_value = None
        assert not doctor._claim_new_case.__wrapped__(row, "root", 600)
        filters = doctor.Schedule.objects.select_for_update.return_value.filter.call_args.kwargs
        assert filters["scheduling"] and filters["schedule_times"] == 1
    else:
        assert doctor._analyze("root", 1)[1][0]["action"] is None
    doctor.Schedule.objects.filter.return_value.update.assert_not_called()


@pytest.mark.parametrize("retry", [0, 1])
def test_unlocked_timer_keeps_normal_schedule_dispatch(locked_timer, engine, retry):
    engine[1].retry = retry
    _, schedule, runtime = locked_timer
    schedule.scheduling = False
    doctor.State.objects.select_for_update.return_value.filter.side_effect = None
    with patch.object(doctor, "_claim_dispatch", doctor._claim_dispatch.__wrapped__):
        doctor.recover("root", dry_run=False)
    runtime.schedule.assert_called_once_with(process_id=1, node_id="node", schedule_id=42)
    doctor.Schedule.objects.select_for_update.assert_called_once()


def test_stale_lock_lost_claim_skips_dispatch(locked_timer):
    _, _, runtime = locked_timer
    doctor.Schedule.objects.filter.return_value.update.return_value = 0
    with patch.object(doctor, "_claim_new_case", doctor._claim_new_case.__wrapped__):
        result = doctor.recover("root", dry_run=False)
    assert result.items[0].status == doctor.RecoveryStatus.SKIPPED_CHANGED
    doctor.Process.objects.filter.return_value.update.assert_not_called()
    runtime.schedule.assert_not_called()


def test_completion_bound_requires_complete_branch_evidence():
    def record(start, end):
        return NS(
            loop=1,
            retry=0,
            skip=False,
            error_ignored=False,
            parent_id="root",
            name=states.FINISHED,
            started_time=start,
            archived_time=end,
        )

    node = NS(type=NodeType.ParallelGateway, target_nodes=["a", "b"], converge_gateway_id="join")
    state = record(2, None)
    state.name = states.RUNNING
    snapshot = {"root": record(1, 10), "a": record(4, 6), "b": record(3, 7)}
    assert doctor._completion_bound(node, state, snapshot) is None
    snapshot["join"] = record(8, 9)
    assert doctor._completion_bound(node, state, snapshot) == 3
    snapshot["b"].retry = 1
    assert doctor._completion_bound(node, state, snapshot) is None
    node.type = NodeType.ServiceActivity
    snapshot["b"].retry = 0
    assert doctor._completion_bound(node, state, snapshot) is None


def test_terminal_repair_requires_matching_completed_poll_and_finished_owner():
    def state(name, start, end):
        return NS(
            loop=1,
            retry=0,
            skip=False,
            error_ignored=False,
            parent_id="root",
            version="v",
            name=name,
            started_time=start,
            archived_time=end,
        )

    current = state(states.RUNNING, 2, None)
    snapshot = {"root": state(states.FINISHED, 1, 10), "next": state(states.FINISHED, 5, 7)}
    node = NS(type=NodeType.ServiceActivity, code="sleep_timer", error_ignorable=False, target_nodes=["next"])
    poll = NS(type=3, version="v", finished=True, expired=False, scheduling=False, schedule_times=2)
    assert doctor._completion_bound(node, current, snapshot, [poll]) == 5
    for field, value in (("version", "old"), ("finished", False), ("scheduling", True), ("expired", True)):
        invalid = NS(**{**vars(poll), field: value})
        assert doctor._completion_bound(node, current, snapshot, [invalid]) is None
    poll.scheduling = True
    assert doctor._completion_bound(node, current, snapshot, [poll], allow_locked=True) == 5
    poll.scheduling = False
    node.code = "other"
    assert doctor._completion_bound(node, current, snapshot, [poll]) is None
    end = NS(type=NodeType.EmptyEndEvent, target_nodes=[])
    assert doctor._completion_bound(end, current, snapshot) == 10
    snapshot["root"].name = states.RUNNING
    assert doctor._completion_bound(end, current, snapshot) is None


def test_duplicate_resume_blocks_individual_messages():
    rows = [
        dict(pid=1, case="duplicate_fork_unstarted", action=("resume_fork", 1, "fork", "root")),
        dict(pid=2, case=None, action=("execute", 2, "entry", "root"), verdict="pending"),
    ]
    doctor._block_duplicate_fork_descendants(rows, {1: [NS(id=2)]})
    assert rows[0]["action"][0] == "resume_fork"
    assert rows[1]["action"] is None


def test_subprocess_requires_finished_end_before_successor():
    def child(key, start, end):
        return NS(
            node_id=key,
            parent_id="sub",
            loop=1,
            retry=0,
            error_ignored=False,
            skip=False,
            name=states.FINISHED,
            started_time=start,
            archived_time=end,
        )

    state = NS(root_id="root", node_id="sub", started_time=1)
    sub = NS(start_event_id="start", target_nodes=["after"])
    snapshot = {
        "start": child("start", 2, 3),
        "end": child("end", 4, 5),
        "after": NS(started_time=6, parent_id="root"),
    }
    nodes = {
        "start": NS(
            type=NodeType.EmptyStartEvent, target_nodes=["end"], parent_pipeline_id="sub", root_pipeline_id="root"
        ),
        "end": NS(type=NodeType.EmptyEndEvent, target_nodes=[], parent_pipeline_id="sub", root_pipeline_id="root"),
    }
    runtime = NS(get_node=nodes.get)
    assert doctor._subprocess_completed(runtime, sub, state, snapshot)
    snapshot["end"].archived_time = 7
    assert not doctor._subprocess_completed(runtime, sub, state, snapshot)
    del snapshot["end"]
    assert not doctor._subprocess_completed(runtime, sub, state, snapshot)


def test_nested_lost_ack_rechecks_each_exit_and_only_wakes_parent(finished_duplicate):
    query, runtime, records, ticket, definitions = finished_duplicate
    del query[2:4]
    parent = query[0]
    parent.asleep = True
    parent.ack_num, parent.need_ack = 1, 2
    records["node"].name = states.FINISHED
    records["node"].archived_time = parent.last_heartbeat
    definitions["node"] = dict(type="ParallelGateway", root_pipeline_id="root", parent_pipeline_id="root")
    row = doctor._analyze("root", 600)[1][0]
    assert row["case"] == "nested_lost_ack"
    assert row["action"] == ("repair_ack", 1, "join", "root")
    with patch.object(doctor, "_claim_new_case", doctor._claim_new_case.__wrapped__), patch.object(
        doctor.transaction, "on_commit"
    ) as commit:
        query[1].current_node_id = "b_end"
        assert not doctor._claim_new_case(row, "root", 600)
        query.update.assert_not_called()
        query[1].current_node_id = "a_end"
        doctor.recover("root", dry_run=False)
    runtime.set_state.assert_not_called()
    runtime.execute.assert_not_called()
    commit.assert_called_once()
    commit.call_args.args[0]()
    runtime.execute.assert_called_once_with(
        process_id=1, node_id="join", root_pipeline_id="root", parent_pipeline_id="root"
    )


@pytest.mark.parametrize("target,version", [("node", "v1"), ("start", "v2")])
@pytest.mark.parametrize("changed", [False, True])
def test_running_replay_claim(engine, target, version, changed):
    process, state, records, runtime = engine
    process.save = MagicMock()
    heartbeat = process.last_heartbeat
    row = dict(
        pid=process.id,
        node="node",
        version="v1",
        heartbeat=heartbeat,
        action=("replay_running", process.id, target, "sub"),
        subprocess={"start_id": "start", "start_version": "v2"} if target == "start" else None,
        case=None,
        verdict="pending",
    )
    doctor.Process.objects.select_for_update.return_value.filter.return_value.first.return_value = process
    running = MagicMock()
    running.update.return_value = 0 if changed else 1
    doctor.State.objects.filter.side_effect = None
    doctor.State.objects.filter.return_value = running
    with patch.object(doctor, "_claim_running_replay", doctor._claim_running_replay.__wrapped__), patch.object(
        doctor, "_analyze", return_value=("root", [row])
    ) as analyze, patch.object(doctor.transaction, "on_commit") as commit, patch.object(
        doctor, "_resolve_root", return_value="root"
    ):
        report = doctor.recover("root", stuck_seconds=900, dry_run=False)
    analyze.assert_called_with("root", 900)
    doctor.State.objects.filter.assert_called_once_with(
        node_id=target, root_id="root", name=states.RUNNING, version=version
    )
    assert running.update.call_args.kwargs["name"] == states.READY
    assert running.update.call_args.kwargs["version"] not in ("v1", "v2")
    runtime.execute.assert_not_called()
    if changed:
        assert report.items[0].status == doctor.RecoveryStatus.SKIPPED_CHANGED
        process.save.assert_not_called()
        commit.assert_not_called()
        return
    assert process.last_heartbeat > heartbeat
    process.save.assert_called_once_with(update_fields=["last_heartbeat"])
    commit.assert_called_once()
    commit.call_args.args[0]()
    runtime.execute.assert_called_once_with(
        process_id=process.id, node_id=target, root_pipeline_id="root", parent_pipeline_id="sub"
    )


@pytest.fixture
def doctor_db(django_db_blocker):
    """使用独立内存库验证实际 ORM 更新与事务提交，不连接业务库。"""
    db = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    with patch.object(connections._connections, "default", db, create=True), django_db_blocker.unblock():
        with db.schema_editor() as editor:
            for model in (doctor.Process, doctor.State, doctor.Schedule):
                editor.create_model(model)
        old = timezone.now() - timedelta(hours=1)
        parent = doctor.Process.objects.create(
            current_node_id="fork", root_pipeline_id="root", pipeline_stack='["root"]', priority=1, asleep=False
        )
        doctor.Process.objects.update(last_heartbeat=old)
        for key in ("root", "fork"):
            doctor.State.objects.create(
                node_id=key, root_id="root", parent_id="root", version="v1", name=states.RUNNING, started_time=old
            )
        with patch.object(doctor, "BambooDjangoRuntime") as factory:
            runtime = factory.return_value
            runtime.set_state.side_effect = lambda **kw: StateMixin().set_state(send_post_set_state_signal=False, **kw)
            yield parent, runtime, old
        db.connection.close()


@pytest.fixture
def db_fork(doctor_db):
    parent, runtime, old = doctor_db
    nodes = {
        "fork": NS(
            type=NodeType.ParallelGateway,
            parent_pipeline_id="root",
            target_nodes=["a", "b"],
            converge_gateway_id="join",
        ),
        "join": NS(type=NodeType.ConvergeGateway),
    }
    runtime.get_node.side_effect = nodes.__getitem__
    for key in ("a", "b"):
        nodes[key] = NS(type=NodeType.ServiceActivity, target_nodes=["join"], parent_pipeline_id="root")
        doctor.Process.objects.create(
            parent_id=parent.id,
            current_node_id=key,
            destination_id="join",
            root_pipeline_id="root",
            pipeline_stack=parent.pipeline_stack,
            priority=1,
            dead=key == "a",
        )
    doctor.Process.objects.update(last_heartbeat=old)
    doctor.State.objects.create(
        node_id="a", root_id="root", parent_id="root", name=states.FINISHED, version="va", started_time=old
    )
    return parent, runtime, old


@pytest.mark.parametrize("wake", [True, False])
def test_fork_commit_and_no_repeat(db_fork, wake):
    parent, runtime, old = db_fork
    child = doctor.Process.objects.get(current_node_id="b")
    if wake:
        doctor.Process.objects.filter(pk=child.pk).update(dead=True)
        doctor.Process.objects.filter(pk=parent.pk).update(ack_num=2, asleep=True)
        doctor.State.objects.create(
            node_id="b", root_id="root", parent_id="root", name=states.FINISHED, version="vb", started_time=old
        )
    with transaction.atomic():
        doctor.recover("root", dry_run=False)
        runtime.execute.assert_not_called()
    parent.refresh_from_db()
    child.refresh_from_db()
    assert parent.last_heartbeat > old
    assert doctor._state("fork").name == states.FINISHED
    if wake:
        assert not parent.asleep
        assert (parent.current_node_id, parent.ack_num, parent.need_ack) == ("join", 0, -1)
    else:
        assert parent.asleep and (parent.ack_num, parent.need_ack) == (1, 2)
        assert child.last_heartbeat == parent.last_heartbeat
    assert not doctor.recover("root", dry_run=False).items
    runtime.execute.assert_called_once_with(
        process_id=parent.id if wake else child.id,
        node_id="join" if wake else "b",
        root_pipeline_id="root",
        parent_pipeline_id="root",
    )


def test_resume_fork_rolls_back_on_parent_error(db_fork):
    parent, runtime, old = db_fork
    from django.db.models.query import QuerySet

    update = QuerySet.update

    def fail_parent(query, **fields):
        if query.model is doctor.Process and "need_ack" in fields:
            raise RuntimeError("parent failed")
        return update(query, **fields)

    with patch.object(QuerySet, "update", fail_parent), pytest.raises(RuntimeError, match="parent failed"):
        doctor.recover("root", dry_run=False)
    assert doctor._state("fork").name == states.RUNNING
    assert not doctor.Process.objects.exclude(last_heartbeat=old).exists()
    runtime.execute.assert_not_called()


def test_replay_rejects_old_worker(doctor_db):
    parent, runtime, old = doctor_db
    runtime.get_node.return_value = NS(type=NodeType.EmptyStartEvent, parent_pipeline_id="root")
    doctor.recover("root", dry_run=False)
    state = doctor._state("fork")
    assert state.name == states.READY and state.version != "v1"
    runtime.set_state(node_id="fork", to_state=states.RUNNING, version=state.version)
    with pytest.raises(StateVersionNotMatchError):
        runtime.set_state(node_id="fork", to_state=states.FINISHED, version="v1")
    assert doctor._state("fork").name == states.RUNNING


def test_finished_root_reports_live_process(doctor_db):
    parent, runtime, old = doctor_db
    doctor.State.objects.update(name=states.FINISHED)
    (row,) = doctor._analyze("root", 600)[1]
    assert row["case"] == "finished_root_live_process" and row["action"] is None


@pytest.mark.parametrize("block", ["frozen", "revoked", "root_paused", "sub_paused", "loop"])
@pytest.mark.parametrize("kind", ["resume_fork", "wake_converge", "replay_running", "execute"])
def test_running_guards(fork_scene, kind, block):
    parent, state, records, runtime, gateway, children = fork_scene
    if kind == "wake_converge":
        children[1].dead = True
        records["b"] = NS(**{**vars(records["a"]), "node_id": "b"})
    elif kind in ("execute", "replay_running"):
        doctor.Process.objects.filter.return_value = ProcessQuery([parent])
        gateway.type = NodeType.EmptyStartEvent
        if kind == "execute":
            parent.pipeline_stack = '["root", "sub", "node"]'
            gateway.type = NodeType.SubProcess
            gateway.start_event_id = "start"
            runtime.get_node.side_effect = (
                lambda k: gateway if k == "node" else NS(type=NodeType.EmptyStartEvent, target_nodes=["next"])
            )
    assert doctor._analyze("root", 600)[1][0]["action"][0] == kind
    if block == "frozen":
        parent.frozen = True
    elif block == "loop":
        state.loop = 2
    elif block == "sub_paused":
        records["sub"].name = states.SUSPENDED
    else:
        records["root"].name = states.REVOKED if block == "revoked" else states.SUSPENDED
    assert all(row["action"] is None for row in doctor._analyze("root", 600)[1])


@pytest.mark.parametrize("completed", [True, False])
def test_finished_gateway_restores_missing_join(db_fork, completed):
    parent, runtime, old = db_fork
    doctor.State.objects.filter(node_id="fork").update(name=states.FINISHED)
    if not completed:
        doctor.State.objects.filter(node_id="a").delete()
        doctor.Process.objects.filter(current_node_id="a").update(dead=False)
    rows = doctor._analyze("root", 600)[1]
    assert [r["action"] for r in rows if r["action"]] == [("resume_fork", parent.id, "fork", "root")]
    with transaction.atomic():
        doctor.recover("root", dry_run=False)
        runtime.execute.assert_not_called()
    runtime.set_state.assert_not_called()
    parent.refresh_from_db()
    assert (parent.ack_num, parent.need_ack, parent.asleep) == (int(completed), 2, True)
    assert parent.last_heartbeat > old
    assert sorted(c.kwargs["node_id"] for c in runtime.execute.call_args_list) == (["b"] if completed else ["a", "b"])
    assert not doctor.recover("root", dry_run=False).items


@pytest.mark.parametrize("change", ["recent", "frozen", "partial", "suspended"])
def test_missing_join_never_dispatches_unprotected_children(db_fork, change):
    parent, runtime, old = db_fork
    doctor.State.objects.filter(node_id="fork").update(name=states.FINISHED)
    if change == "recent":
        doctor.Process.objects.filter(pk=parent.pk).update(last_heartbeat=timezone.now())
    elif change == "partial":
        doctor.Process.objects.filter(current_node_id="a").delete()
    else:
        doctor.Process.objects.filter(pk=parent.pk).update(**{change: True})
    assert not doctor.recover("root", dry_run=False).items
    runtime.execute.assert_not_called()


def test_terminal_sync_only_matching_flow_node(doctor_db):
    from backend.flow.models import FlowNode

    parent, runtime, old = doctor_db
    with connections["default"].schema_editor() as editor:
        editor.create_model(FlowNode)
    for version in ("v1", "v2"):
        FlowNode.objects.create(root_id="root", node_id="fork", version_id=version, status=states.RUNNING)
    row = dict(case="finished_root_running_node", action=("finish_control", parent.id, "fork", old), version="v1")
    with patch.object(doctor, "_finished_rows", return_value=[row]):
        assert doctor._repair_finished("root", row, 600)
    assert FlowNode.objects.get(version_id="v1").status == states.FINISHED
    assert FlowNode.objects.get(version_id="v2").status == states.RUNNING


def test_retired_duplicate_keeps_destination(db_fork):
    parent, runtime, old = db_fork
    doctor.State.objects.filter(node_id="a").delete()
    doctor.Process.objects.update(dead=False)
    extra = doctor.Process.objects.create(
        parent_id=parent.id, current_node_id="a", destination_id="join", root_pipeline_id="root", priority=1
    )
    row = dict(
        case="duplicate_fork_unstarted", action=("resume_fork", parent.id, "fork", "root"), version="v1", heartbeat=old
    )
    with patch.object(doctor, "_analyze", return_value=("root", [row])):
        assert doctor._resume_duplicates(runtime, "root", row, 600)
    extra.refresh_from_db()
    assert extra.dead and extra.destination_id == "join"
    assert not doctor._fork_candidates([extra], {"a", "b"}, "join")


def test_recheck_root_subprocess_entry_after_suspend(stacked_entry):
    process, records, runtime = stacked_entry
    records.pop("start")
    row = doctor._analyze("root", 600)[1][0]
    assert row["action"][0] == "execute"
    records["root"].name = states.SUSPENDED
    doctor.State.objects.select_for_update.return_value.filter.side_effect = None
    assert not doctor._claim_dispatch.__wrapped__(row, 600, "root", runtime)


@pytest.mark.parametrize("blocked", [False, True])
def test_ready_dispatch_claim_prevents_repeat(doctor_db, blocked):
    parent, runtime, _ = doctor_db
    doctor.State.objects.filter(node_id="fork").update(name=states.READY)
    doctor.Process.objects.filter(pk=parent.pk).update(frozen=blocked)
    runtime.get_node.return_value = NS(type=NodeType.ServiceActivity, parent_pipeline_id="root", target_nodes=["next"])
    for _ in range(2):
        doctor.recover("root", dry_run=False)
    assert runtime.execute.call_count == (0 if blocked else 1)


def test_finished_gateway_cannot_skip_intermediate_step(db_fork):
    parent, runtime, old = db_fork
    doctor.Process.objects.filter(parent_id=parent.id).update(dead=True)
    doctor.State.objects.filter(node_id="fork").update(name=states.FINISHED)
    doctor.State.objects.create(
        node_id="b", root_id="root", parent_id="root", name=states.FINISHED, version="vb", started_time=old
    )
    runtime.get_node("a").target_nodes = ["a2"]
    assert not any(row["action"] for row in doctor._analyze("root", 600)[1])
    doctor.recover("root", dry_run=False)
    runtime.execute.assert_not_called()


@pytest.mark.parametrize("minutes", [60, -1])
def test_unlocked_timer_waits_for_due_time_and_grace_period(locked_timer, minutes):
    _, schedule, runtime = locked_timer
    schedule.scheduling = False
    runtime.get_execution_data_outputs.return_value = {"timing_time": timezone.now() + timedelta(minutes=minutes)}
    row = doctor._analyze("root", 600)[1][0]
    assert row["action"] is None and row["case"] is None and "人工" not in row["verdict"]


@pytest.mark.parametrize("loop", [1, 2])
def test_retry_only_dispatches_unstarted_successor(doctor_db, loop):
    parent, runtime, _ = doctor_db
    doctor.State.objects.filter(node_id="fork").update(name=states.FINISHED, retry=1, loop=loop)
    runtime.get_node.return_value = NS(type=NodeType.ServiceActivity, parent_pipeline_id="root", target_nodes=["next"])
    doctor.recover("root", dry_run=False)
    if loop == 1:
        runtime.execute.assert_called_once_with(
            process_id=parent.id, node_id="next", root_pipeline_id="root", parent_pipeline_id="root"
        )
    else:
        runtime.execute.assert_not_called()


@pytest.mark.parametrize("mode", ["chain", "sub", "conditional", "gap", "unfinished_sub", "duplicate"])
def test_joined_paths_require_completed_steps(db_fork, mode):
    parent, runtime, old = db_fork
    nodes = runtime.get_node.side_effect.__self__
    doctor.State.objects.filter(node_id="fork").update(name=states.FINISHED)
    if mode == "conditional":
        nodes["fork"].type = NodeType.ConditionalParallelGateway
        nodes["fork"].target_nodes.append("unused")
    sub = mode in ("sub", "unfinished_sub")
    if sub:
        nodes["a"].type = NodeType.SubProcess
        nodes["tail"] = NS(type=NodeType.EmptyEndEvent, parent_pipeline_id="a")
    else:
        nodes["a"].target_nodes = ["tail"]
        nodes["tail"] = NS(type=NodeType.ServiceActivity, parent_pipeline_id="root", target_nodes=["join"])
    for key in ("tail", "b"):
        doctor.State.objects.create(
            node_id=key,
            root_id="root",
            parent_id="a" if sub and key == "tail" else "root",
            name=states.FINISHED,
            version="v" + key,
            started_time=old,
        )
    if mode in ("gap", "unfinished_sub"):
        doctor.State.objects.filter(node_id="a").update(name=states.RUNNING)
    doctor.Process.objects.filter(current_node_id="a").update(current_node_id="tail")
    doctor.Process.objects.filter(current_node_id="b").update(
        dead=True, current_node_id="tail" if mode == "duplicate" else "b"
    )
    doctor.recover("root", dry_run=False)
    if mode in ("gap", "unfinished_sub", "duplicate"):
        runtime.execute.assert_not_called()
    else:
        runtime.execute.assert_called_once_with(
            process_id=parent.id, node_id="join", root_pipeline_id="root", parent_pipeline_id="root"
        )
