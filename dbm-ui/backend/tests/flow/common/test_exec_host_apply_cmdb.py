# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend import env
from backend.db_meta.enums import ClusterType
from backend.db_services.dbresource.constants import RESOURCE_POOL_PUBLIC_TYPE
from backend.db_services.ipchooser.constants import DB_MANAGE_SET
from backend.flow.consts import CloudServiceModuleName
from backend.flow.engine.bamboo.scene.common.exec_host_apply import ExecHostApplyFlow
from backend.flow.engine.bamboo.scene.common.machine_os_init import resolve_recycle_resource_type
from backend.flow.plugins.components.collections.common.exec_host.apply_transfer import (
    ExecHostApplyTransferComponent,
    ExecHostApplyTransferService,
)
from backend.flow.utils.exec_host.cmdb import (
    EXEC_HOST_CC_MODULE,
    EXEC_HOST_CC_SET,
    get_or_create_exec_host_module,
    platform_bk_biz_id,
    transfer_exec_hosts_to_platform_module,
)
from backend.ticket.builders.common.recycle import RecycleOldHostFlowBuilder
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket

_CAPTURED_ACTS = []


class _CapturingPipeline:
    def __init__(self, root_id=None, data=None):
        self.root_id = root_id
        self.data = data
        self.acts = []
        _CAPTURED_ACTS.clear()
        _CAPTURED_ACTS.extend(self.acts)

    def add_act(self, **kwargs):
        self.acts.append(kwargs)
        _CAPTURED_ACTS.append(kwargs)

    def run_pipeline(self):
        return None


def _transfer_data(nodes, ticket_biz=99):
    return SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"nodes": {"exechost": nodes}, "bk_cloud_id": 0},
            "global_data": {"bk_biz_id": ticket_biz, "nodes": {"exechost": nodes}},
        }.get(key),
        outputs=SimpleNamespace(),
    )


def test_exec_host_cc_names_reuse_manage_set_and_service_module():
    assert EXEC_HOST_CC_SET == DB_MANAGE_SET == "db.manage.set"
    assert EXEC_HOST_CC_MODULE == CloudServiceModuleName.EXECHOST.value == "exechost.service.module"


@patch("backend.flow.engine.bamboo.scene.common.exec_host_apply.Builder", _CapturingPipeline)
@patch("backend.flow.engine.bamboo.scene.common.exec_host_apply.make_sa_init_act")
def test_apply_flow_orders_sa_init_cmdb_transfer_then_register(mock_sa_init):
    mock_sa_init.return_value = {
        "act_name": "执行sa初始化",
        "act_component_code": "sa_machine_init",
        "kwargs": {"ips": ["127.0.0.21"], "bk_biz_id": 99},
    }
    ExecHostApplyFlow(
        root_id="apply-root",
        data={
            "bk_biz_id": 99,
            "bk_cloud_id": 0,
            "nodes": {"exechost": [{"ip": "127.0.0.21", "bk_host_id": 200121, "bk_cloud_id": 0}]},
        },
    ).run_flow()
    codes = [act["act_component_code"] for act in _CAPTURED_ACTS]
    assert codes == [
        "exec_host_apply_precheck",
        "sa_machine_init",
        "exec_host_apply_transfer",
        "exec_host_apply_register",
    ]
    assert _CAPTURED_ACTS[2]["kwargs"]["nodes"]["exechost"][0]["bk_host_id"] == 200121
    assert _CAPTURED_ACTS[3]["kwargs"]["bk_biz_id"] == platform_bk_biz_id()
    mock_sa_init.assert_called_once()


@patch("backend.flow.engine.bamboo.scene.common.exec_host_apply.Builder", _CapturingPipeline)
@patch("backend.flow.engine.bamboo.scene.common.exec_host_apply.make_sa_init_act", return_value=None)
def test_apply_flow_cmdb_transfer_precedes_register_without_sa(_mock_sa_init):
    ExecHostApplyFlow(
        root_id="apply-root",
        data={
            "bk_biz_id": 99,
            "nodes": {"exechost": [{"ip": "127.0.0.22", "bk_host_id": 200122}]},
        },
    ).run_flow()
    codes = [act["act_component_code"] for act in _CAPTURED_ACTS]
    assert codes == ["exec_host_apply_precheck", "exec_host_apply_transfer", "exec_host_apply_register"]
    assert _CAPTURED_ACTS[2]["kwargs"]["bk_biz_id"] == int(env.DBA_APP_BK_BIZ_ID)


@patch("backend.flow.utils.exec_host.cmdb.get_or_create_cmdb_module_with_name", return_value=3101)
@patch("backend.flow.utils.exec_host.cmdb.get_or_create_set_with_name", return_value=2101)
def test_get_or_create_exec_host_module_uses_platform_manage_set(mock_set, mock_module):
    bk_biz_id, bk_set_id, bk_module_id = get_or_create_exec_host_module()
    assert bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    assert bk_set_id == 2101
    assert bk_module_id == 3101
    mock_set.assert_called_once_with(bk_biz_id=bk_biz_id, bk_set_name="db.manage.set")
    mock_module.assert_called_once_with(bk_biz_id=bk_biz_id, bk_set_id=2101, bk_module_name="exechost.service.module")


@patch("backend.flow.utils.exec_host.cmdb.CcManage")
@patch("backend.flow.utils.exec_host.cmdb.get_or_create_cmdb_module_with_name", return_value=3101)
@patch("backend.flow.utils.exec_host.cmdb.get_or_create_set_with_name", return_value=2101)
def test_transfer_exec_hosts_always_targets_platform_biz(mock_set, mock_module, mock_cc_cls):
    mock_cc = MagicMock()
    mock_cc_cls.return_value = mock_cc
    bk_biz_id, bk_module_id = transfer_exec_hosts_to_platform_module([200123, 200123])
    assert bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    assert bk_module_id == 3101
    mock_cc_cls.assert_called_once_with(bk_biz_id, ClusterType.ExecHost.value)
    mock_cc.transfer_host_module.assert_called_once_with(bk_host_ids=[200123], target_module_ids=[3101])
    mock_set.assert_called_once()
    mock_module.assert_called_once()


@patch("backend.flow.utils.exec_host.cmdb.CcManage")
@patch("backend.flow.utils.exec_host.cmdb.get_or_create_cmdb_module_with_name", return_value=3101)
@patch("backend.flow.utils.exec_host.cmdb.get_or_create_set_with_name", return_value=2101)
def test_transfer_exec_hosts_retry_is_idempotent(_mock_set, _mock_module, mock_cc_cls):
    mock_cc = MagicMock()
    mock_cc_cls.return_value = mock_cc
    first = transfer_exec_hosts_to_platform_module([200124])
    second = transfer_exec_hosts_to_platform_module([200124])
    assert first == second == (int(env.DBA_APP_BK_BIZ_ID), 3101)
    assert mock_cc.transfer_host_module.call_count == 2


@patch(
    "backend.flow.plugins.components.collections.common.exec_host.apply_transfer.transfer_exec_hosts_to_platform_module"
)
def test_apply_transfer_component_ignores_ticket_biz(mock_transfer):
    mock_transfer.return_value = (int(env.DBA_APP_BK_BIZ_ID), 3101)
    service = ExecHostApplyTransferService()
    data = _transfer_data([{"ip": "127.0.0.23", "bk_host_id": 200125, "bk_cloud_id": 0}], ticket_biz=99)
    assert service._execute(data, None) is True
    mock_transfer.assert_called_once_with([200125])
    assert data.outputs.bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    assert ExecHostApplyTransferComponent.code == "exec_host_apply_transfer"


def test_apply_transfer_component_requires_bk_host_id():
    service = ExecHostApplyTransferService()
    data = _transfer_data([{"ip": "127.0.0.24", "bk_cloud_id": 0}])
    assert service._execute(data, None) is False


@pytest.mark.django_db
def test_recycle_old_host_from_platform_exec_host_stays_public_pool():
    ticket = Ticket.objects.create(
        bk_biz_id=int(env.DBA_APP_BK_BIZ_ID),
        ticket_type=TicketType.RECYCLE_OLD_HOST,
        creator="admin",
        updater="admin",
        remark="recycle exec host",
        group="common",
        details={
            "group": "common",
            "cluster_type": "common",
            "parent_ticket": 405,
            "parent_ticket_type": TicketType.EXEC_HOST_DESTROY,
            "recycle_hosts": [{"ip": "127.0.0.25", "bk_cloud_id": 0, "bk_host_id": 200126}],
            "immediate_recycle": True,
        },
    )
    builder = RecycleOldHostFlowBuilder(ticket)
    assert builder.check_independent_recycle() is False
    assert resolve_recycle_resource_type("common") == RESOURCE_POOL_PUBLIC_TYPE
    assert ticket.group == "common"
