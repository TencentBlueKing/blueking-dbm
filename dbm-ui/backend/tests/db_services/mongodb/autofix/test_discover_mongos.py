# -*- coding: utf-8 -*-
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.db_meta.enums import ClusterType, MachineType
from backend.db_services.mongodb.autofix import ctl
from backend.db_services.mongodb.autofix.discover_mongos import (
    MONGOS_SWITCH_OPEN_WAIT_SECONDS,
    MONGOS_SWITCH_TERMINAL_WAIT_SECONDS,
    _acquire_discover_lock,
    _aggregate_switch_hosts,
    _cap_switch_waits,
    _clear_ip_waits,
    _load_switch_waits,
    _prune_switch_waits,
    _release_discover_lock,
    _save_switch_waits,
    _timeout_ignore_detail,
    _wait_entry_key,
    apply_mongos_mongo_ignore,
    discover_mongos_dbha_faults,
    host_switch_all_success,
    host_switch_timeout_eligible,
    is_mongos_switch_host,
    next_mongos_dbha_cursor,
    switch_wait_action,
)
from backend.db_services.mongodb.autofix.enums import MongoAutofixCtlItem, MongoAutofixStatus
from backend.db_services.mongodb.autofix.mongodb_autofix_ticket import is_mongos_core
from backend.db_services.mongodb.autofix.ticket_create import (
    _backfill_core_sw_max_id,
    _extract_core_sw_max_id,
    _switch_skip_reason,
    create_autofix_pre_ticket,
    create_one_mongos_autofix_pre,
    find_handled_mongos_core,
)
from backend.ticket.constants import TicketType


def _host(**kwargs):
    data = {
        "bk_biz_id": 3,
        "cluster_id": 1,
        "cluster_type": ClusterType.MongoShardedCluster.value,
        "immute_domain": "mongo.example.db",
        "instance_type": MachineType.MONGOS.value,
        "cluster_ports": [27017],
        "bk_host_id": 11,
        "ip": "127.0.0.1",
        "switch_ports": [27017],
        "sw_min_id": 10,
        "sw_max_id": 10,
        "sw_result": {"success": [27017]},
        "ignore_fix": False,
        "bk_cloud_id": 0,
        "sw_latest_time": None,
    }
    data.update(kwargs)
    return SimpleNamespace(**data)


def test_is_mongos_switch_host():
    assert is_mongos_switch_host(_host()) is True
    assert is_mongos_switch_host(_host(cluster_type="TwemproxyRedisInstance")) is False
    assert is_mongos_switch_host(_host(instance_type="mongodb")) is False


def test_host_switch_all_success():
    assert host_switch_all_success(_host()) is True
    assert host_switch_all_success(_host(switch_ports=[], sw_result={})) is False
    assert host_switch_all_success(_host(cluster_ports=[], switch_ports=[], sw_result={})) is False
    # 队列里出现元数据已不存在的历史端口时，只要当前 cluster_ports 全部 success 仍判整机成功
    assert (
        host_switch_all_success(
            _host(
                cluster_ports=[27017],
                switch_ports=[27017, 27099],
                sw_result={"success": [27017], "failed": [27099]},
            )
        )
        is True
    )


def test_next_cursor_skips_non_mongos_and_waits_incomplete_mongos():
    queues = [{"uid": 5}, {"uid": 8}]
    waiting = _host(sw_min_id=6, switch_ports=[], sw_result={})
    assert next_mongos_dbha_cursor(1, queues, [waiting]) == 6
    done = _host()
    assert next_mongos_dbha_cursor(1, queues, [done]) == 9
    assert next_mongos_dbha_cursor(3, [], []) == 3


def test_aggregate_keeps_direct_area_cloud_id_zero():
    queues = [
        {
            "ip": "127.0.0.1",
            "uid": 1,
            "app": "3",
            "cloud_id": 9,
            "port": 27021,
            "status": "success",
            "switch_start_time": "2026-12-12T01:31:23+08:00",
        }
    ]
    cluster = [
        {
            "bk_biz_id": 3,
            "cluster_id": 1,
            "cluster": "a.db",
            "cluster_type": ClusterType.MongoShardedCluster.value,
            "instance_role": MachineType.MONGOS.value,
            "bk_host_id": 11,
            "cs_ports": [27021],
            "bk_cloud_id": 0,
        },
        {
            "bk_biz_id": 3,
            "cluster_id": 2,
            "cluster": "b.db",
            "cluster_type": ClusterType.MongoShardedCluster.value,
            "instance_role": MachineType.MONGOS.value,
            "bk_host_id": 11,
            "cs_ports": [27021],
            "bk_cloud_id": 0,
        },
    ]
    with patch(
        "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
        return_value=cluster,
    ):
        hosts = _aggregate_switch_hosts(queues)
    assert hosts["127.0.0.1"].bk_cloud_id == 0
    assert hosts["127.0.0.1"].immute_domain == "a.db;b.db"
    assert hosts["127.0.0.1"].cluster_ports == [27021]
    assert hosts["127.0.0.1"].sw_latest_time is not None


def test_apply_mongos_mongo_ignore_whitelist():
    host = _host()
    with patch(
        "backend.db_services.mongodb.autofix.discover_mongos.ctl.is_whitelist_allowed",
        return_value=False,
    ), patch(
        "backend.db_services.mongodb.autofix.discover_mongos._record_ignore",
    ) as record:
        assert apply_mongos_mongo_ignore([host]) == []
    assert record.call_args.kwargs["ignore_msg"] == "not_in_whitelist"
    assert record.call_args.kwargs["dedupe_minutes"] == 10


def test_is_mongos_core():
    core = SimpleNamespace(fault_machines=[{"machine_type": "mongos"}], roles=["mongos"])
    assert is_mongos_core(core) is True
    mongod = SimpleNamespace(fault_machines=[{"machine_type": "mongodb"}], roles=["m1"])
    assert is_mongos_core(mongod) is False


def test_create_autofix_pre_ticket_marks_mongos_wait_forever():
    core = SimpleNamespace(
        id=9,
        ip="127.0.0.1",
        bk_host_id=11,
        bk_cloud_id=0,
        bk_biz_id=3,
        cluster_ids=[1],
        cluster_id=1,
        ports=[27017],
        cluster_type=ClusterType.MongoShardedCluster.value,
        immute_domain="mongo.example.db",
        fault_machines=[{"machine_type": "mongos"}],
        roles=["mongos"],
    )
    created = SimpleNamespace(id=88)
    with (
        patch("backend.db_services.mongodb.autofix.ticket_create._mongodb_dba", return_value="admin"),
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.Ticket.create_ticket",
            return_value=created,
        ) as create_ticket,
        patch("backend.db_services.mongodb.autofix.ticket_create.notify.send_msg.apply_async"),
        patch("backend.db_services.mongodb.autofix.ticket_create.write_autofix_log"),
    ):
        ticket = create_autofix_pre_ticket(core)

    assert ticket is created
    info = create_ticket.call_args.kwargs["details"]["infos"][0]
    assert create_ticket.call_args.kwargs["ticket_type"] == TicketType.MONGODB_AUTOFIX_PRE.value
    assert info["wait_gse_forever"] is True
    assert info["machine_type"] == MachineType.MONGOS.value


def test_aggregate_same_port_uses_latest_uid_status_both_orders():
    cluster = [
        {
            "bk_biz_id": 3,
            "cluster_id": 1,
            "cluster": "mongos.test8x.k8stest.db",
            "cluster_type": ClusterType.MongoShardedCluster.value,
            "instance_role": MachineType.MONGOS.value,
            "bk_host_id": 11,
            "cs_ports": [27021],
            "bk_cloud_id": 0,
        }
    ]
    asc_queues = [
        {"ip": "127.0.0.2", "uid": 37207, "app": "3", "cloud_id": 0, "port": 27021, "status": "failed"},
        {"ip": "127.0.0.2", "uid": 37208, "app": "3", "cloud_id": 0, "port": 27021, "status": "success"},
    ]
    desc_queues = list(reversed(asc_queues))

    for queues in (asc_queues, desc_queues):
        with patch(
            "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
            return_value=cluster,
        ):
            hosts = _aggregate_switch_hosts(queues)
        host = hosts["127.0.0.2"]
        assert host.switch_ports == [27021]
        assert host.sw_result == {"success": [27021]}
        assert host.sw_min_id == 37207
        assert host.sw_max_id == 37208
        assert host_switch_all_success(host) is True


def test_aggregate_same_port_latest_failed_and_unknown_cluster_skipped():
    queues = [
        {"ip": "127.0.0.2", "uid": 37208, "app": "3", "cloud_id": 0, "port": 27021, "status": "failed"},
        {"ip": "127.0.0.2", "uid": 37207, "app": "3", "cloud_id": 0, "port": 27021, "status": "success"},
        {"ip": "127.0.0.9", "uid": 37209, "app": "3", "cloud_id": 0, "port": 27021, "status": "success"},
    ]

    def _query(ips, _biz, _cloud):
        if ips == ["127.0.0.2"]:
            return [
                {
                    "bk_biz_id": 3,
                    "cluster_id": 1,
                    "cluster": "mongos.test8x.k8stest.db",
                    "cluster_type": ClusterType.MongoShardedCluster.value,
                    "instance_role": MachineType.MONGOS.value,
                    "bk_host_id": 11,
                    "cs_ports": [27021],
                    "bk_cloud_id": 0,
                }
            ]
        return []

    with patch("backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz", side_effect=_query):
        hosts = _aggregate_switch_hosts(queues)
    assert "127.0.0.9" not in hosts
    host = hosts["127.0.0.2"]
    assert host.switch_ports == [27021]
    assert host.sw_result == {"failed": [27021]}
    assert host_switch_all_success(host) is False


def test_multi_port_mixed_states_and_partial_switch():
    doing_mixed = _host(
        cluster_ports=[27021, 27022],
        switch_ports=[27021, 27022],
        sw_result={"success": [27021], "doing": [27022]},
    )
    failed_mixed = _host(
        cluster_ports=[27021, 27022],
        switch_ports=[27021, 27022],
        sw_result={"success": [27021], "failed": [27022]},
    )
    partial_succ = _host(
        cluster_ports=[27021, 27022],
        switch_ports=[27021],
        sw_result={"success": [27021]},
    )
    assert host_switch_timeout_eligible(doing_mixed) is False
    assert host_switch_timeout_eligible(failed_mixed) is True
    assert host_switch_timeout_eligible(partial_succ) is True
    assert _timeout_ignore_detail(partial_succ, "timeout_new") == ("wait_timeout", "partial_switch")
    assert _timeout_ignore_detail(failed_mixed, "timeout_new") == ("wait_timeout", "terminal_failed")
    assert _timeout_ignore_detail(doing_mixed, "timeout_open_new") == ("wait_timeout_open", "open_switch_timeout")


def test_next_cursor_advances_when_waiting_host_timed_out():
    queues = [{"uid": 37207}, {"uid": 37269}]
    timed_out = _host(sw_min_id=37207, sw_result={"failed": [27021]}, ignore_fix=True)
    done = _host(ip="127.0.0.3", sw_min_id=37269, sw_max_id=37269)
    assert next_mongos_dbha_cursor(37207, queues, [timed_out, done]) == 37270


def test_doing_waits_past_terminal_limit_then_hits_open_hard_cap():
    doing = _host(
        ip="127.0.0.2",
        cluster_ports=[27021],
        switch_ports=[27021],
        sw_result={"doing": [27021]},
        sw_min_id=37207,
        sw_max_id=37207,
    )
    start = 1000.0
    assert switch_wait_action(doing, None, False, start) == "start"
    assert switch_wait_action(doing, start, False, start + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 60) == "hold"
    assert switch_wait_action(doing, start, False, start + MONGOS_SWITCH_OPEN_WAIT_SECONDS + 1) == "timeout_open_new"
    assert switch_wait_action(doing, start, True, start + MONGOS_SWITCH_OPEN_WAIT_SECONDS + 10) == "timeout_logged"


def test_terminal_failed_times_out_once_and_min_id_key_does_not_reset_on_new_uid():
    first = _host(ip="127.0.0.2", sw_result={"failed": [27021]}, sw_min_id=37207, sw_max_id=37207)
    retried = _host(ip="127.0.0.2", sw_result={"failed": [27021]}, sw_min_id=37207, sw_max_id=37250)
    assert _wait_entry_key(first.ip, first.sw_min_id) == _wait_entry_key(retried.ip, retried.sw_min_id)

    start = 1000.0
    assert switch_wait_action(first, start, False, start + 10) == "hold"
    assert switch_wait_action(retried, start, False, start + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 1) == "timeout_new"
    assert (
        switch_wait_action(retried, start, True, start + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 10) == "timeout_logged"
    )


def test_wait_waits_gc_and_exact_ip_clear_for_ipv4_and_ipv6():
    waits = {
        _wait_entry_key("127.0.0.1", 100): {"start": 1.0, "logged": False},
        _wait_entry_key("127.0.0.10", 100): {"start": 1.0, "logged": False},
        _wait_entry_key("fe80::1", 200): {"start": 2.0, "logged": False},
        _wait_entry_key("fe80::1:5", 200): {"start": 2.0, "logged": False},
    }
    _clear_ip_waits(waits, "127.0.0.1")
    _clear_ip_waits(waits, "fe80::1")
    assert _wait_entry_key("127.0.0.1", 100) not in waits
    assert _wait_entry_key("127.0.0.10", 100) in waits
    assert _wait_entry_key("fe80::1", 200) not in waits
    assert _wait_entry_key("fe80::1:5", 200) in waits

    pruned = _prune_switch_waits(waits, next_id=150)
    assert _wait_entry_key("127.0.0.10", 100) not in pruned
    assert _wait_entry_key("fe80::1:5", 200) in pruned


def test_load_switch_waits_handles_corrupted_json():
    with patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.get_ctl_value", return_value="{bad"):
        assert _load_switch_waits() == {}


def test_extract_and_backfill_core_sw_max_id():
    assert _extract_core_sw_max_id([{"ip": "127.0.0.1", "sw_max_id": 37269}]) == 37269
    assert _extract_core_sw_max_id([{"ip": "127.0.0.1"}]) == 0
    assert _extract_core_sw_max_id(None) == 0

    with patch("backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.filter") as flt:
        _backfill_core_sw_max_id(10, [], 37269)
        flt.assert_not_called()

        _backfill_core_sw_max_id(10, [{"ip": "127.0.0.3", "machine_type": "mongos"}], 37269)
        flt.return_value.update.assert_called_once_with(
            fault_machines=[{"ip": "127.0.0.3", "machine_type": "mongos", "sw_max_id": 37269}]
        )


def test_switch_skip_reason_uses_switch_time_for_legacy_replay():
    sw_time = datetime(2026, 12, 12, 1, 31, 23, tzinfo=timezone.utc)
    # 已记录 sw_max_id：无论时间直接跳过
    assert _switch_skip_reason(37269, 37269, sw_time - timedelta(days=1), sw_latest_time=sw_time) == "handled"
    # 部署前旧 core（无 sw_max_id）在本次切换之后被发现，即使跑了 40 分钟也识别为同次重放
    assert _switch_skip_reason(0, 37269, sw_time + timedelta(minutes=1), sw_latest_time=sw_time) == "legacy_replay"
    # 更早的旧 core 面对一次全新切换，绝不误跳过
    assert _switch_skip_reason(0, 37269, sw_time - timedelta(minutes=10), sw_latest_time=sw_time) == ""
    # 无队列时间戳时不做盲目跳过
    assert _switch_skip_reason(0, 37269, sw_time, sw_latest_time=None) == ""
    # 非 mongos core 不命中 legacy_replay
    assert _switch_skip_reason(0, 37269, sw_time + timedelta(minutes=1), sw_latest_time=sw_time, is_mongos=False) == ""


def test_find_handled_mongos_core_includes_fail_and_backfills_legacy_active():
    sw_time = datetime(2026, 12, 12, 1, 31, 23, tzinfo=timezone.utc)

    # 1. 最近一条是 FAIL 但带有同 sw_max_id：必须跳过（H2）
    active_qs = MagicMock()
    active_qs.order_by.return_value.values.return_value.first.return_value = None
    recent_qs = MagicMock()
    recent_qs.order_by.return_value.values.return_value.__getitem__.return_value = [
        {
            "id": 301,
            "deal_status": MongoAutofixStatus.FAIL.value,
            "fault_machines": [{"ip": "127.0.0.3", "machine_type": "mongos", "sw_max_id": 37269}],
            "roles": ["mongos"],
            "detected_at": sw_time + timedelta(minutes=1),
        }
    ]
    with patch(
        "backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.filter",
        side_effect=[active_qs, recent_qs],
    ):
        res = find_handled_mongos_core("127.0.0.3", sw_max_id=37269, sw_latest_time=sw_time)
    assert res == {
        "reason": "handled",
        "core_id": 301,
        "deal_status": MongoAutofixStatus.FAIL.value,
        "recorded": 37269,
    }

    # 2. 活跃旧 core 没有 sw_max_id 且匹配本次切换时间：跳过并回填 sw_max_id（M2）
    active_legacy_qs = MagicMock()
    active_legacy_qs.order_by.return_value.values.return_value.first.return_value = {
        "id": 302,
        "deal_status": MongoAutofixStatus.RUNNING.value,
        "fault_machines": [{"ip": "127.0.0.3", "machine_type": "mongos"}],
        "roles": ["mongos"],
        "detected_at": sw_time + timedelta(minutes=1),
    }
    with (
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.filter",
            return_value=active_legacy_qs,
        ),
        patch("backend.db_services.mongodb.autofix.ticket_create._backfill_core_sw_max_id") as backfill,
    ):
        res = find_handled_mongos_core("127.0.0.3", sw_max_id=37269, sw_latest_time=sw_time)
    assert res["reason"] == "active_core"
    backfill.assert_called_once_with(302, [{"ip": "127.0.0.3", "machine_type": "mongos"}], 37269)


def test_create_one_mongos_autofix_pre_skips_handled_and_records_sw_max_id_on_create():
    cluster_obj = SimpleNamespace(id=1, immute_domain="mongos.prodnew.jdm.db")
    cluster_mgr = MagicMock()
    cluster_mgr.first.return_value = cluster_obj
    cluster_mgr.all.return_value = [cluster_obj]
    proxy = SimpleNamespace(
        port=27021,
        machine_type=MachineType.MONGOS.value,
        machine=SimpleNamespace(bk_host_id=11, bk_sub_zone_id=1, machine_type=MachineType.MONGOS.value),
        cluster=cluster_mgr,
    )
    qs_mock = MagicMock()
    qs_mock.filter.return_value = [proxy]

    # 跳过已处理
    with (
        patch("backend.db_services.mongodb.autofix.ticket_create.ProxyInstance.objects.select_related") as select_rel,
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.find_handled_mongos_core",
            return_value={"reason": "handled", "core_id": 296, "deal_status": "fail", "recorded": 37269},
        ),
        patch("backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.create") as create_core,
    ):
        select_rel.return_value.prefetch_related.return_value = qs_mock
        ticket = create_one_mongos_autofix_pre(
            ip="127.0.0.3",
            bk_host_id=11,
            bk_biz_id=3,
            bk_cloud_id=0,
            cluster_id=1,
            cluster_type=ClusterType.MongoShardedCluster.value,
            immute_domain="mongos.prodnew.jdm.db",
            sw_max_id=37269,
        )
    assert ticket is None
    create_core.assert_not_called()

    # 新切换放行并写入 sw_max_id
    created_core = SimpleNamespace(id=400, save=MagicMock())
    created_ticket = SimpleNamespace(id=999)
    with (
        patch("backend.db_services.mongodb.autofix.ticket_create.ProxyInstance.objects.select_related") as select_rel,
        patch("backend.db_services.mongodb.autofix.ticket_create.find_handled_mongos_core", return_value=None),
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.create",
            return_value=created_core,
        ) as create_core,
        patch("backend.db_services.mongodb.autofix.ticket_create.write_autofix_log"),
        patch("backend.db_services.mongodb.autofix.ticket_create.autofix_ctl.is_dry_run", return_value=False),
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.create_autofix_pre_ticket",
            return_value=created_ticket,
        ),
    ):
        select_rel.return_value.prefetch_related.return_value = qs_mock
        ticket = create_one_mongos_autofix_pre(
            ip="127.0.0.3",
            bk_host_id=11,
            bk_biz_id=3,
            bk_cloud_id=0,
            cluster_id=1,
            cluster_type=ClusterType.MongoShardedCluster.value,
            immute_domain="mongos.prodnew.jdm.db",
            sw_max_id=37270,
        )
    assert ticket is created_ticket
    assert create_core.call_args.kwargs["fault_machines"][0]["sw_max_id"] == 37270


def test_discover_mongos_dbha_faults_e2e_handled_before_gates_and_wait_timeout_gc():
    """端到端：已处理主机在闸门前被滤掉；failed 主机 start -> hold -> timeout_new 后推进游标并自动 GC waits。"""
    ctl_store = {
        MongoAutofixCtlItem.DBHA_ID.value: "37207",
        MongoAutofixCtlItem.DBHA_WAITS.value: "",
    }
    queues = [
        {"ip": "127.0.0.2", "uid": 37207, "app": "3", "cloud_id": 0, "port": 27021, "status": "failed"},
        {"ip": "127.0.0.3", "uid": 37269, "app": "3", "cloud_id": 0, "port": 27021, "status": "success"},
    ]

    def _get_ctl(name, default=None):
        return ctl_store.get(name, default or "")

    def _set_ctl(name, val, **_kw):
        ctl_store[name] = str(val)

    def _query_cluster(ips, _biz, _cloud):
        return [
            {
                "bk_biz_id": 3,
                "cluster_id": 1 if ips[0] == "127.0.0.2" else 2,
                "cluster": "a.db" if ips[0] == "127.0.0.2" else "b.db",
                "cluster_type": ClusterType.MongoShardedCluster.value,
                "instance_role": MachineType.MONGOS.value,
                "bk_host_id": 11 if ips[0] == "127.0.0.2" else 12,
                "cs_ports": [27021],
                "bk_cloud_id": 0,
            }
        ]

    with (
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.is_autofix_enabled", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos._acquire_discover_lock", return_value=(True, "tok")
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._release_discover_lock"),
        patch("backend.db_services.mongodb.autofix.discover_mongos._dbha_cursor_initialized", return_value=True),
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.get_ctl_value", side_effect=_get_ctl),
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.set_ctl_value", side_effect=_set_ctl),
        patch("backend.db_services.mongodb.autofix.discover_mongos._query_switch_queue", return_value=queues),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
            side_effect=_query_cluster,
        ),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.find_handled_mongos_core",
            return_value={"reason": "handled", "core_id": 296, "deal_status": "fail", "recorded": 37269},
        ),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.apply_mongos_mongo_ignore",
            side_effect=lambda hs: hs,
        ) as gates_mock,
        patch("backend.db_services.mongodb.autofix.discover_mongos._record_ignore") as record_ignore,
        patch("backend.db_services.mongodb.autofix.discover_mongos.create_one_mongos_autofix_pre") as create_pre,
        patch("backend.db_services.mongodb.autofix.discover_mongos.time.time") as now_mock,
    ):
        # Round 1: t=1000 -> start waiting on 127.0.0.2, 127.0.0.3 filtered before gates
        now_mock.return_value = 1000.0
        assert discover_mongos_dbha_faults() == []
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37207"
        assert gates_mock.call_args[0][0] == []
        assert record_ignore.call_count == 0
        assert json.loads(ctl_store[MongoAutofixCtlItem.DBHA_WAITS.value]) == {
            "127.0.0.2|37207": {"logged": False, "start": 1000.0}
        }

        # Round 2: t=1120 -> hold
        now_mock.return_value = 1120.0
        assert discover_mongos_dbha_faults() == []
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37207"
        assert record_ignore.call_count == 0

        # Round 3: t=1301 -> timeout_new, cursor advances to 37270, waits pruned to {}
        now_mock.return_value = 1000.0 + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 1
        assert discover_mongos_dbha_faults() == []
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37270"
        assert record_ignore.call_count == 1
        assert record_ignore.call_args.kwargs["ignore_msg"] == "wait_timeout"
        assert record_ignore.call_args.kwargs["dedupe_minutes"] == 10
        assert json.loads(ctl_store[MongoAutofixCtlItem.DBHA_WAITS.value]) == {}
        create_pre.assert_not_called()


def test_discover_mongos_dbha_faults_doing_recovers_in_place_and_skips_when_locked():
    """doing 超过 300s 留在游标内，之后原地变成 success 时正常出单；拿不到锁时直接跳过。"""
    with (
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.is_autofix_enabled", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos._acquire_discover_lock",
            return_value=(False, None),
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._query_switch_queue") as query_mock,
    ):
        assert discover_mongos_dbha_faults() == []
        query_mock.assert_not_called()

    ctl_store = {
        MongoAutofixCtlItem.DBHA_ID.value: "37207",
        MongoAutofixCtlItem.DBHA_WAITS.value: "",
    }
    state = {"status": "doing"}

    def _query_queue(_uid):
        return [{"ip": "127.0.0.2", "uid": 37207, "app": "3", "cloud_id": 0, "port": 27021, "status": state["status"]}]

    cluster = [
        {
            "bk_biz_id": 3,
            "cluster_id": 1,
            "cluster": "a.db",
            "cluster_type": ClusterType.MongoShardedCluster.value,
            "instance_role": MachineType.MONGOS.value,
            "bk_host_id": 11,
            "cs_ports": [27021],
            "bk_cloud_id": 0,
        }
    ]
    fake_ticket = SimpleNamespace(id=555)
    with (
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.is_autofix_enabled", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos._acquire_discover_lock", return_value=(True, "tok")
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._release_discover_lock"),
        patch("backend.db_services.mongodb.autofix.discover_mongos._dbha_cursor_initialized", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.ctl.get_ctl_value",
            side_effect=lambda name, default=None: ctl_store.get(name, default or ""),
        ),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.ctl.set_ctl_value",
            side_effect=lambda name, val, **_kw: ctl_store.__setitem__(name, str(val)),
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._query_switch_queue", side_effect=_query_queue),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
            return_value=cluster,
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos.find_handled_mongos_core", return_value=None),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.apply_mongos_mongo_ignore",
            side_effect=lambda hs: hs,
        ),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.create_one_mongos_autofix_pre",
            return_value=fake_ticket,
        ) as create_pre,
        patch("backend.db_services.mongodb.autofix.discover_mongos.time.time") as now_mock,
    ):
        now_mock.return_value = 1000.0
        assert discover_mongos_dbha_faults() == []
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37207"

        # 超过 300s 仍为 doing：不丢单，游标保持在 37207
        now_mock.return_value = 1000.0 + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 120
        assert discover_mongos_dbha_faults() == []
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37207"

        # 原地变为 success：清掉等待记录、出 PRE、游标推进到 37208
        state["status"] = "success"
        now_mock.return_value = 1000.0 + MONGOS_SWITCH_TERMINAL_WAIT_SECONDS + 240
        assert discover_mongos_dbha_faults() == [fake_ticket]
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37208"
        assert json.loads(ctl_store[MongoAutofixCtlItem.DBHA_WAITS.value]) == {}
        create_pre.assert_called_once()


def test_cap_and_save_switch_waits_keeps_oldest_min_uid_entries():
    """超长裁剪必须优先保留最小 sw_min_id / 最老的条目，避免钉住游标的主机反复丢失计时起点。"""
    waits = {
        _wait_entry_key("127.0.0.1", 100): {"start": 1000.0, "logged": False},
        _wait_entry_key("127.0.0.2", 101): {"start": 1010.0, "logged": False},
        _wait_entry_key("127.0.0.3", 102): {"start": 1020.0, "logged": False},
        _wait_entry_key("127.0.0.4", 103): {"start": 1030.0, "logged": False},
    }
    capped = _cap_switch_waits(waits, max_bytes=120)
    assert len(json.dumps(capped, separators=(",", ":"), sort_keys=True)) <= 120
    assert _wait_entry_key("127.0.0.1", 100) in capped
    assert _wait_entry_key("127.0.0.4", 103) not in capped

    pruned = _prune_switch_waits(waits, next_id=101, max_bytes=120)
    assert _wait_entry_key("127.0.0.1", 100) not in pruned
    assert _wait_entry_key("127.0.0.2", 101) in pruned
    assert _wait_entry_key("127.0.0.4", 103) not in pruned

    saved = {}
    with patch(
        "backend.db_services.mongodb.autofix.discover_mongos.ctl.set_ctl_value",
        side_effect=lambda name, val: saved.__setitem__(name, val),
    ):
        payload = _save_switch_waits(waits, max_bytes=120)
    assert len(payload) <= 120
    assert _wait_entry_key("127.0.0.1", 100) in json.loads(saved[MongoAutofixCtlItem.DBHA_WAITS.value])


def test_ctl_set_ctl_value_updates_primary_and_deletes_duplicates():
    row1 = SimpleNamespace(id=1, ctl_value="old", save=MagicMock())
    row2 = SimpleNamespace(id=2, ctl_value="dup1", save=MagicMock())
    row3 = SimpleNamespace(id=3, ctl_value="dup2", save=MagicMock())
    list_qs = MagicMock()
    list_qs.order_by.return_value = [row1, row2, row3]
    del_qs = MagicMock()

    with patch(
        "backend.db_services.mongodb.autofix.ctl.MongoAutofixCtl.objects.filter",
        side_effect=[list_qs, del_qs],
    ) as flt:
        ctl.set_ctl_value("last_id", "37270")

    assert row1.ctl_value == "37270"
    row1.save.assert_called_once_with(update_fields=["ctl_value", "update_at"])
    assert flt.call_args_list[1].kwargs == {"id__in": [2, 3]}
    del_qs.delete.assert_called_once()


def test_discover_lock_token_ownership_and_cache_error_fallback():
    with patch("backend.db_services.mongodb.autofix.discover_mongos.cache") as cache_mock:
        cache_mock.add.return_value = True
        can_run, token = _acquire_discover_lock()
        assert can_run is True
        assert token

        # 仍是自己持有的锁：正常释放
        cache_mock.get.return_value = token
        _release_discover_lock(token)
        cache_mock.delete.assert_called_once()

        # 已被新一轮抢占：绝不误删
        cache_mock.delete.reset_mock()
        cache_mock.get.return_value = "other-token"
        _release_discover_lock(token)
        cache_mock.delete.assert_not_called()

        # cache 异常时降级放行且不持有 token
        cache_mock.add.side_effect = RuntimeError("redis down")
        can_run, token = _acquire_discover_lock()
        assert (can_run, token) == (True, None)


def test_aggregate_sw_latest_time_takes_strict_max_regardless_of_order():
    cluster = [
        {
            "bk_biz_id": 3,
            "cluster_id": 1,
            "cluster": "a.db",
            "cluster_type": ClusterType.MongoShardedCluster.value,
            "instance_role": MachineType.MONGOS.value,
            "bk_host_id": 11,
            "cs_ports": [27021],
            "bk_cloud_id": 0,
        }
    ]
    queues = [
        {
            "ip": "127.0.0.2",
            "uid": 37207,
            "app": "3",
            "cloud_id": 0,
            "port": 27021,
            "status": "failed",
            "switch_start_time": "2026-12-12T02:00:00+08:00",
        },
        {
            "ip": "127.0.0.2",
            "uid": 37208,
            "app": "3",
            "cloud_id": 0,
            "port": 27021,
            "status": "success",
            "switch_start_time": "2026-12-12T01:30:00+08:00",
        },
    ]
    for sample in (queues, list(reversed(queues))):
        with patch(
            "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
            return_value=cluster,
        ):
            hosts = _aggregate_switch_hosts(sample)
        assert hosts["127.0.0.2"].sw_latest_time == datetime(
            2026, 12, 12, 2, 0, 0, tzinfo=timezone(timedelta(hours=8))
        )


def test_find_handled_mongos_core_legacy_replay_backfills_recent_inactive_core():
    sw_time = datetime(2026, 12, 12, 1, 31, 23, tzinfo=timezone.utc)
    active_qs = MagicMock()
    active_qs.order_by.return_value.values.return_value.first.return_value = None
    recent_qs = MagicMock()
    recent_qs.order_by.return_value.values.return_value.__getitem__.return_value = [
        {
            "id": 305,
            "deal_status": MongoAutofixStatus.SUCCESS.value,
            "fault_machines": [{"ip": "127.0.0.3", "machine_type": "mongos"}],
            "roles": ["mongos"],
            "detected_at": sw_time + timedelta(minutes=2),
        }
    ]
    with (
        patch(
            "backend.db_services.mongodb.autofix.ticket_create.MongoAutofixCore.objects.filter",
            side_effect=[active_qs, recent_qs],
        ),
        patch("backend.db_services.mongodb.autofix.ticket_create._backfill_core_sw_max_id") as backfill,
    ):
        res = find_handled_mongos_core("127.0.0.3", sw_max_id=37269, sw_latest_time=sw_time)
    assert res == {
        "reason": "legacy_replay",
        "core_id": 305,
        "deal_status": MongoAutofixStatus.SUCCESS.value,
        "recorded": 0,
    }
    backfill.assert_called_once_with(305, [{"ip": "127.0.0.3", "machine_type": "mongos"}], 37269)


def test_discover_e2e_open_switch_timeout_and_exception_preserves_waits_without_advancing_cursor():
    """doing 超过硬上限后记 wait_timeout_open 放行游标；出单异常时已保存 waits 但游标不推进。"""
    ctl_store = {
        MongoAutofixCtlItem.DBHA_ID.value: "37207",
        MongoAutofixCtlItem.DBHA_WAITS.value: "",
    }
    queues = [
        {"ip": "127.0.0.2", "uid": 37207, "app": "3", "cloud_id": 0, "port": 27021, "status": "doing"},
        {"ip": "127.0.0.3", "uid": 37269, "app": "3", "cloud_id": 0, "port": 27021, "status": "success"},
    ]

    def _query_cluster(ips, _biz, _cloud):
        return [
            {
                "bk_biz_id": 3,
                "cluster_id": 1 if ips[0] == "127.0.0.2" else 2,
                "cluster": "a.db" if ips[0] == "127.0.0.2" else "b.db",
                "cluster_type": ClusterType.MongoShardedCluster.value,
                "instance_role": MachineType.MONGOS.value,
                "bk_host_id": 11 if ips[0] == "127.0.0.2" else 12,
                "cs_ports": [27021],
                "bk_cloud_id": 0,
            }
        ]

    with (
        patch("backend.db_services.mongodb.autofix.discover_mongos.ctl.is_autofix_enabled", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos._acquire_discover_lock",
            return_value=(True, "tok"),
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._release_discover_lock"),
        patch("backend.db_services.mongodb.autofix.discover_mongos._dbha_cursor_initialized", return_value=True),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.ctl.get_ctl_value",
            side_effect=lambda name, default=None: ctl_store.get(name, default or ""),
        ),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.ctl.set_ctl_value",
            side_effect=lambda name, val, **_kw: ctl_store.__setitem__(name, str(val)),
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._query_switch_queue", return_value=queues),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.query_cluster_by_hosts_biz",
            side_effect=_query_cluster,
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos.find_handled_mongos_core", return_value=None),
        patch(
            "backend.db_services.mongodb.autofix.discover_mongos.apply_mongos_mongo_ignore",
            side_effect=lambda hs: hs,
        ),
        patch("backend.db_services.mongodb.autofix.discover_mongos._record_ignore") as record_ignore,
        patch("backend.db_services.mongodb.autofix.discover_mongos.create_one_mongos_autofix_pre") as create_pre,
        patch("backend.db_services.mongodb.autofix.discover_mongos.time.time") as now_mock,
    ):
        # Round 1: 出单抛异常 -> waits 已经提前落库，但游标停在 37207
        now_mock.return_value = 1000.0
        create_pre.side_effect = RuntimeError("ticket boom")
        with pytest.raises(RuntimeError, match="ticket boom"):
            discover_mongos_dbha_faults()
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37207"
        assert json.loads(ctl_store[MongoAutofixCtlItem.DBHA_WAITS.value]) == {
            "127.0.0.2|37207": {"logged": False, "start": 1000.0}
        }

        # Round 2: 超过 1800s 硬上限 -> 记 wait_timeout_open，正常出单，游标推进到 37270 且 waits 清空
        now_mock.return_value = 1000.0 + MONGOS_SWITCH_OPEN_WAIT_SECONDS + 1
        fake_ticket = SimpleNamespace(id=777)
        create_pre.side_effect = None
        create_pre.return_value = fake_ticket
        assert discover_mongos_dbha_faults() == [fake_ticket]
        assert record_ignore.call_count == 1
        assert record_ignore.call_args.kwargs["ignore_msg"] == "wait_timeout_open"
        assert ctl_store[MongoAutofixCtlItem.DBHA_ID.value] == "37270"
        assert json.loads(ctl_store[MongoAutofixCtlItem.DBHA_WAITS.value]) == {}
