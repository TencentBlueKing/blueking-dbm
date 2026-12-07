# -*- coding: utf-8 -*-
import json
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone as django_timezone

from backend.components.exception import DataAPIException
from backend.db_meta.enums import ClusterType
from backend.db_services.redis.rollback import download_window
from backend.db_services.redis.rollback.binlogs import binlog_fingerprint
from backend.db_services.redis.rollback.exceptions import RollbackPlanError
from backend.db_services.redis.rollback.models import TbTendisRollbackPlan
from backend.db_services.redis.rollback.shards import ShardRef
from backend.exceptions import ApiRequestError
from backend.flow.engine.bamboo.scene.redis.redis_rollback import flow as rollback_flow
from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import (
    ORPHAN_PLAN_TTL,
    BinlogRef,
    DestHost,
    FullBackupRef,
    RollbackItem,
    RollbackPlan,
)
from backend.flow.engine.bamboo.scene.redis.redis_rollback.planner import RollbackPlanner
from backend.flow.plugins.components.collections.redis import redis_rollback as rollback_components
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import RedisRollbackContext
from backend.ticket.builders.redis.redis_rollback import RedisRollbackFlowBuilder

FULL_NAME = "3-TENDISSSD-FULL-slave-1.1.1.1-30000-20260101-000000-9.tar"


def _item(binlog_count, first_index=1000, dest_ip="", dest_port=0):
    binlogs = [
        BinlogRef(
            task_id="binlog-{}".format(i),
            file_name="binlog-1.1.1.1-30000-{:07d}-20260101000000.log.zst".format(i),
            size=1,
            source_ip="1.1.1.1",
            source_port=30000,
            index=i,
        )
        for i in range(first_index, first_index + binlog_count)
    ]
    full = FullBackupRef(
        task_id="full-1",
        file_name=FULL_NAME,
        size=10,
        source_ip="1.1.1.1",
        source_port=30000,
        shard_value="0-419999",
        backup_identify="SCHEDULED-1",
        backup_begin_time="2026-01-01T00:00:00+00:00",
        backup_end_time="2026-01-01T00:10:00+00:00",
        round_key=FULL_NAME,
    )
    return RollbackItem(
        shard=ShardRef("0-419999", current_master="1.1.1.1:30000"),
        source_ip="1.1.1.1",
        source_port=30000,
        source_is_current=True,
        dest_ip=dest_ip,
        dest_port=dest_port,
        full_files=[full],
        binlog_files=binlogs,
    )


def _plan(binlog_count=2, packed=True):
    item = _item(binlog_count, dest_ip="2.2.2.2" if packed else "", dest_port=30000 if packed else 0)
    hosts = [DestHost(ip="2.2.2.2", ports=[30000], task_ids=item.task_ids, download_bytes=item.download_bytes)]
    return RollbackPlan(
        cluster_id=1,
        immute_domain="ssd.example.db",
        cluster_type=ClusterType.TwemproxyTendisSSDInstance.value,
        tendis_type=ClusterType.TendisSSDInstance.value,
        bk_cloud_id=0,
        bk_biz_id=3,
        db_version="TendisSSD-1.3",
        proxy_port=50000,
        recover_at=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc),
        backup_identify="SCHEDULED-1",
        bk_cloud_region="ap-guangzhou",
        items=[item],
        dest_hosts=hosts if packed else [],
    )


def test_plan_round_trips_through_dict():
    plan = _plan()
    restored = RollbackPlan.from_dict(json.loads(json.dumps(plan.to_dict())))
    assert restored == plan


def test_plan_from_dict_ignores_legacy_region_key():
    payload = _plan().to_dict()
    payload.pop("bk_cloud_region")
    payload["region"] = "深圳"

    restored = RollbackPlan.from_dict(payload)
    assert restored.bk_cloud_region == ""
    assert not hasattr(restored, "region")


@pytest.mark.django_db
def test_plan_is_saved_once_and_updated_in_place():
    plan = _plan(packed=False)
    plan_id = plan.save()
    assert RollbackPlan.load(plan_id) == plan

    RollbackPlanner.pack_dest_hosts(plan, ["2.2.2.2"], 1)
    assert plan.save(plan_id) == plan_id
    assert RollbackPlan.load(plan_id).dest_host("2.2.2.2").ports == [30000]


@pytest.mark.django_db
def test_plan_is_bound_to_its_ticket():
    plan = _plan(packed=False)
    bound_at_submit, bound_at_flow, unbound = plan.save(), plan.save(), plan.save()
    RollbackPlan.bind_ticket([bound_at_submit], 11)
    plan.save(bound_at_flow, ticket_id="12")
    plan.save(unbound)

    ticket_ids = dict(TbTendisRollbackPlan.objects.values_list("id", "ticket_id"))
    assert ticket_ids == {bound_at_submit: 11, bound_at_flow: 12, unbound: None}
    assert TbTendisRollbackPlan.objects.get(id=plan.save(ticket_id=13)).ticket_id == 13


@pytest.mark.django_db
def test_only_old_plans_without_a_ticket_are_cleaned():
    plan = _plan(packed=False)
    old_orphan, new_orphan, old_bound = plan.save(), plan.save(), plan.save(ticket_id=11)
    TbTendisRollbackPlan.objects.filter(id__in=[old_orphan, old_bound]).update(
        create_at=django_timezone.now() - ORPHAN_PLAN_TTL - timedelta(minutes=1)
    )

    assert RollbackPlan.delete_orphans() == 1
    assert set(TbTendisRollbackPlan.objects.values_list("id", flat=True)) == {new_orphan, old_bound}


def test_ticket_builder_binds_submitted_plans():
    builder = RedisRollbackFlowBuilder.__new__(RedisRollbackFlowBuilder)
    builder.ticket = MagicMock(id=21, details={"infos": [{"plan_id": 5}, {"plan_id": 6}, {}]})
    with patch.object(RollbackPlan, "bind_ticket") as bind:
        builder.patch_ticket_detail()
    bind.assert_called_once_with([5, 6], 21)


def test_flow_writes_its_ticket_onto_the_plan():
    with patch.object(RollbackPlan, "load", return_value=_plan(packed=False)), patch.object(
        RollbackPlan, "save", return_value=7
    ) as save, patch.object(rollback_flow, "confirm_backup_tasks", return_value={}):
        rollback_flow.RedisRollbackFlow._load_plan(MagicMock(), {"plan_id": 7}, ["2.2.2.2"], ticket_id=31)
    save.assert_called_once_with(7, ticket_id=31)


def test_actuator_instance_sends_a_digest_instead_of_file_names():
    instance = _plan(binlog_count=3).actuator_instances("2.2.2.2")[0]
    names = ["binlog-1.1.1.1-30000-{:07d}-20260101000000.log.zst".format(i) for i in (1000, 1001, 1002)]
    assert instance == {
        "shard_value": "0-419999",
        "source_ip": "1.1.1.1",
        "source_port": 30000,
        "dest_port": 30000,
        "full_files": [FULL_NAME],
        "binlog_range": {"first_index": 1000, "last_index": 1002},
        "binlog_count": 3,
        "binlog_fingerprint": binlog_fingerprint(names),
        "binlog_segments": "[1000-1002]",
    }


def _rollback_payload(plan):
    builder = RedisActPayload.__new__(RedisActPayload)
    builder.bk_biz_id = "3"
    builder._build_rollback_install_payload = MagicMock(
        return_value={"db_type": plan.cluster_type, "password": "src", "redis_conf_configs": {}}
    )
    with patch.object(RollbackPlan, "load", return_value=plan):
        return builder.redis_rollback_payload(
            ip="2.2.2.2",
            params={
                "plan_id": 7,
                "dest_ip": "2.2.2.2",
                "dest_dir": "",
                "immute_domain": plan.immute_domain,
                "cluster_type": plan.cluster_type,
                "db_version": plan.db_version,
            },
        )


# Counts of equal digit width, so any size difference comes from listing files.
SMALL, LARGE = 1000, 5000


def test_rollback_payload_does_not_grow_with_binlog_count():
    small, large = _rollback_payload(_plan(binlog_count=SMALL)), _rollback_payload(_plan(binlog_count=LARGE))
    assert len(json.dumps(small)) == len(json.dumps(large))
    assert "binlog-1.1.1.1" not in json.dumps(large)
    assert large["payload"]["recover_at"] == "2026-01-01T01:00:00+00:00"
    assert large["payload"]["instances"][0]["binlog_count"] == LARGE


def _built_kwargs(plan):
    """Every node kwargs of one cluster's pipeline, built from ``plan``."""
    recorded = []

    class Recorder(MagicMock):
        def add_act(self, act_name, act_component_code, kwargs, **_):
            recorded.append(kwargs)

        def add_parallel_acts(self, acts_list):
            recorded.extend(act["kwargs"] for act in acts_list)

    flow = rollback_flow.RedisRollbackFlow("root", {"bk_biz_id": 3, "is_rollback_drill": True, "uid": 1})
    info = {"cluster_id": 1, "redis": [{"ip": "2.2.2.2"}], "resource_spec": {"redis": {"id": 1}}}
    with patch.object(rollback_flow.Cluster, "objects"), patch.object(
        rollback_flow.RedisRollbackFlow, "_load_plan", return_value=(7, plan)
    ), patch.object(rollback_flow, "SubBuilder", Recorder), patch.object(rollback_flow, "GetFileList"), patch.object(
        rollback_flow.PayloadHandler, "redis_get_os_account", return_value={"os_user": "u", "os_password": "p"}
    ):
        flow.build_cluster_rollback(info)
    return recorded


def test_node_kwargs_reference_the_plan_and_do_not_grow_with_binlog_count():
    small, large = _built_kwargs(_plan(binlog_count=SMALL)), _built_kwargs(_plan(binlog_count=LARGE))
    assert len(json.dumps(small, default=str)) == len(json.dumps(large, default=str))
    # Only the rollback_detail digest names binlogs: the first and the last.
    assert json.dumps(large, default=str).count("binlog-1.1.1.1") == 2

    download = next(kwargs for kwargs in large if "login_passwd" in kwargs)
    assert download["plan_id"] == 7 and download["dest_ip"] == "2.2.2.2"
    assert "task_ids" not in download
    recover = next(k for k in large if k.get("get_redis_payload_func") == "redis_rollback_payload")
    assert recover["cluster"]["plan_id"] == 7 and "instances" not in recover["cluster"]


def test_flow_runs_the_submitted_plan_without_replanning():
    submitted = _plan(packed=False)
    with patch.object(RollbackPlan, "load", return_value=submitted), patch.object(
        RollbackPlan, "save", side_effect=lambda plan_id=None, ticket_id=None: plan_id
    ), patch.object(rollback_flow, "confirm_backup_tasks", return_value={}) as confirm, patch.object(
        rollback_flow, "RollbackPlanner", wraps=rollback_flow.RollbackPlanner
    ) as planner:
        plan_id, plan = rollback_flow.RedisRollbackFlow._load_plan(MagicMock(), {"plan_id": 7}, ["2.2.2.2"])

    planner.assert_not_called()
    assert plan_id == 7 and plan is submitted
    assert confirm.call_args.args[0] == {"0-419999": submitted.items[0].task_ids}
    assert [(item.dest_ip, item.dest_port) for item in plan.items] == [("2.2.2.2", 30000)]


def test_flow_keeps_an_allowed_binlog_gap_without_rechecking_the_chain():
    submitted = _plan(packed=False)
    submitted.allow_binlog_nonconsecutive = True
    submitted.items[0].binlog_gaps = {"missing_count": 1, "missing": [1001]}
    with patch.object(RollbackPlan, "load", return_value=submitted), patch.object(
        RollbackPlan, "save", side_effect=lambda plan_id=None, ticket_id=None: plan_id
    ), patch.object(rollback_flow, "confirm_backup_tasks", return_value={}), patch.object(
        rollback_flow, "select_binlog_chain", create=True
    ) as chain, patch.object(
        rollback_flow, "RollbackPlanner", wraps=rollback_flow.RollbackPlanner
    ) as planner:
        # Flow-time info no longer carries the flag; the plan decides.
        _, plan = rollback_flow.RedisRollbackFlow._load_plan(MagicMock(), {"plan_id": 7}, ["2.2.2.2"])

    planner.assert_not_called()
    chain.assert_not_called()
    assert plan.to_rollback_detail()["shards"][0]["binlog"]["gaps"] == {"missing_count": 1, "missing": [1001]}


def test_flow_refuses_a_plan_whose_files_are_gone():
    with patch.object(RollbackPlan, "load", return_value=_plan(packed=False)), patch.object(
        rollback_flow, "confirm_backup_tasks", return_value={"0-419999": ["full-1 已过期"]}
    ):
        with pytest.raises(RollbackPlanError) as exc:
            rollback_flow.RedisRollbackFlow._load_plan(MagicMock(), {"plan_id": 7}, ["2.2.2.2"])
    assert "已过期" in exc.value.message


@pytest.mark.django_db
def test_flow_rejects_a_repacked_plan_with_download_state():
    plan = _plan(packed=True)
    plan_id = plan.save()
    TbTendisRollbackPlan.objects.filter(id=plan_id).update(
        download_state={"inflight": 50, "batches": {"2.2.2.2": {"0": {"state": "closed"}}}}
    )

    with patch.object(rollback_flow, "confirm_backup_tasks", return_value={}):
        with pytest.raises(RollbackPlanError) as exc:
            rollback_flow.RedisRollbackFlow._load_plan(MagicMock(), {"plan_id": plan_id}, ["3.3.3.3"])

    assert "布局已变化" in exc.value.message


@pytest.mark.django_db
def test_flow_allows_the_same_layout_with_download_state():
    plan = _plan(packed=True)
    plan_id = plan.save()
    TbTendisRollbackPlan.objects.filter(id=plan_id).update(
        download_state={"inflight": 50, "batches": {"2.2.2.2": {"0": {"state": "closed"}}}}
    )

    with patch.object(rollback_flow, "confirm_backup_tasks", return_value={}):
        returned_id, packed = rollback_flow.RedisRollbackFlow._load_plan(
            MagicMock(), {"plan_id": plan_id}, ["2.2.2.2"]
        )

    assert returned_id == plan_id
    assert packed.layout_signature() == plan.layout_signature()


def _download_service():
    svc = rollback_components.RedisRollbackDownloadService.__new__(rollback_components.RedisRollbackDownloadService)
    svc.log_info = svc.log_error = svc.log_debug = lambda *a, **k: None
    svc.finish_schedule = MagicMock()
    return svc


class _Data:
    """Pipeline data double whose outputs stay readable through get_one_of_outputs."""

    def __init__(self, kwargs, trans_data):
        self.kwargs = kwargs
        self.trans_data = trans_data
        self.outputs = SimpleNamespace()

    def get_one_of_inputs(self, name):
        return {"kwargs": self.kwargs, "trans_data": self.trans_data}.get(name)

    def get_one_of_outputs(self, name):
        return getattr(self.outputs, name, None)


class _FakeWindow:
    """In-memory stand-in for download_window with the same reserve/open/release rules."""

    def __init__(self, limit=rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT):
        self.limit = limit
        self.inflight = 0
        self.entries = {}
        self.by_host = {"2.2.2.2": self.entries}
        self.failed_hosts = set()

    def _host(self, dest_ip):
        return self.by_host.setdefault(dest_ip, {})

    def reserve(self, plan_id, dest_ip, index, count, limit, host_totals=None, batch_size=None):
        host_entries = self._host(dest_ip)
        entry = host_entries.get(index)
        if entry and entry["state"] != download_window.DOWNLOAD_STATE_FAILED:
            return download_window.RESERVE_OCCUPIED
        self.failed_hosts.discard(dest_ip)
        reserved = download_window.peer_headroom(
            self.by_host, dest_ip, host_totals, batch_size, limit, self.failed_hosts
        )
        if self.inflight + count > limit or (self.inflight > 0 and self.inflight + count + reserved > limit):
            return download_window.RESERVE_NO_WINDOW
        history = {key: entry[key] for key in download_window.LOST_HISTORY_KEYS if entry and key in entry}
        host_entries[index] = {
            "bill_id": None,
            "task_count": count,
            "state": download_window.DOWNLOAD_STATE_SUBMITTING,
            **history,
        }
        self.inflight += count
        return self.inflight

    def mark_open(self, plan_id, dest_ip, index, bill_id):
        self._host(dest_ip)[index].update({"bill_id": bill_id, "state": download_window.DOWNLOAD_STATE_OPEN})
        return True

    def _release_entry(self, dest_ip, index, state, mark_failed=True):
        current = self._host(dest_ip).get(index)
        if not current or current["state"] not in (
            download_window.DOWNLOAD_STATE_OPEN,
            download_window.DOWNLOAD_STATE_SUBMITTING,
        ):
            return 0
        current["state"] = state
        if state == download_window.DOWNLOAD_STATE_FAILED and mark_failed:
            self.failed_hosts.add(dest_ip)
        self.inflight = max(self.inflight - current["task_count"], 0)
        return self.inflight

    def release(self, plan_id, dest_ip, index, state):
        return self._release_entry(dest_ip, index, state, mark_failed=True)

    def release_lost(self, plan_id, dest_ip, index):
        current = self._host(dest_ip).get(index)
        if not current or current["state"] != download_window.DOWNLOAD_STATE_OPEN:
            return self.inflight
        current["lost_bills"] = list(current.get("lost_bills") or []) + [current["bill_id"]]
        current["lost_resubmits"] = int(current.get("lost_resubmits") or 0) + 1
        return self._release_entry(dest_ip, index, download_window.DOWNLOAD_STATE_FAILED, mark_failed=False)

    def read_batches(self, plan_id, dest_ip):
        return {index: dict(entry) for index, entry in self._host(dest_ip).items()}

    def patches(self):
        return [
            patch.object(download_window, "reserve", side_effect=self.reserve),
            patch.object(download_window, "mark_open", side_effect=self.mark_open),
            patch.object(download_window, "release", side_effect=self.release),
            patch.object(download_window, "release_lost", side_effect=self.release_lost),
            patch.object(download_window, "read_batches", side_effect=self.read_batches),
        ]


def _window_kwargs(dest_ip="2.2.2.2"):
    return {
        "bk_cloud_id": 0,
        "plan_id": 7,
        "dest_ip": dest_ip,
        "login_user": "u",
        "login_passwd": "p",
        "set_trans_data_dataclass": RedisRollbackContext.__name__,
    }


def _window_data(kwargs):
    trans_data = RedisRollbackContext(disk_used={kwargs["dest_ip"]: {"backup_dir": "/data"}})
    return _Data(kwargs, trans_data)


def _window_outputs(data, plan, total):
    data.outputs.download_mode = "window"
    data.outputs.total = total
    data.outputs.download_bytes = plan.dest_hosts[0].download_bytes
    data.outputs.first_submit_at = 1000.0
    data.outputs.last_progress_ts = 0
    data.outputs.failed = False


WINDOW_BILLS = rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT // rollback_components.DOWNLOAD_BATCH_SIZE


def test_window_limit_is_one_hundred_task_ids():
    assert rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT == 100
    assert WINDOW_BILLS == 2


def test_window_submits_only_the_window_of_task_ids():
    plan = _plan(binlog_count=1999)  # 2000 task ids = 40 batches
    window = _FakeWindow()
    data = _window_data(_window_kwargs())
    bills = iter(range(100, 200))
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                side_effect=lambda params: {"bill_id": next(bills)},
            )
        )
        assert _download_service()._execute(data, None) is True

    batches = [call.kwargs["params"]["taskid_list"] for call in download.call_args_list]
    assert len(batches) == WINDOW_BILLS
    assert [len(batch) for batch in batches] == [rollback_components.DOWNLOAD_BATCH_SIZE] * WINDOW_BILLS
    assert sum(len(batch) for batch in batches) == rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT
    assert window.inflight == rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT


def test_window_releases_finished_batches_and_submits_more():
    plan = _plan(binlog_count=1999)
    window = _FakeWindow()
    data = _window_data(_window_kwargs())
    bills = iter(range(100, 300))
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                side_effect=lambda params: {"bill_id": next(bills)},
            )
        )
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                return_value={"total": {"todo": 0, "doing": 0, "fail": 0}},
            )
        )
        svc = _download_service()
        assert svc._execute(data, None) is True
        assert download.call_count == WINDOW_BILLS
        assert svc._schedule(data, None) is True

    assert download.call_count == 2 * WINDOW_BILLS
    assert window.inflight == rollback_components.DOWNLOAD_INFLIGHT_TASK_LIMIT


def _multi_host_plan(counts_by_ip):
    plan = _plan(binlog_count=0, packed=False)
    plan.dest_hosts = [
        DestHost(
            ip=ip,
            ports=[30000],
            task_ids=[f"{ip}-t{idx}" for idx in range(count)],
            download_bytes=count * 10,
        )
        for ip, count in counts_by_ip.items()
    ]
    return plan


def test_multi_host_window_interleaves_batches_and_scales_up_as_peers_finish():
    plan = _multi_host_plan({"2.2.2.1": 125, "2.2.2.2": 25, "2.2.2.3": 25, "2.2.2.4": 25})
    window = _FakeWindow()
    bills = iter(range(100, 300))
    datas = {ip: _window_data(_window_kwargs(ip)) for ip in ("2.2.2.1", "2.2.2.2", "2.2.2.3", "2.2.2.4")}

    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                side_effect=lambda params: {"bill_id": next(bills)},
            )
        )
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                return_value={"total": {"todo": 0, "doing": 0, "fail": 0}},
            )
        )

        # Host 1 starts first: batch_size=25, takes only 1 batch and leaves 75 for the 3 peers.
        assert _download_service()._execute(datas["2.2.2.1"], None) is True
        assert datas["2.2.2.1"].outputs.batch_sizes == [25, 25, 25, 25, 25]
        assert window.inflight == 25

        # Even if Host 1 polls before peers start, it advances to batch 1 (25) without hoarding 100.
        assert _download_service()._schedule(datas["2.2.2.1"], None) is True
        assert window.inflight == 25

        # Every peer gets its 25-task batch immediately on _execute, so none is starved at 0%.
        for ip in ("2.2.2.2", "2.2.2.3", "2.2.2.4"):
            assert _download_service()._execute(datas[ip], None) is True
            assert datas[ip].outputs.first_submit_at is not None
        assert window.inflight == 100

        # Peers finish their single batch; on the next poll a fresh worker for Host 1 expands to fill the window.
        for ip in ("2.2.2.2", "2.2.2.3", "2.2.2.4"):
            assert _download_service()._schedule(datas[ip], None) is True
        assert window.inflight == 25

        assert _download_service()._schedule(datas["2.2.2.1"], None) is True
        assert window.inflight == 75  # all 3 remaining 25-task batches submitted at once
        assert download.call_count == 5 + 3


def test_pre_upgrade_fifty_task_ledger_keeps_its_boundaries_on_retry():
    plan = _multi_host_plan({"2.2.2.2": 100, "2.2.2.3": 100, "2.2.2.4": 100, "3.3.3.3": 100})
    window = _FakeWindow()
    window.entries[0] = {"bill_id": 11, "task_count": 50, "state": download_window.DOWNLOAD_STATE_CLOSED}
    data = _window_data(_window_kwargs("2.2.2.2"))

    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(rollback_components.RedisBackupApi, "download", return_value={"bill_id": 12})
        )
        assert _download_service()._execute(data, None) is True

    assert data.outputs.batch_sizes == [50, 50]
    assert [call.kwargs["params"]["taskid_list"] for call in download.call_args_list] == [
        plan.dest_host("2.2.2.2").task_ids[50:]
    ]


def test_schedule_restores_window_without_reloading_the_plan():
    plan = _plan(binlog_count=99)  # 100 task ids, two batches
    window = _FakeWindow()
    data = _window_data(_window_kwargs())
    bills = iter(range(100, 200))
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                side_effect=lambda params: {"bill_id": next(bills)},
            )
        )
        assert _download_service()._execute(data, None) is True

    assert data.outputs.batch_sizes == [50, 50]
    # A new worker rebuilds the service instance; schedule restores the batch layout from
    # outputs and does not reload the plan while nothing needs to be submitted.
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        load = stack.enter_context(patch.object(RollbackPlan, "load"))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                return_value={"total": {"todo": 0, "doing": 0, "fail": 0}},
            )
        )
        assert _download_service()._schedule(data, None) is True

    load.assert_not_called()
    assert window.inflight == 0


def test_schedule_keeps_unknown_batches_across_service_instances():
    plan = _plan(binlog_count=99)
    window = _FakeWindow()
    window.entries[0] = {
        "bill_id": None,
        "task_count": 50,
        "state": download_window.DOWNLOAD_STATE_SUBMITTING,
    }
    window.entries[1] = {"bill_id": 12, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN}
    window.inflight = 100
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=100)
    data.outputs.batch_sizes = [50, 50]
    data.outputs.failed = True
    # The previous worker already flagged batch 0 as unknown; a new worker must not count it
    # as running, otherwise the node polls forever instead of failing.
    data.outputs.unknown_batches = [0]
    svc = _download_service()
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                return_value={"total": {"todo": 0, "doing": 0, "fail": 0}},
            )
        )
        with patch.object(rollback_components.time, "time", return_value=1000.0 + 20):
            assert svc._schedule(data, None) is False

    assert svc.finish_schedule.called


def test_retry_skips_closed_batches():
    plan = _plan(binlog_count=rollback_components.DOWNLOAD_BATCH_SIZE)  # 51 task ids, two batches
    window = _FakeWindow()
    window.entries[0] = {
        "bill_id": 11,
        "task_count": rollback_components.DOWNLOAD_BATCH_SIZE,
        "state": download_window.DOWNLOAD_STATE_CLOSED,
    }
    data = _window_data(_window_kwargs())
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(rollback_components.RedisBackupApi, "download", return_value={"bill_id": 12})
        )
        assert _download_service()._execute(data, None) is True

    assert [call.kwargs["params"]["taskid_list"] for call in download.call_args_list] == [
        plan.dest_hosts[0].task_ids[rollback_components.DOWNLOAD_BATCH_SIZE :]
    ]


def test_retry_resubmits_unknown_submitting_batch():
    plan = _plan(binlog_count=rollback_components.DOWNLOAD_BATCH_SIZE)
    window = _FakeWindow()
    window.entries[0] = {
        "bill_id": None,
        "task_count": rollback_components.DOWNLOAD_BATCH_SIZE,
        "state": download_window.DOWNLOAD_STATE_SUBMITTING,
    }
    window.inflight = rollback_components.DOWNLOAD_BATCH_SIZE
    data = _window_data(_window_kwargs())
    logs = []
    svc = _download_service()
    svc.log_info = logs.append
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(rollback_components.RedisBackupApi, "download", return_value={"bill_id": 12})
        )
        assert svc._execute(data, None) is True

    assert download.call_count == 2  # resubmit batch 0 without reserving, then submit batch 1
    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_OPEN
    assert window.entries[0]["bill_id"] == 12
    assert any("可能重复下载" in line for line in logs)


def test_database_failure_fails_the_node_without_downloading():
    plan = _plan(binlog_count=99)
    data = _window_data(_window_kwargs())
    with patch.object(RollbackPlan, "load", return_value=plan), patch.object(
        download_window, "read_batches", side_effect=RuntimeError("db down")
    ), patch.object(rollback_components.RedisBackupApi, "download") as download:
        with pytest.raises(RuntimeError):
            _download_service()._execute(data, None)

    download.assert_not_called()


def test_query_bill_returns_none_on_api_error():
    svc = _download_service()
    errors = []
    svc.log_error = errors.append
    with patch.object(rollback_components.RedisBackupApi, "download_result", side_effect=RuntimeError("timeout")):
        assert svc._query_bill(11) is None

    assert errors


def _backup_api_error(body, path="/backupapi/get_recover_result"):
    """What RedisBackupApi raises for a non-200 answer: the body only survives in the message."""
    return ApiRequestError(DataAPIException("[mysql_backup]API请求异常：([500]{}) path => {}".format(body, path)))


# Body of the lost bill 8700500.
LOST_BILL_BODY = '{"code": 13, "message": "fail,can not find this file"}'


@pytest.mark.parametrize(
    "outcome, expected",
    [
        (_backup_api_error(LOST_BILL_BODY), rollback_components.BILL_LOST),
        (ApiRequestError(DataAPIException("Read timed out. path => /backupapi/get_recover_result")), None),
        (_backup_api_error('{"code": 1, "message": "internal error"}'), None),
        ({"total": {"todo": 0, "doing": 0, "fail": 0}}, {"todo": 0, "doing": 0, "fail": 0}),
    ],
    ids=["lost", "timeout", "other-5xx", "ok"],
)
def test_query_bill_only_treats_the_lost_bill_answer_as_lost(outcome, expected):
    svc = _download_service()
    kwargs = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
    with patch.object(rollback_components.RedisBackupApi, "download_result", **kwargs):
        result = svc._query_bill(8700500)

    if expected is rollback_components.BILL_LOST:
        assert result is rollback_components.BILL_LOST
    else:
        assert result == expected


def _open_batch(window, bill_id, task_count=50):
    window.entries[0] = {"bill_id": bill_id, "task_count": task_count, "state": download_window.DOWNLOAD_STATE_OPEN}
    window.inflight = task_count


def test_retry_resubmits_a_lost_bill_with_a_new_one():
    plan = _plan(binlog_count=49)  # 50 task ids, one batch
    window = _FakeWindow()
    _open_batch(window, 8700500)
    data = _window_data(_window_kwargs())
    logs = []
    svc = _download_service()
    svc.log_info = svc.log_error = logs.append
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                side_effect=_backup_api_error(LOST_BILL_BODY),
            )
        )
        download = stack.enter_context(
            patch.object(rollback_components.RedisBackupApi, "download", return_value={"bill_id": 8700600})
        )
        assert svc._execute(data, None) is True

    assert download.call_count == 1
    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_OPEN
    assert window.entries[0]["bill_id"] == 8700600
    assert window.entries[0]["lost_bills"] == [8700500]
    assert window.inflight == 50
    assert data.outputs.failed is False
    assert any("2.2.2.2" in line and "1/1" in line and "8700500 -> 8700600" in line for line in logs)


def test_retry_fails_execute_when_a_bill_cannot_be_queried():
    plan = _plan(binlog_count=49)
    window = _FakeWindow()
    _open_batch(window, 11)
    data = _window_data(_window_kwargs())
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(rollback_components.RedisBackupApi, "download_result", side_effect=RuntimeError("timeout"))
        )
        download = stack.enter_context(patch.object(rollback_components.RedisBackupApi, "download"))
        # BaseService.execute only logs "运行成功" for a truthy result.
        assert _download_service()._execute(data, None) is False

    download.assert_not_called()
    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_OPEN
    assert window.entries[0]["bill_id"] == 11
    assert window.inflight == 50


def test_schedule_resubmits_a_lost_bill_twice_then_fails():
    plan = _plan(binlog_count=49)
    window = _FakeWindow()
    _open_batch(window, 11)
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=50)
    logs, errors = [], []
    svc = _download_service()
    svc.log_info = logs.append
    svc.log_error = errors.append
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download_result",
                side_effect=_backup_api_error(LOST_BILL_BODY),
            )
        )
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi, "download", side_effect=[{"bill_id": 12}, {"bill_id": 13}]
            )
        )
        stack.enter_context(patch.object(rollback_components.time, "time", return_value=1000.0 + 20))
        assert svc._schedule(data, None) is True
        assert window.entries[0]["bill_id"] == 12
        assert svc._schedule(data, None) is True
        assert window.entries[0]["bill_id"] == 13
        assert svc._schedule(data, None) is False

    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_FAILED
    assert window.entries[0]["lost_resubmits"] == 2
    assert window.inflight == 0
    assert svc.finish_schedule.called
    assert any("11 -> 12" in line for line in logs)
    assert any("12 -> 13" in line for line in logs)
    assert any("[11, 12, 13]" in line for line in errors)


def test_reconcile_stops_resubmitting_after_the_first_failure():
    plan = _plan(binlog_count=99)  # 100 task ids, two batches
    window = _FakeWindow()
    for index in range(2):
        window.entries[index] = {
            "bill_id": None,
            "task_count": 50,
            "state": download_window.DOWNLOAD_STATE_SUBMITTING,
        }
    window.inflight = 100
    data = _window_data(_window_kwargs())
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        download = stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                side_effect=[{"bill_id": -1}, {"bill_id": 12}],
            )
        )
        assert _download_service()._execute(data, None) is False

    assert download.call_count == 1
    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_FAILED
    assert window.entries[1]["state"] == download_window.DOWNLOAD_STATE_SUBMITTING


def test_format_download_fail_groups_hadoop_expired():
    reason = rollback_components.format_download_fail(
        {
            "total": {"todo": 0, "doing": 0, "success": 2, "fail": 48},
            "detail": [
                {
                    "task_id": "11111111111",
                    "filename": None,
                    "status": 41,
                    "status_en": "fail,hadoop file expired",
                },
                {
                    "task_id": "22222222222",
                    "filename": None,
                    "status": 41,
                    "status_en": "fail,hadoop file expired",
                },
                {"task_id": "ok1", "status_en": "success"},
            ],
        }
    )
    assert "success=2 fail=48" in reason
    assert "fail,hadoop file expired×2" in reason
    assert "样例 task_id=11111111111" in reason
    assert "ok1" not in reason


def test_format_download_fail_without_detail_keeps_counts():
    reason = rollback_components.format_download_fail({"total": {"todo": 0, "doing": 0, "fail": 1}})
    assert reason == "fail=1"


def test_format_download_fail_skips_inflight_rows_and_samples_top_reason():
    reason = rollback_components.format_download_fail(
        {
            "total": {"todo": 39, "doing": 10, "success": 0, "fail": 3},
            "detail": [
                {"task_id": "q1", "status": 0, "status_en": "todo, submitted"},
                {"task_id": "q2", "status": 1, "status_en": "todo, waiting"},
                {"task_id": "q3", "status": 2, "status_en": ""},
                {"task_id": "d1", "status": 3, "status_en": "doing"},
                {"task_id": "md5-1", "status": 6, "status_en": "Fail: bad md5"},
                {"task_id": "exp-1", "status": 41, "status_en": "fail,hadoop file expired"},
                {"task_id": "exp-2", "status": 41, "status_en": "fail,hadoop file expired"},
            ],
        }
    )
    assert "success=0 fail=3 doing=10 todo=39" in reason
    assert "todo" not in reason.split("；", 1)[1]
    assert "q1" not in reason and "q2" not in reason and "q3" not in reason and "d1" not in reason
    assert "fail,hadoop file expired×2, Fail: bad md5×1" in reason
    assert "样例 task_id=exp-1" in reason


def test_format_download_fail_caps_groups_and_uses_fallbacks():
    many = rollback_components.format_download_fail(
        {
            "total": {"fail": 7},
            "detail": [
                {"filename": "only-file.tar", "status": 50 + idx, "status_en": f"fail,err-{idx}"} for idx in range(7)
            ],
        }
    )
    assert "其余2种原因" in many
    assert "样例 file=only-file.tar" in many

    assert rollback_components.format_download_fail({"total": {"fail": 1}, "msg": "ok"}) == "fail=1"
    with_msg = rollback_components.format_download_fail({"total": {"fail": 1}, "msg": "ssh auth failed"})
    assert with_msg == "fail=1；ssh auth failed"
    expired_done = rollback_components.format_download_fail(
        {"total": {"fail": 1}, "detail": [{"task_id": "e1", "status": 44, "status_en": "done, expired"}]}
    )
    assert "done, expired×1" in expired_done


def test_window_submit_failure_logs_reason_and_releases_reservation():
    plan = _plan(binlog_count=49)
    window = _FakeWindow()
    data = _window_data(_window_kwargs())
    errors = []
    svc = _download_service()
    svc.log_error = errors.append
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(
            patch.object(
                rollback_components.RedisBackupApi,
                "download",
                return_value={"bill_id": None, "msg": "invalid login_passwd"},
            )
        )
        assert svc._execute(data, None) is True

    assert data.outputs.failed is True
    assert window.inflight == 0
    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_FAILED
    assert any("2.2.2.2" in line and "1/1" in line and "invalid login_passwd" in line for line in errors)


def test_query_bill_logs_malformed_response():
    svc = _download_service()
    errors = []
    svc.log_error = errors.append
    with patch.object(
        rollback_components.RedisBackupApi, "download_result", return_value={"code": 1, "msg": "bad payload"}
    ):
        assert svc._query_bill(11) is None

    assert any("11" in line and "bad payload" in line for line in errors)


def test_window_failure_logs_recover_reason():
    plan = _plan(binlog_count=49)
    window = _FakeWindow()
    _open_batch(window, 7780597)
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=50)
    errors = []
    svc = _download_service()
    svc.log_error = errors.append
    payload = {
        "total": {"todo": 0, "doing": 0, "success": 2, "fail": 48},
        "detail": [
            {
                "task_id": "11111111111",
                "filename": None,
                "status": 41,
                "status_en": "fail,hadoop file expired",
            }
        ],
    }
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(patch.object(rollback_components.RedisBackupApi, "download_result", return_value=payload))
        with patch.object(rollback_components.time, "time", return_value=1000.0 + 20):
            assert svc._schedule(data, None) is False

    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_FAILED
    assert any("hadoop file expired" in line and "7780597" in line for line in errors)
    assert any("success=2 fail=48" in line for line in errors)
    assert any("11111111111" in line for line in errors)


def test_query_bill_does_not_mutate_a_failed_total():
    svc = _download_service()
    payload = {
        "total": {"todo": 0, "doing": 0, "success": 2, "fail": 48},
        "detail": [{"task_id": "t1", "status": 41, "status_en": "fail,hadoop file expired"}],
    }
    with patch.object(rollback_components.RedisBackupApi, "download_result", return_value=payload):
        total = svc._query_bill(11)

    assert total["fail"] == 48
    assert "fail,hadoop file expired" in total["fail_reason"]
    assert "fail_reason" not in payload["total"]


def test_window_failure_drains_open_batches_then_fails():
    plan = _plan(binlog_count=99)  # 100 task ids, two batches
    window = _FakeWindow()
    window.entries[0] = {"bill_id": 11, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN}
    window.entries[1] = {"bill_id": 12, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN}
    window.inflight = 100
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=100)
    svc = _download_service()

    def result(params):
        if params["bill_id"] == 11:
            return {"total": {"todo": 0, "doing": 0, "fail": 1}}
        return {"total": {"todo": 0, "doing": 0, "fail": 0}}

    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        stack.enter_context(patch.object(rollback_components.RedisBackupApi, "download_result", side_effect=result))
        with patch.object(rollback_components.time, "time", return_value=1000.0 + 20):
            assert svc._schedule(data, None) is False

    assert window.entries[0]["state"] == download_window.DOWNLOAD_STATE_FAILED
    assert window.entries[1]["state"] == download_window.DOWNLOAD_STATE_CLOSED
    assert svc.finish_schedule.called


def test_window_success_when_every_batch_is_closed():
    plan = _plan(binlog_count=99)
    window = _FakeWindow()
    for index in range(2):
        window.entries[index] = {
            "bill_id": 10 + index,
            "task_count": 50,
            "state": download_window.DOWNLOAD_STATE_CLOSED,
        }
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=100)
    logs = []
    svc = _download_service()
    svc.log_info = logs.append
    with ExitStack() as stack:
        for patcher in window.patches():
            stack.enter_context(patcher)
        stack.enter_context(patch.object(RollbackPlan, "load", return_value=plan))
        with patch.object(rollback_components.time, "time", return_value=1000.0 + 17):
            assert svc._schedule(data, None) is True

    assert svc.finish_schedule.called
    assert "下载成功" in logs[-1]
    assert any("100%" in line for line in logs)


def test_progress_counts_partial_open_bills():
    plan = _plan(binlog_count=99)  # 100 task ids
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=100)
    entries = {
        0: {"bill_id": 11, "task_count": 50, "state": download_window.DOWNLOAD_STATE_CLOSED},
        1: {"bill_id": 12, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN},
    }
    logs = []
    svc = _download_service()
    svc.log_info = logs.append
    with patch.object(rollback_components.time, "time", return_value=1000.0 + 20):
        svc._log_progress(data, entries, totals={1: {"todo": 10, "doing": 5, "fail": 0}}, force=True)

    assert "done=85" in logs[-1]
    assert "waiting=15" in logs[-1]


def test_progress_counts_freshly_submitted_batches_as_waiting():
    plan = _plan(binlog_count=99)  # 100 task ids
    data = _window_data(_window_kwargs())
    _window_outputs(data, plan, total=100)
    entries = {
        0: {"bill_id": 11, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN},
        1: {"bill_id": 12, "task_count": 50, "state": download_window.DOWNLOAD_STATE_OPEN},
    }
    logs = []
    svc = _download_service()
    svc.log_info = logs.append
    with patch.object(rollback_components.time, "time", return_value=1000.0):
        svc._log_progress(data, entries, force=True)

    assert "done=0" in logs[-1]
    assert "waiting=100" in logs[-1]


def test_legacy_download_failure_logs_the_bills_already_submitted():
    kwargs = {
        "bk_cloud_id": 0,
        "task_ids": ["t{}".format(index) for index in range(51)],
        "dest_ip": "2.2.2.2",
        "login_user": "u",
        "login_passwd": "p",
        "set_trans_data_dataclass": RedisRollbackContext.__name__,
    }
    data = _window_data(kwargs)
    svc = _download_service()
    errors = []
    svc.log_error = errors.append
    bills = iter([{"bill_id": 11}, {"bill_id": -1}])
    with patch.object(rollback_components.RedisBackupApi, "download", side_effect=lambda params: next(bills)):
        assert svc._execute(data, None) is False
    assert "[11]" in errors[0]


def _schedule(outputs, totals):
    data = SimpleNamespace(get_one_of_outputs=outputs.get, outputs=SimpleNamespace())
    svc = _download_service()
    with patch.object(
        rollback_components.RedisBackupApi, "download_result", side_effect=lambda p: {"total": totals[p["bill_id"]]}
    ):
        return svc._schedule(data, None), svc.finish_schedule.called


def test_schedule_waits_for_every_bill_and_fails_on_any():
    done = {"todo": 0, "doing": 0, "fail": 0}
    busy = {"todo": 1, "doing": 1, "fail": 0}
    failed = {"todo": 0, "doing": 0, "fail": 1}
    assert _schedule({"backup_bill_ids": [11, 12]}, {11: done, 12: busy}) == (True, False)
    assert _schedule({"backup_bill_ids": [11, 12]}, {11: done, 12: done}) == (True, True)
    assert _schedule({"backup_bill_ids": [11, 12]}, {11: busy, 12: failed}) == (False, True)
    # Nodes started before batching recorded a single bill.
    assert _schedule({"backup_bill_id": 11}, {11: done}) == (True, True)


def test_legacy_schedule_logs_the_recover_fail_reason():
    data = SimpleNamespace(get_one_of_outputs={"backup_bill_id": 11}.get, outputs=SimpleNamespace())
    errors = []
    svc = _download_service()
    svc.log_error = errors.append
    with patch.object(
        rollback_components.RedisBackupApi,
        "download_result",
        return_value={
            "total": {"todo": 0, "doing": 0, "success": 0, "fail": 1},
            "detail": [{"task_id": "t1", "status": 41, "status_en": "fail,hadoop file expired"}],
        },
    ):
        assert svc._schedule(data, None) is False
    assert svc.finish_schedule.called
    assert "hadoop file expired" in errors[0]
    assert "11" in errors[0]


def test_schedule_logs_the_host_download_time_and_throughput():
    data = SimpleNamespace(
        get_one_of_outputs={"backup_bill_ids": [11], "download_started_at": 1000.0, "download_bytes": 1053 << 20}.get,
        outputs=SimpleNamespace(),
    )
    svc = _download_service()
    logs = []
    svc.log_info = logs.append
    with patch.object(
        rollback_components.RedisBackupApi,
        "download_result",
        return_value={"total": {"todo": 0, "doing": 0, "fail": 0}},
    ), patch.object(rollback_components.time, "time", return_value=1000.0 + 17 * 60 + 33):
        assert svc._schedule(data, None) is True
    assert "下载成功 耗时 17m33s" in logs[-1] and "/s" in logs[-1]


def _make_resource_param_builder(ticket_data, bk_biz_id=3):
    from backend.ticket.builders.redis.redis_rollback import RedisRollbackResourceParamBuilder

    ticket = SimpleNamespace(bk_biz_id=bk_biz_id, details=ticket_data)
    return RedisRollbackResourceParamBuilder(ticket)


def test_resource_param_builder_uses_plan_cloud_region_without_cluster_lookup():
    plan = _plan()
    plan.bk_cloud_region = "ap-guangzhou"
    plan.bk_cloud_id = 7
    ticket_data = {
        "infos": [{"cluster_id": 999, "plan_id": 10, "resource_spec": {"redis": {"spec_id": 1, "count": 1}}}]
    }

    with patch.object(RollbackPlan, "load", return_value=plan), patch(
        "backend.ticket.builders.redis.redis_rollback.Cluster.objects.filter"
    ) as mock_filter:
        builder = _make_resource_param_builder(ticket_data)
        builder.format()

    mock_filter.assert_not_called()
    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == 7
    assert info["bk_biz_id"] == 3
    assert info["resource_spec"]["redis"]["affinity"] == "NONE"
    assert info["resource_spec"]["redis"]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}


@pytest.mark.parametrize("cloud_region", ["", "default", "  default  "])
def test_resource_param_builder_omits_location_spec_for_empty_or_default_region(cloud_region):
    plan = _plan()
    plan.bk_cloud_region = cloud_region
    ticket_data = {
        "infos": [{"cluster_id": 999, "plan_id": 10, "resource_spec": {"redis": {"spec_id": 1, "count": 1}}}]
    }

    with patch.object(RollbackPlan, "load", return_value=plan), patch(
        "backend.ticket.builders.redis.redis_rollback.Cluster.objects.filter", return_value=[]
    ):
        builder = _make_resource_param_builder(ticket_data)
        builder.format()

    redis_spec = builder.ticket_data["infos"][0]["resource_spec"]["redis"]
    assert redis_spec["affinity"] == "NONE"
    assert redis_spec["location_spec"] is None


@pytest.mark.django_db
def test_resource_param_builder_legacy_plan_fallback_and_v2_protocol_acceptance():
    from backend.db_services.dbresource.apply_protocol import build_v2_apply_params

    legacy_payload = _plan().to_dict()
    legacy_payload.pop("bk_cloud_region")
    legacy_payload["region"] = "深圳"
    legacy_plan = RollbackPlan.from_dict(legacy_payload)

    # Live cluster still exists -> falls back to Cluster.bk_cloud_region.
    live_cluster = SimpleNamespace(id=1, bk_cloud_region="ap-shanghai", bk_cloud_id=0)
    ticket_data_live = {
        "infos": [{"cluster_id": 1, "plan_id": 10, "resource_spec": {"redis": {"spec_id": 1, "count": 1}}}]
    }
    with patch.object(RollbackPlan, "load", return_value=legacy_plan), patch(
        "backend.ticket.builders.redis.redis_rollback.Cluster.objects.filter", return_value=[live_cluster]
    ):
        live_builder = _make_resource_param_builder(ticket_data_live)
        live_builder.format()

    live_spec = live_builder.ticket_data["infos"][0]["resource_spec"]["redis"]
    assert live_spec["location_spec"] == {"bk_cloud_region": "ap-shanghai"}

    # Source cluster deleted -> falls back to unconstrained None.
    ticket_data_deleted = {
        "infos": [{"cluster_id": 1, "plan_id": 10, "resource_spec": {"redis": {"spec_id": 1, "count": 1}}}]
    }
    with patch.object(RollbackPlan, "load", return_value=legacy_plan), patch(
        "backend.ticket.builders.redis.redis_rollback.Cluster.objects.filter", return_value=[]
    ):
        deleted_builder = _make_resource_param_builder(ticket_data_deleted)
        deleted_builder.format()

    deleted_spec = deleted_builder.ticket_data["infos"][0]["resource_spec"]["redis"]
    assert deleted_spec["location_spec"] is None

    # Both formatted details are accepted by v2 apply_protocol without raising.
    v2_params = build_v2_apply_params(
        {
            "details": [
                {
                    "group_mark": "0_redis",
                    "count": 1,
                    "affinity": live_spec["affinity"],
                    "location_spec": live_spec["location_spec"],
                },
                {
                    "group_mark": "1_redis",
                    "count": 1,
                    "affinity": deleted_spec["affinity"],
                    "location_spec": deleted_spec["location_spec"],
                },
            ]
        }
    )
    assert v2_params["affinity_dimension"] == "bk_cloud_zone"
    assert v2_params["details"][0]["location_spec"] == {"bk_cloud_region": "ap-shanghai"}
    assert "location_spec" not in v2_params["details"][1]


def test_download_summary_without_a_start_or_size():
    summary = rollback_components.RedisRollbackDownloadService._download_summary
    assert summary(None, 100, 2000.0) == ""
    assert summary(1000.0, None, 1065.0) == "耗时 1m5s"
