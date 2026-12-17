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
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from bamboo_engine import states
from bamboo_engine.eri import NodeType
from django.utils import timezone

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
    with patch.multiple(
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
        runtime.get_node.return_value = NS(type=NodeType.EmptyEndEvent, target_nodes=["next"])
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
    with patch.object(doctor, "_unchanged", return_value=True):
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
    with patch.object(doctor, "_unchanged", return_value=False):
        report = doctor.StuckFlowDoctor().recover("node", dry_run=False)
    assert report.items[0].status == doctor.RecoveryStatus.SKIPPED_CHANGED
    engine[3].execute.assert_not_called()


def test_dispatch_error_propagates_without_retry(engine):
    engine[3].execute.side_effect = RuntimeError("broker error")
    with patch.object(doctor, "_unchanged", return_value=True), pytest.raises(RuntimeError):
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


def test_running_subprocess_already_stacked(engine):
    process, _, records, runtime = engine
    process.current_node_id = "sub"
    records.pop("node")
    node = NS(type=NodeType.SubProcess, start_event_id="start")
    start = NS(type=NodeType.EmptyStartEvent, target_nodes=["activity"])
    runtime.get_node.side_effect = lambda node_id: node if node_id == "sub" else start
    assert doctor._analyze("root", 600)[1][0]["action"] == ("execute", 1, "start", "sub")
    records["activity"] = NS(name=states.RUNNING)
    assert doctor._analyze("root", 600)[1][0]["action"] is None


@pytest.mark.parametrize("targets,valid", [(["a", "b"], True), (["a", "b", "c"], False)])
def test_fork_requires_complete_unique_branches(engine, targets, valid):
    process, _, records, _ = engine
    node = NS(target_nodes=targets, converge_gateway_id="join")
    records["a"] = NS(name=states.FINISHED)
    children = [
        NS(current_node_id="a", destination_id="join", dead=True),
        NS(current_node_id="b", destination_id="join", dead=False, suspended=False),
        NS(current_node_id="old", destination_id="old_join", dead=True),
    ]
    owned, pending, done, actual_valid = doctor._fork_snapshot(process, node, children)
    assert len(owned) == 2
    assert actual_valid is valid
    if valid:
        assert pending == [children[1]]
        assert done == [children[0]]


def test_resume_fork_owns_stale_pending_child(engine):
    parent, state, records, runtime = engine
    parent.need_ack = -1
    state.name = states.RUNNING
    gateway = NS(type=NodeType.ParallelGateway, target_nodes=["a", "b"], converge_gateway_id="join")
    runtime.get_node.side_effect = lambda key: gateway if key == "node" else NS(type=NodeType.ServiceActivity)
    records["a"] = NS(name=states.FINISHED)
    done = NS(
        id=2, parent_id=1, dead=True, current_node_id="a", destination_id="join", last_heartbeat=parent.last_heartbeat
    )
    pending = NS(**{**vars(parent), "id": 3, "parent_id": 1, "current_node_id": "b", "destination_id": "join"})
    doctor.Process.objects.filter.return_value = ProcessQuery([parent, done, pending])
    _, rows = doctor._analyze("root", 600)
    assert [row["action"] for row in rows] == [("resume_fork", 1, "node", "sub"), None]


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
