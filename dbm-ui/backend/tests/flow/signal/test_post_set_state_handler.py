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
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from backend.configuration.constants import DBType
from backend.flow.consts import StateType
from backend.flow.engine.bamboo.engine import BambooEngine
from backend.flow.models import FlowNode, FlowTree
from backend.flow.signal.handlers import post_set_state_signal_handler
from backend.tests.mock_data import constant
from backend.ticket.builders.mysql.mysql_import_sqlfile import MysqlSqlImportFlowBuilder
from backend.ticket.constants import TicketType
from backend.ticket.flow_manager.inner import InnerFlow

pytestmark = pytest.mark.django_db


def _flow_tree_queries(ctx, prefix):
    return [
        q["sql"]
        for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(prefix) and "flow_tree" in q["sql"].lower()
    ]


@patch("backend.flow.signal.handlers.call_ticket_handler")
@patch("backend.flow.signal.handlers.callback_ticket")
@patch("backend.flow.signal.handlers.BambooEngine.get_pipeline_states")
def test_post_set_state_updates_only_status_and_updated_at(mock_states, mock_callback, mock_ticket_handler):
    """状态信号回写 FlowTree 时，SELECT 不拉 tree JSON，UPDATE 仅更新 status/updated_at"""
    root_id = "state_signal_opt_root_001"
    node_id = "state_signal_opt_node_001"
    tree_payload = {"id": root_id, "activities": {"n1": {"name": "huge_node"}}}
    FlowTree.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        uid="2741704",
        db_type=DBType.MySQL.value,
        ticket_type=TicketType.TENDBCLUSTER_NODE_REBALANCE.value,
        root_id=root_id,
        tree=tree_payload,
        status=StateType.RUNNING.value,
        created_by="admin",
    )
    FlowNode.objects.create(uid="2741704", root_id=root_id, node_id=node_id, status=StateType.RUNNING.value)
    mock_states.return_value = SimpleNamespace(data={root_id: {"state": StateType.FINISHED}})

    with CaptureQueriesContext(connection) as ctx:
        post_set_state_signal_handler(
            sender=None,
            node_id=node_id,
            to_state=StateType.FINISHED,
            version="v1",
            root_id=root_id,
        )

    select_sqls = _flow_tree_queries(ctx, "SELECT")
    update_sqls = _flow_tree_queries(ctx, "UPDATE")
    assert len(select_sqls) == 1
    assert '"tree"' not in select_sqls[0] and "`tree`" not in select_sqls[0]
    assert len(update_sqls) == 1
    assert '"tree"' not in update_sqls[0] and "`tree`" not in update_sqls[0]
    assert "status" in update_sqls[0] and "updated_at" in update_sqls[0]

    tree = FlowTree.objects.get(root_id=root_id)
    assert tree.status == StateType.FINISHED
    assert tree.tree == tree_payload
    mock_callback.assert_called_once_with("2741704", root_id)
    mock_ticket_handler.assert_called_once()


@patch("backend.flow.engine.bamboo.engine.api.run_pipeline")
@patch("backend.flow.engine.bamboo.engine.builder.build_tree")
def test_bamboo_engine_run_does_not_redundant_update_flow_tree(mock_build_tree, mock_run_pipeline):
    """BambooEngine.run 创建 FlowTree 后不再冗余执行全行 UPDATE"""
    root_id = "engine_run_no_dup_update_001"
    mock_build_tree.return_value = {"id": root_id, "activities": {}}
    mock_run_pipeline.return_value = SimpleNamespace(result=True)

    engine = BambooEngine(
        root_id=root_id,
        data={
            "uid": 10001,
            "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value,
            "bk_biz_id": constant.BK_BIZ_ID,
            "created_by": "admin",
        },
    )
    engine.builder = MagicMock()
    engine.builder.build_tree.return_value = object()

    with CaptureQueriesContext(connection) as ctx:
        engine.run()

    assert len(_flow_tree_queries(ctx, "INSERT")) == 1
    assert _flow_tree_queries(ctx, "UPDATE") == []
    assert FlowTree.objects.filter(root_id=root_id).exists()


@patch("backend.ticket.builders.mysql.mysql_import_sqlfile.BambooEngine.get_node_input_data")
@patch("backend.ticket.builders.mysql.mysql_import_sqlfile.SQLHandler.delete_user_semantic_tasks")
def test_patch_sqlimport_ticket_detail_updates_only_uid(mock_delete_tasks, mock_get_input):
    """关联语义执行 FlowTree 单据号时仅更新 uid/updated_at，且缺失时仍抛 DoesNotExist"""
    root_id = "sqlimport_opt_root_001"
    tree_payload = {"id": root_id, "activities": {"a1": {}}}
    FlowTree.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        uid=None,
        db_type=DBType.MySQL.value,
        ticket_type=TicketType.MYSQL_SEMANTIC_CHECK.value,
        root_id=root_id,
        tree=tree_payload,
        status=StateType.FINISHED.value,
        created_by="admin",
    )
    FlowNode.objects.create(uid="", root_id=root_id, node_id="first_node_001", status=StateType.FINISHED.value)
    mock_get_input.return_value = SimpleNamespace(data={"global_data": {"remark": "from semantic"}})

    ticket = SimpleNamespace(
        id=88888,
        bk_biz_id=constant.BK_BIZ_ID,
        creator="admin",
        details={"root_id": root_id},
        remark="",
    )

    with CaptureQueriesContext(connection) as ctx:
        MysqlSqlImportFlowBuilder.patch_sqlimport_ticket_detail(ticket=ticket, cluster_type=DBType.MySQL)

    select_sqls = _flow_tree_queries(ctx, "SELECT")
    update_sqls = _flow_tree_queries(ctx, "UPDATE")
    assert len(select_sqls) == 1
    assert '"tree"' not in select_sqls[0] and "`tree`" not in select_sqls[0]
    assert len(update_sqls) == 1
    assert '"tree"' not in update_sqls[0] and "`tree`" not in update_sqls[0]
    assert "uid" in update_sqls[0] and "updated_at" in update_sqls[0]

    tree = FlowTree.objects.get(root_id=root_id)
    assert tree.uid == "88888"
    assert tree.tree == tree_payload

    missing_ticket = SimpleNamespace(
        id=88889,
        bk_biz_id=constant.BK_BIZ_ID,
        creator="admin",
        details={"root_id": "non_existent_root_id"},
        remark="",
    )
    with pytest.raises(FlowTree.DoesNotExist):
        MysqlSqlImportFlowBuilder.patch_sqlimport_ticket_detail(ticket=missing_ticket, cluster_type=DBType.MySQL)


def test_inner_flow_tree_does_not_load_tree_json():
    """InnerFlow 读取流程树时不加载 tree JSON，状态与时间字段可正常使用，且只查询一次"""
    root_id = "inner_flow_defer_root_001"
    FlowTree.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        uid="2741705",
        db_type=DBType.MySQL.value,
        ticket_type=TicketType.MYSQL_SINGLE_APPLY.value,
        root_id=root_id,
        tree={"id": root_id, "activities": {"n1": {}}},
        status=StateType.FINISHED.value,
        created_by="admin",
    )
    inner_flow = InnerFlow.__new__(InnerFlow)
    inner_flow.root_id = root_id

    with CaptureQueriesContext(connection) as ctx:
        flow_tree = inner_flow.flow_tree
        assert flow_tree.status == StateType.FINISHED
        assert flow_tree.created_at and flow_tree.updated_at
        assert inner_flow.flow_tree is flow_tree

    select_sqls = _flow_tree_queries(ctx, "SELECT")
    assert len(select_sqls) == 1
    assert '"tree"' not in select_sqls[0] and "`tree`" not in select_sqls[0]

    missing_flow = InnerFlow.__new__(InnerFlow)
    missing_flow.root_id = "non_existent_root_id"
    assert missing_flow.flow_tree is None
