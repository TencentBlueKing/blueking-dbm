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
from unittest.mock import patch

from django.test import TestCase

from backend.db_meta.exceptions import ClusterExclusiveOperateException
from backend.flow.consts import StateType
from backend.flow.models import FlowTree
from backend.ticket.constants import (
    FlowContext,
    FlowErrCode,
    FlowRetryType,
    FlowType,
    TicketFlowStatus,
    TicketStatus,
    TicketType,
    TodoStatus,
    TodoType,
)
from backend.ticket.exceptions import AppBaseException
from backend.ticket.flow_manager.inner import InnerFlow
from backend.ticket.handler import TicketHandler
from backend.ticket.models import ClusterOperateRecord, Flow, Ticket


class ForceRetryExclusiveFlowTest(TestCase):
    def _create_ticket(self, status=TicketStatus.FAILED, ticket_type=TicketType.MYSQL_HA_APPLY, details=None):
        return Ticket.objects.create(
            bk_biz_id=1,
            ticket_type=ticket_type,
            status=status,
            creator="tester",
            updater="tester",
            remark="force retry exclusive test",
            details=details or {},
        )

    def _create_flow(
        self,
        ticket,
        flow_type=FlowType.INNER_FLOW,
        status=TicketFlowStatus.FAILED,
        err_code=FlowErrCode.MANUAL_EXCLUSIVE_ERROR.value,
        err_msg="当前操作存在执行互斥",
        flow_obj_id="root-exclusive-1",
        retry_type=FlowRetryType.MANUAL_RETRY,
        context=None,
    ):
        return Flow.objects.create(
            ticket=ticket,
            flow_type=flow_type,
            flow_alias="inner",
            flow_obj_id=flow_obj_id,
            details={},
            status=status,
            err_code=err_code,
            err_msg=err_msg,
            retry_type=retry_type,
            context=context if context is not None else {"ack": True},
        )

    def test_force_retry_manual_exclusive_success_and_context_filter(self):
        # 构造一张运行中的冲突单及其 ClusterOperateRecord，验证强制跳过不会改动冲突单记录
        conflict_ticket = self._create_ticket(status=TicketStatus.RUNNING)
        conflict_flow = self._create_flow(
            conflict_ticket,
            status=TicketFlowStatus.RUNNING,
            err_code=None,
            err_msg=None,
            flow_obj_id="root-conflict-1",
        )
        conflict_record = ClusterOperateRecord.objects.create(
            cluster_id=101,
            flow=conflict_flow,
            ticket=conflict_ticket,
            creator="tester",
            unlock_ticket_type_condition=[],
        )

        ticket = self._create_ticket(status=TicketStatus.FAILED, details={"cluster_id": 101})
        flow = self._create_flow(
            ticket,
            context={"ack": True, FlowContext.NEXT_FLOW.value: 9999},
        )
        # 创建失败态 InnerFlow 时 post_save 信号会自动生成 INNER_FAILED Todo
        fail_todo = flow.todo_of_flow.filter(type=TodoType.INNER_FAILED).first()
        self.assertIsNotNone(fail_todo)
        self.assertEqual(fail_todo.status, TodoStatus.TODO)

        with (
            patch.object(InnerFlow, "check_exclusive_operations") as mock_check,
            patch.object(InnerFlow, "callback") as mock_callback,
            patch.object(InnerFlow, "_run") as mock_run,
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=False),
        ):
            res = TicketHandler.force_retry_exclusive_flow(
                ticket_id=ticket.id,
                operator="dba_alice",
                remark="紧急放行",
            )

        mock_check.assert_not_called()
        mock_callback.assert_called_once()
        mock_run.assert_called_once()

        flow.refresh_from_db()
        fail_todo.refresh_from_db()
        conflict_record.refresh_from_db()

        self.assertEqual(flow.status, TicketFlowStatus.RUNNING)
        self.assertIsNone(flow.err_code)
        self.assertIsNone(flow.err_msg)
        self.assertTrue(flow.context.get(FlowContext.ACK.value))
        self.assertEqual(flow.context.get(FlowContext.NEXT_FLOW.value), 9999)

        skip_info = flow.context.get(FlowContext.SKIP_EXCLUSIVE.value)
        self.assertTrue(skip_info["enabled"])
        self.assertEqual(skip_info["operator"], "dba_alice")
        self.assertEqual(skip_info["remark"], "紧急放行")
        self.assertTrue(skip_info["operate_at"])

        # 验证返回值摘要
        self.assertEqual(res["ticket_id"], ticket.id)
        self.assertEqual(res["flow_id"], flow.id)
        self.assertEqual(res["status"], TicketFlowStatus.RUNNING)
        self.assertEqual(res["skip_exclusive"], skip_info)

        # 验证 JSONField ORM 过滤
        self.assertTrue(Flow.objects.filter(id=flow.id, context__skip_exclusive__enabled=True).exists())
        self.assertTrue(Flow.objects.filter(id=flow.id, context__skip_exclusive__operator="dba_alice").exists())
        self.assertTrue(Flow.objects.filter(id=flow.id, context__has_key="skip_exclusive").exists())

        # 验证 INNER_FAILED todo 被关闭、冲突单记录未被篡改、本单正常写入 ClusterOperateRecord
        self.assertEqual(fail_todo.status, TodoStatus.DONE_SUCCESS)
        self.assertEqual(conflict_record.unlock_ticket_type_condition, [])
        self.assertTrue(ClusterOperateRecord.objects.filter(ticket=ticket, flow=flow, cluster_id=101).exists())

    def test_force_retry_auto_exclusive_success(self):
        ticket = self._create_ticket(status=TicketStatus.RUNNING)
        self._create_flow(
            ticket,
            status=TicketFlowStatus.RUNNING,
            err_code=FlowErrCode.AUTO_EXCLUSIVE_ERROR.value,
            retry_type=FlowRetryType.AUTO_RETRY,
            flow_obj_id="root-auto-exclusive-1",
        )

        with (
            patch.object(InnerFlow, "check_exclusive_operations") as mock_check,
            patch.object(InnerFlow, "callback") as mock_callback,
            patch.object(InnerFlow, "_run") as mock_run,
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=False),
        ):
            res = TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="dba_bob")

        mock_check.assert_not_called()
        mock_callback.assert_called_once()
        mock_run.assert_called_once()
        self.assertEqual(res["status"], TicketFlowStatus.RUNNING)
        self.assertTrue(res["skip_exclusive"]["enabled"])

    def test_force_retry_async_build_preserves_context_fields(self):
        ticket = self._create_ticket(status=TicketStatus.FAILED)
        flow = self._create_flow(ticket, flow_obj_id="root-async-1")

        with (
            patch.object(InnerFlow, "check_exclusive_operations") as mock_check,
            patch.object(InnerFlow, "callback"),
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=True),
            patch("backend.ticket.flow_manager.inner.async_run_flow.apply_async") as mock_apply_async,
        ):
            TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="dba_async", remark="async")

        mock_check.assert_not_called()
        mock_apply_async.assert_called_once()

        flow.refresh_from_db()
        self.assertTrue(flow.context.get(FlowContext.ACK.value))
        self.assertTrue(flow.context.get(FlowContext.BUILD_TASK_ID.value))
        self.assertTrue(flow.context.get(FlowContext.SKIP_EXCLUSIVE.value)["enabled"])
        self.assertEqual(flow.context.get(FlowContext.SKIP_EXCLUSIVE.value)["operator"], "dba_async")

    def test_subsequent_build_failure_keeps_skip_context_and_normal_retry_clears_it(self):
        ticket = self._create_ticket(status=TicketStatus.FAILED)
        flow = self._create_flow(ticket, flow_obj_id="root-build-fail-1")

        # 第一次强制跳过互斥，但在 _run 流程树构建阶段报错
        with (
            patch.object(InnerFlow, "check_exclusive_operations") as mock_check,
            patch.object(InnerFlow, "callback"),
            patch.object(InnerFlow, "_run", side_effect=RuntimeError("build tree failed")),
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=False),
        ):
            res = TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="dba_alice", remark="first")

        mock_check.assert_not_called()
        flow.refresh_from_db()
        self.assertEqual(flow.status, TicketFlowStatus.FAILED)
        self.assertEqual(flow.err_code, FlowErrCode.GENERAL_ERROR.value)
        self.assertIn("build tree failed", flow.err_msg)
        # 失败当下保留 skip_exclusive 供审计
        self.assertTrue(flow.context[FlowContext.SKIP_EXCLUSIVE.value]["enabled"])
        self.assertEqual(res["status"], TicketFlowStatus.FAILED)

        # 后续触发普通重试时，应清空 skip_exclusive 并重新执行互斥校验
        with (
            patch.object(
                InnerFlow,
                "check_exclusive_operations",
                side_effect=ClusterExclusiveOperateException("still exclusive"),
            ) as mock_check_again,
            patch.object(InnerFlow, "_run") as mock_run_again,
        ):
            InnerFlow(flow).retry()

        mock_check_again.assert_called_once()
        mock_run_again.assert_not_called()
        flow.refresh_from_db()
        self.assertNotIn(FlowContext.SKIP_EXCLUSIVE.value, flow.context)
        self.assertEqual(flow.err_code, FlowErrCode.MANUAL_EXCLUSIVE_ERROR.value)

    def test_quick_inner_flow_skip_exclusive(self):
        ticket = self._create_ticket(status=TicketStatus.FAILED)
        flow = self._create_flow(ticket, flow_type=FlowType.QUICK_INNER_FLOW, flow_obj_id="root-quick-1")

        with (
            patch.object(InnerFlow, "check_exclusive_operations") as mock_check,
            patch.object(InnerFlow, "callback"),
            patch.object(InnerFlow, "_run") as mock_run,
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=False),
            patch("backend.ticket.flow_manager.manager.TicketFlowManager.run_next_flow") as mock_next,
        ):
            TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="dba_quick")

        mock_check.assert_not_called()
        mock_run.assert_called_once()
        mock_next.assert_called_once()
        flow.refresh_from_db()
        self.assertTrue(flow.context[FlowContext.SKIP_EXCLUSIVE.value]["enabled"])

    def test_concurrent_ack_conflict_raises(self):
        ticket = self._create_ticket(status=TicketStatus.FAILED)
        self._create_flow(ticket, flow_obj_id="root-ack-conflict-1")

        with patch.object(InnerFlow, "check_flow_ack", return_value=True):
            with self.assertRaises(AppBaseException) as ctx:
                TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="dba_alice")

        self.assertIn("并发重试冲突", str(ctx.exception))

    def test_validation_guards(self):
        # 1. operator 为空
        ticket = self._create_ticket(status=TicketStatus.FAILED)
        self._create_flow(ticket, flow_obj_id="root-guard-1")
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=ticket.id, operator="   ")

        # 2. 单据处于终态（Flow 创建后会触发 post_save 刷新单据状态，因此再显式置为终态）
        for finished_status in (TicketStatus.SUCCEEDED, TicketStatus.TERMINATED, TicketStatus.REVOKED):
            t_done = self._create_ticket(status=finished_status)
            self._create_flow(t_done, flow_obj_id=f"root-done-{finished_status}")
            Ticket.objects.filter(id=t_done.id).update(status=finished_status)
            with self.assertRaises(AppBaseException):
                TicketHandler.force_retry_exclusive_flow(ticket_id=t_done.id, operator="dba_alice")

        # 3. 非互斥失败（GENERAL_ERROR）
        t_gen = self._create_ticket(status=TicketStatus.FAILED)
        f_gen = self._create_flow(
            t_gen,
            err_code=FlowErrCode.GENERAL_ERROR.value,
            err_msg="other error",
            flow_obj_id="root-gen-1",
        )
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=t_gen.id, operator="dba_alice")
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=t_gen.id, flow_id=f_gen.id, operator="dba_alice")

        # 4. 非 InnerFlow 类型
        t_pause = self._create_ticket(status=TicketStatus.FAILED)
        f_pause = self._create_flow(
            t_pause,
            flow_type=FlowType.PAUSE,
            flow_obj_id="root-pause-1",
        )
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=t_pause.id, flow_id=f_pause.id, operator="dba_alice")

        # 5. 已存在 FlowTree
        t_tree = self._create_ticket(status=TicketStatus.FAILED)
        f_tree = self._create_flow(t_tree, flow_obj_id="root-has-tree-1")
        FlowTree.objects.create(
            uid=t_tree.id,
            ticket_type=t_tree.ticket_type,
            root_id=f_tree.flow_obj_id,
            tree={},
            bk_biz_id=1,
            status=StateType.FAILED,
            created_by="tester",
        )
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=t_tree.id, operator="dba_alice")

        # 6. 多个互斥失败节点未传 flow_id 时拒绝，传 flow_id 时允许
        t_multi = self._create_ticket(status=TicketStatus.FAILED)
        f_m1 = self._create_flow(t_multi, flow_obj_id="root-multi-1")
        f_m2 = self._create_flow(t_multi, flow_obj_id="root-multi-2")
        with self.assertRaises(AppBaseException):
            TicketHandler.force_retry_exclusive_flow(ticket_id=t_multi.id, operator="dba_alice")

        with (
            patch.object(InnerFlow, "check_exclusive_operations"),
            patch.object(InnerFlow, "callback"),
            patch.object(InnerFlow, "_run"),
            patch("backend.ticket.flow_manager.inner.BuilderFactory.is_async_build_ticket", return_value=False),
        ):
            res = TicketHandler.force_retry_exclusive_flow(ticket_id=t_multi.id, flow_id=f_m2.id, operator="dba_alice")
        self.assertEqual(res["flow_id"], f_m2.id)
        f_m1.refresh_from_db()
        self.assertNotIn(FlowContext.SKIP_EXCLUSIVE.value, f_m1.context)
