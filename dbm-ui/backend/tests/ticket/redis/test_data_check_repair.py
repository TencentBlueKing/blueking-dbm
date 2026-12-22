from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from backend.ticket.builders.redis import redis_toolbox_data_check_repair as check
from backend.ticket.flow_manager import timer


@pytest.fixture
def records():
    with patch.object(check.TbTendisDTSJob.objects, "filter") as jobs, patch.object(
        check.TbTendisDtsTask.objects, "filter"
    ) as tasks:
        jobs.return_value.first.return_value.dts_copy_type = "one_app_diff_cluster"
        tasks.return_value.exists.return_value = True
        yield jobs.return_value, tasks.return_value


def submit(**kwargs):
    info = dict(bill_id=1, src_cluster="src", dst_cluster="dst", key_white_regex="^a$\n^b$")
    info.update(kwargs.pop("info", {}))
    serializer = check.RedisDataCheckRepairDetailSerializer(
        data=dict(infos=[info], **kwargs), context={"bk_biz_id": 2, "ticket_type": "REDIS_DATACOPY_CHECK_REPAIR"}
    )
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


@pytest.mark.parametrize("scheduled", [True, False])
def test_flow_params(records, scheduled):
    schedule = dict(execute_mode="scheduled_execution", specified_execution_time="2030-01-01T12:00:00+08:00")
    details = submit(
        **(schedule if scheduled else {}),
        info=dict(src_instances=["x:1"], key_black_regex="^a$", dts_copy_type="fake"),
        data_repair_enabled=True,
    )
    ticket = SimpleNamespace(details=details)
    flow = SimpleNamespace(ticket=ticket, ticket_configs=[SimpleNamespace(configs={"need_manual_confirm": True})])
    assert check.RedisDataCheckRepairFlowBuilder.need_timer.fget(flow) is scheduled
    assert check.RedisDataCheckRepairFlowBuilder.need_manual_confirm.fget(flow) is False
    if scheduled:
        assert details["trigger_time"] == schedule["specified_execution_time"]
    else:
        assert details["execute_mode"] == "auto_execution"
    builder = check.RedisDataCheckRepairParamBuilder(ticket)
    builder.format_ticket_data()
    assert builder.ticket_data["execute_mode"] == "auto_execution"
    assert builder.ticket_data["data_repair_enabled"] is False
    info = builder.ticket_data["infos"][0]
    assert info["src_instances"] == ["all"]
    assert info["dts_copy_type"] == "one_app_diff_cluster"
    assert info["key_white_regex"] == "^(a$)\n^(b$)"
    assert details["infos"][0]["key_white_regex"] == "^a$\n^b$"
    assert "src_instances" not in details["infos"][0]


def test_reject_invalid_inputs(records):
    jobs, tasks = records
    error = check.serializers.ValidationError
    with pytest.raises(error):
        submit(execute_mode="scheduled_execution")
    with pytest.raises(error):
        submit(info=dict(key_white_regex=" ", key_black_regex="a"))
    jobs.first.return_value.dts_copy_type = "user_built_to_dbm"
    assert submit()["infos"][0]["key_black_regex"] == ""
    with pytest.raises(error):
        submit(info=dict(key_black_regex="a"))
    tasks.exists.return_value = False
    with pytest.raises(error):
        submit()
    tasks.exists.return_value = True
    jobs.first.return_value = None
    with pytest.raises(error):
        submit()


def test_empty_exclusion_preserves_keys(records):
    builder = check.RedisDataCheckRepairParamBuilder(SimpleNamespace(details=submit()))
    builder.format_ticket_data()
    info = builder.ticket_data["infos"][0]
    assert info["key_white_regex"] == "^a$\n^b$"
    assert info["key_black_regex"] == ""


def test_legacy_flow_params():
    details = dict(data_repair_enabled=True, execute_mode="scheduled_execution", infos=[dict(src_instances=["x:1"])])
    builder = check.RedisDataCheckRepairParamBuilder(SimpleNamespace(details=details))
    builder.format_ticket_data()
    assert builder.ticket_data == details


@pytest.mark.parametrize("seconds", [59, 60, 61])
def test_schedule_boundary(records, seconds):
    now = datetime(2030, 1, 1, 4, 1, tzinfo=timezone.utc)
    value = f"2030-01-01T12:{seconds // 60:02}:{seconds % 60:02}+08:00"
    with patch.object(check.timezone, "now", return_value=now):
        if seconds < 60:
            with pytest.raises(check.serializers.ValidationError) as exc:
                submit(execute_mode="scheduled_execution", specified_execution_time=value)
            assert "specified_execution_time" in exc.value.detail
        else:
            assert submit(execute_mode="scheduled_execution", specified_execution_time=value)["trigger_time"] == value


@pytest.mark.parametrize("run_time, expired", [("11:59:00", False), ("12:00:00", True), ("12:01:00", True)])
def test_timer_after_approval(run_time, expired):
    flow = Mock()
    flow.ticket.ticket_type = check.TicketType.REDIS_DATACOPY_CHECK_REPAIR.value
    flow.run_time = f"2030-01-01T{run_time}+08:00"
    flow.trigger_time = "2030-01-01T12:00:00+08:00"
    with patch.object(timer.Todo.objects, "get") as get_todo, patch.object(timer, "apply_ticket_task") as enqueue:
        get_todo.return_value.type = timer.TodoType.TIMER
        timer.TimerFlow._run(flow)
        assert flow.expired_flag is expired
        if not expired:
            enqueue.assert_called_once()
            assert get_todo.return_value.type == timer.TodoType.TIMER
        else:
            enqueue.assert_not_called()
            assert get_todo.return_value.type == timer.TodoType.APPROVE
