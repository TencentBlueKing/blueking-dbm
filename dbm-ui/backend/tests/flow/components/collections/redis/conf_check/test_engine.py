# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Unit tests for the shared REDIS_CONF_CHECK batch engine, DRS chunking, password batching,
host log collection, report collapse, candidate selection, and per-checker config overrides.
"""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from backend.db_meta.enums import ClusterType
from backend.db_report.enums.redis_sub_type import RedisCheckSubType
from backend.flow.plugins.components.collections.redis.conf_check.candidate_selection import (
    checker_query_filters,
    get_candidate_cluster_tuples,
)
from backend.flow.plugins.components.collections.redis.conf_check.components import (
    PHASE_BATCH_DELAY,
    PHASE_EVALUATE,
    PHASE_POLL_JOBS,
    PHASE_RUN_DRS,
    RedisConfCheckBatchService,
    _collapse_conf_check_report_rows,
    _collect_host_conf_data,
    _evaluate_and_report,
    _run_drs_chunk_slice,
    _run_single_drs_chunk,
)
from backend.flow.plugins.components.collections.redis.conf_check.dbmon_conf_checker import DbmonConfChecker
from backend.flow.plugins.components.collections.redis.conf_check.predixy_servers_checker import PredixyServersChecker
from backend.flow.plugins.components.collections.redis.conf_check.storage_conf_checker import StorageConfChecker

from .helpers import ABNORMAL, COMPONENTS, NORMAL, WARNING


class TestConfCheckReportCollapse:
    @staticmethod
    def _row(cluster_id: int, instance: str, state: str = NORMAL) -> dict:
        return {
            "cluster_id": cluster_id,
            "subtype": RedisCheckSubType.ConfigInconsistent.value,
            "cluster": "cache{}.test.db".format(cluster_id),
            "cluster_type": "TendisPredixyRedisCluster",
            "bk_biz_id": 1001,
            "bk_cloud_id": 0,
            "report_day": 20260630,
            "creator": "pytest",
            "state": state,
            "msg": "detail",
            "instance": instance,
        }

    def test_clusters_collapsed_independently(self):
        rows = [
            self._row(1, "1.1.1.1:30000", NORMAL),
            self._row(1, "1.1.1.2:30000", NORMAL),
            self._row(2, "2.2.2.2:30000", NORMAL),
            self._row(2, "2.2.2.3:30000", ABNORMAL),
        ]
        collapsed = _collapse_conf_check_report_rows(rows)
        assert len(collapsed) == 2
        by_cluster = {row["cluster_id"]: row for row in collapsed}
        assert by_cluster[1]["instance"] == "all"
        assert by_cluster[1]["state"] == NORMAL
        assert "配置检查通过" in by_cluster[1]["msg"]
        assert by_cluster[2]["instance"] == "2.2.2.3:30000"
        assert by_cluster[2]["state"] == ABNORMAL

    def test_warning_rows_preserved_without_collapsing_to_normal(self):
        rows = [
            self._row(1, "1.1.1.1:30000", NORMAL),
            self._row(1, "1.1.1.2:30000", WARNING),
            self._row(2, "2.2.2.2:30000", WARNING),
            self._row(2, "2.2.2.3:30000", ABNORMAL),
            self._row(2, "2.2.2.4:30000", NORMAL),
        ]
        collapsed = _collapse_conf_check_report_rows(rows)
        assert [(r["cluster_id"], r["instance"], r["state"]) for r in collapsed] == [
            (1, "1.1.1.2:30000", WARNING),
            (2, "2.2.2.2:30000", WARNING),
            (2, "2.2.2.3:30000", ABNORMAL),
        ]


class TestConfCheckDrsChunking:
    def test_run_single_drs_chunk_empty_result_records_error(self):
        with patch(
            COMPONENTS + ".DRSApi.redis_rpc",
            return_value=[{"address": "1.1.1.1:30000", "result": "", "error_msg": "auth failed"}],
        ):
            result, errors = _run_single_drs_chunk(
                (0, 1, "redis_password", "INFO REPLICATION"),
                ["1.1.1.1:30000"],
                {1: {"redis_password": "pwd"}},
                {},
            )
        assert result == {}
        assert errors[(0, "INFO REPLICATION", "1.1.1.1:30000")] == "empty_result: auth failed"

    def test_run_drs_chunk_slice_parallel(self):
        chunk_slice = [
            ((0, 1, "redis_password", "INFO REPLICATION"), ["1.1.1.1:30000"]),
            ((0, 2, "redis_password", "INFO REPLICATION"), ["1.1.1.2:30000"]),
            ((0, 3, "redis_password", "INFO REPLICATION"), ["1.1.1.3:30000"]),
        ]

        def fake_redis_rpc(payload):
            addresses = payload["addresses"]
            if addresses == ["1.1.1.2:30000"]:
                raise Exception("boom")
            return [{"address": address, "result": "role:master"} for address in addresses]

        with patch(COMPONENTS + ".DRSApi.redis_rpc", side_effect=fake_redis_rpc) as redis_rpc:
            password_cache = {1: {"redis_password": "pwd"}, 2: {"redis_password": "pwd"}, 3: {"redis_password": "pwd"}}
            result_map, errors = _run_drs_chunk_slice(chunk_slice, password_cache, {})

        assert redis_rpc.call_count == 3
        assert result_map[(0, "INFO REPLICATION", "1.1.1.1:30000")] == "role:master"
        assert result_map[(0, "INFO REPLICATION", "1.1.1.3:30000")] == "role:master"
        assert (0, "INFO REPLICATION", "1.1.1.2:30000") not in result_map
        assert "drs_rpc_error: boom" in errors[(0, "INFO REPLICATION", "1.1.1.2:30000")]


class TestConfCheckHostCollectionErrors:
    @pytest.mark.parametrize(
        "log_return,conf_targets,expected",
        [
            (
                ("", "log_fetch_failed: permission denied"),
                [{"checker": "predixy_servers", "port": 50000, "cluster_id": 1}],
                {("predixy_servers", "1.1.1.1", 50000): {"error": "log_fetch_failed: permission denied"}},
            ),
            (
                ("noise without tags\n", None),
                [{"checker": "predixy_servers", "port": 50000, "cluster_id": 1}],
                {("predixy_servers", "1.1.1.1", 50000): {"error": "no_confchk_output"}},
            ),
            (
                (
                    '<CONFCHK checker="storage_conf" port="30000">{"disk":"ok"}</CONFCHK>\n'
                    '<CONFCHK checker="storage_conf" port="6677">{"disk":"same_port"}</CONFCHK>\n',
                    None,
                ),
                [
                    {"checker": "storage_conf", "port": 30000, "cluster_id": 1},
                    {"checker": "storage_conf", "port": 6677, "cluster_id": 1},
                    {"checker": "dbmon_conf", "port": 6677, "cluster_id": 1},
                ],
                {
                    ("storage_conf", "1.1.1.1", 30000): {"disk": "ok"},
                    ("storage_conf", "1.1.1.1", 6677): {"disk": "same_port"},
                    ("dbmon_conf", "1.1.1.1", 6677): {"error": "no_confchk_output"},
                },
            ),
        ],
    )
    def test_collect_host_conf_data(self, log_return, conf_targets, expected):
        jobs = [{"job_instance_id": 1, "exec_ip": "1.1.1.1", "conf_targets": conf_targets}]
        with patch(COMPONENTS + "._get_job_ip_log", return_value=log_return):
            assert _collect_host_conf_data(jobs) == expected


class TestConfCheckPasswordBatch:
    def test_batch_get_password_groups_items_by_cluster_id(self):
        from backend.flow.utils.base.payload_handler import PayloadHandler

        clusters = [
            SimpleNamespace(id=1, bk_cloud_id=0, bk_biz_id=1, immute_domain="c1", db_module_id=1, proxy_version=""),
            SimpleNamespace(id=2, bk_cloud_id=0, bk_biz_id=1, immute_domain="c2", db_module_id=1, proxy_version=""),
        ]

        def fake_get_password(query_params):
            assert len(query_params["instances"]) == 2
            return {
                "items": [
                    {"ip": "1", "username": "default", "component": "redis", "password": "cGFzcw=="},
                    {"ip": "2", "username": "default", "component": "redis_proxy", "password": "cGFzcw=="},
                ]
            }

        with patch(
            "backend.flow.utils.base.payload_handler.DBPrivManagerApi.get_password", side_effect=fake_get_password
        ):
            result = PayloadHandler.redis_batch_get_cluster_passwords(clusters, chunk_size=10)

        assert result[1]["redis_password"] == "pass"
        assert result[2]["redis_proxy_password"] == "pass"

    @patch(
        COMPONENTS + ".PayloadHandler.redis_batch_get_cluster_passwords", return_value={1: {"redis_password": "pwd"}}
    )
    @patch(COMPONENTS + ".Cluster.objects.filter")
    def test_build_password_cache_uses_batch_api(self, cluster_filter, _batch):
        from backend.flow.plugins.components.collections.redis.conf_check.components import _build_password_cache
        from backend.flow.plugins.components.collections.redis.conf_check.password_cache import (
            put_cached_cluster_passwords,
        )

        put_cached_cluster_passwords({99: {"redis_password": "cached"}})
        cluster_filter.return_value = [SimpleNamespace(id=1, bk_cloud_id=0)]
        cache, password_errors = _build_password_cache({1, 2, 99}, password_batch_size=50)
        assert cache[99]["redis_password"] == "cached"
        assert cache[1]["redis_password"] == "pwd"
        assert password_errors[2] == "cluster_not_in_meta"
        _batch.assert_called_once()
        assert _batch.call_args.kwargs["chunk_size"] == 50


class TestConfCheckBatchPhases:
    JOB = {"job_instance_id": 99, "bk_cloud_id": 0, "exec_ip": "1.1.1.1", "conf_targets": []}
    DRS_QUEUE = [((0, 1, "redis_proxy_password", "INFO SERVERS"), ["1.1.1.9:50000"])]
    ISSUE_MARKER = {("storage_conf", "2.2.2.2", 30000): {"error": "job_issue_failed: boom"}}
    LOG_BLOCK = {("storage_conf", "1.1.1.1", 30000): {"disk": "x"}}

    @staticmethod
    def _make_service():
        service = RedisConfCheckBatchService()
        service.log_info = MagicMock()
        service.log_warning = MagicMock()
        service.log_error = MagicMock()
        service.finish_schedule = MagicMock()
        return service

    @staticmethod
    def _make_data(kwargs_overrides=None, **output_kwargs):
        kwargs = {
            "node_name": "test_batch",
            "candidates_key": "dbm:redis_conf_check:candidates:test",
            "batch_num": 1,
            "batch_size": 10,
            "total_batches": 1,
            "interval": 1,
            "max_retries": 3,
            "drs_chunk_size": 1,
            "drs_chunks_per_tick": 1,
        }
        if kwargs_overrides:
            kwargs.update(kwargs_overrides)
        data = MagicMock()
        data.get_one_of_inputs.side_effect = lambda key: {
            "kwargs": kwargs,
            "global_data": {"created_by": "tester"},
        }.get(key)
        data.outputs = SimpleNamespace(**output_kwargs)
        return data

    def _scheduled_data(self, kwargs_overrides=None, **overrides):
        outputs = dict(
            phase=PHASE_RUN_DRS,
            target_infos=[{"checker": "storage_conf", "cluster_id": 1}],
            poll_count=0,
            pending_jobs={99: dict(self.JOB)},
            completed_jobs=[],
            failed_jobs=[],
            issue_failed_targets=dict(self.ISSUE_MARKER),
            drs_chunk_queue=list(self.DRS_QUEUE),
            drs_cursor=0,
            drs_result_map={},
            drs_error_map={},
        )
        outputs.update(overrides)
        return self._make_data(kwargs_overrides=kwargs_overrides, **outputs)

    @staticmethod
    def _poll_results(*statuses):
        remaining = list(statuses)

        def poll(pending, completed, failed):
            status = remaining.pop(0)
            if status != "running":
                job = pending.pop(99)
                (completed if status == "completed" else failed).append(job)
            return pending, completed, failed, 1

        return poll

    @pytest.mark.parametrize(
        "host_map,drs_queue,expected_phase,expect_pending",
        [
            ({}, DRS_QUEUE, PHASE_RUN_DRS, False),
            ({(0, "1.1.1.1"): {"snippets": ["echo"], "conf_targets": []}}, [], PHASE_POLL_JOBS, True),
            ({(0, "1.1.1.1"): {"snippets": ["echo"], "conf_targets": []}}, DRS_QUEUE, PHASE_RUN_DRS, True),
        ],
    )
    def test_execute_initial_phase_selection(self, host_map, drs_queue, expected_phase, expect_pending):
        with ExitStack() as stack:
            stack.enter_context(
                patch(COMPONENTS + "._resolve_batch_clusters", return_value=[{"cluster_id": 1, "bk_cloud_id": 0}])
            )
            stack.enter_context(
                patch.object(
                    RedisConfCheckBatchService,
                    "runtime_attrs",
                    new_callable=PropertyMock,
                    return_value={"root_pipeline_id": "testroot"},
                )
            )
            stack.enter_context(
                patch(
                    COMPONENTS + "._build_target_infos",
                    return_value=([{"checker": "storage_conf", "cluster_id": 1}], {"target_count": 1}),
                )
            )
            stack.enter_context(patch(COMPONENTS + "._build_host_map", return_value=host_map))
            stack.enter_context(patch(COMPONENTS + "._build_drs_chunk_queue", return_value=drs_queue))
            stack.enter_context(patch(COMPONENTS + "._issue_host_jobs", return_value=([self.JOB], 0)))

            data = self._make_data()
            self._make_service()._execute(data, {})

        assert data.outputs.phase == expected_phase
        assert (99 in data.outputs.pending_jobs) is expect_pending
        assert not hasattr(data.outputs, "host_conf_data")

    @pytest.mark.parametrize("chunks_per_tick,expected_ticks", [(1, 3), (3, 1)])
    def test_drs_chunks_pacing(self, chunks_per_tick, expected_ticks):
        queue = [((0, 1, "redis_password", "INFO REPLICATION"), ["1.1.1.1:30000"])] * 3
        with ExitStack() as stack:
            run_slice = stack.enter_context(
                patch(
                    COMPONENTS + "._run_drs_chunk_slice",
                    return_value=({(0, "INFO REPLICATION", "1.1.1.1:30000"): "role:master"}, {}),
                )
            )
            stack.enter_context(
                patch(COMPONENTS + "._get_password_cache_for_drs", return_value=({1: {"redis_password": "pwd"}}, {}))
            )
            stack.enter_context(patch(COMPONENTS + "._evaluate_and_report", return_value=(1, 0)))

            service = self._make_service()
            data = self._scheduled_data(
                kwargs_overrides={"drs_chunks_per_tick": chunks_per_tick},
                pending_jobs={},
                drs_chunk_queue=queue,
                issue_failed_targets={},
            )
            for tick in range(expected_ticks):
                assert service._schedule(data, {}) is True
                if tick < expected_ticks - 1:
                    service.finish_schedule.assert_not_called()

        assert data.outputs.drs_cursor == 3
        assert data.outputs.phase == PHASE_EVALUATE
        assert run_slice.call_count == expected_ticks
        assert len(run_slice.call_args[0][0]) == chunks_per_tick
        service.finish_schedule.assert_called_once()

    @patch(COMPONENTS + ".delete_candidates_key")
    @patch(COMPONENTS + "._evaluate_and_report", return_value=(1, 0))
    def test_evaluate_enters_batch_delay_before_finish(self, _evaluate, delete_key):
        from django.utils import timezone

        service = self._make_service()
        data = self._scheduled_data(
            kwargs_overrides={"total_batches": 2, "delay_after_seconds": 10},
            phase=PHASE_EVALUATE,
            pending_jobs={},
            drs_chunk_queue=[],
            issue_failed_targets={},
        )

        assert service._schedule(data, {}) is True
        assert data.outputs.phase == PHASE_BATCH_DELAY
        assert service.interval.interval == 10
        service.finish_schedule.assert_not_called()

        data.outputs.delay_target_time = timezone.now()
        assert service._schedule(data, {}) is True
        service.finish_schedule.assert_called_once()
        delete_key.assert_not_called()

    def test_drs_then_poll_then_inline_evaluate(self):
        with ExitStack() as stack:
            evaluate = stack.enter_context(patch(COMPONENTS + "._evaluate_and_report", return_value=(1, 0)))
            collect = stack.enter_context(patch(COMPONENTS + "._collect_host_conf_data", return_value=self.LOG_BLOCK))
            poll = stack.enter_context(
                patch(COMPONENTS + "._poll_jobs_once", side_effect=self._poll_results("running", "completed"))
            )
            stack.enter_context(patch(COMPONENTS + "._get_password_cache_for_drs", return_value=({}, {})))
            stack.enter_context(
                patch(
                    COMPONENTS + "._run_drs_chunk_slice",
                    return_value=({(0, "INFO SERVERS", "1.1.1.9:50000"): "ok"}, {}),
                )
            )

            service = self._make_service()
            data = self._scheduled_data()

            assert service._schedule(data, {}) is True
            assert data.outputs.phase == PHASE_POLL_JOBS
            assert poll.call_count == 1
            collect.assert_not_called()
            evaluate.assert_not_called()

            assert service._schedule(data, {}) is True
            collect.assert_called_once()
            assert evaluate.call_args.args[1] == {**self.ISSUE_MARKER, **self.LOG_BLOCK}
            assert evaluate.call_args.kwargs["drs_result_map"] == {(0, "INFO SERVERS", "1.1.1.9:50000"): "ok"}
            service.finish_schedule.assert_called_once()
            assert not hasattr(data.outputs, "host_conf_data")

    @pytest.mark.parametrize(
        "poll_count,poll_status,expected_reason",
        [
            (3, None, "job_timeout"),
            (0, "failed", "job_failed"),
        ],
    )
    def test_poll_timeout_and_failed_job_marked_in_evaluate(self, poll_count, poll_status, expected_reason):
        job = dict(self.JOB, conf_targets=[{"checker": "storage_conf", "port": 30000, "cluster_id": 1}])
        with ExitStack() as stack:
            evaluate = stack.enter_context(patch(COMPONENTS + "._evaluate_and_report", return_value=(0, 1)))
            stack.enter_context(patch(COMPONENTS + "._collect_host_conf_data", return_value={}))
            poll = stack.enter_context(
                patch(
                    COMPONENTS + "._poll_jobs_once",
                    side_effect=self._poll_results(poll_status) if poll_status else None,
                )
            )
            service = self._make_service()
            data = self._scheduled_data(
                phase=PHASE_POLL_JOBS,
                drs_chunk_queue=[],
                poll_count=poll_count,
                pending_jobs={99: job},
                issue_failed_targets={},
            )
            assert service._schedule(data, {}) is True

        if poll_status is None:
            poll.assert_not_called()
        assert evaluate.call_args.args[1][("storage_conf", "1.1.1.1", 30000)] == {"error": expected_reason}
        service.finish_schedule.assert_called_once()


class TestRedisConfCheckCandidates:
    @patch("backend.flow.plugins.components.collections.redis.conf_check.redis_candidates.RedisConn")
    def test_push_slice_and_count_candidates(self, redis_conn):
        from backend.flow.plugins.components.collections.redis.conf_check.redis_candidates import (
            count_candidate_cluster_ids,
            push_candidate_cluster_ids,
            slice_candidate_cluster_ids,
        )

        redis_conn.lrange.return_value = [b"3", b"4"]
        redis_conn.llen.return_value = 5

        push_candidate_cluster_ids("test:key", [2, 1, 2], ttl=3600)
        redis_conn.delete.assert_called_once_with("test:key")
        redis_conn.rpush.assert_called_once_with("test:key", 1, 2)
        redis_conn.expire.assert_called_with("test:key", 3600)

        assert slice_candidate_cluster_ids("test:key", batch_num=2, batch_size=2) == [3, 4]
        redis_conn.lrange.assert_called_with("test:key", 2, 3)
        assert count_candidate_cluster_ids("test:key") == 5

    @patch("backend.flow.engine.bamboo.scene.redis.redis_conf_check.Builder")
    @patch("backend.flow.engine.bamboo.scene.redis.redis_conf_check.count_candidate_cluster_ids", return_value=3)
    def test_flow_act_kwargs_omit_clusters(self, _count, builder_cls):
        from backend.flow.engine.bamboo.scene.redis.redis_conf_check import RedisConfCheckFlow

        builder = MagicMock()
        builder_cls.return_value = builder
        RedisConfCheckFlow(
            "root",
            {"candidates_key": "dbm:redis_conf_check:candidates:root", "batch_size": 2},
        ).run_flow()

        assert builder.add_act.call_count == 2
        for call in builder.add_act.call_args_list:
            kwargs = call.kwargs["kwargs"]
            assert "clusters" not in kwargs
            assert kwargs["candidates_key"] == "dbm:redis_conf_check:candidates:root"
            assert "batch_num" in kwargs


class _FakeClusterQuery:
    """Minimal Cluster queryset over dict rows supporting the ``<field>__in`` / ``<field>`` lookups used."""

    def __init__(self, rows):
        self.rows = rows

    @staticmethod
    def _match(row, lookup, value):
        field_name, _sep, op = lookup.partition("__")
        return row[field_name] in value if op == "in" else row[field_name] == value

    def filter(self, **kwargs):
        return _FakeClusterQuery([r for r in self.rows if all(self._match(r, k, v) for k, v in kwargs.items())])

    def exclude(self, **kwargs):
        return _FakeClusterQuery([r for r in self.rows if not all(self._match(r, k, v) for k, v in kwargs.items())])

    def values_list(self, *names):
        return [tuple(r[n] for n in names) for r in self.rows]


_STORAGE_TYPE = ClusterType.TendisTwemproxyRedisInstance.value
_PROXY_TYPE = ClusterType.TendisPredixyRedisCluster.value
_CANDIDATE_ROWS = [
    {"id": cid, "bk_biz_id": biz, "bk_cloud_id": cloud, "cluster_type": ctype, "phase": "online"}
    for cid, biz, cloud, ctype in (
        (10, 100, 0, _STORAGE_TYPE),
        (20, 100, 0, _STORAGE_TYPE),
        (30, 200, 0, _STORAGE_TYPE),
        (40, 300, 1, _STORAGE_TYPE),
        (50, 100, 0, _PROXY_TYPE),
        (60, 200, 1, _PROXY_TYPE),
    )
] + [{"id": 70, "bk_biz_id": 100, "bk_cloud_id": 0, "cluster_type": _STORAGE_TYPE, "phase": "offline"}]


def _candidate_config(**kwargs):
    base = dict(cluster_types=None, bizs=[], clusters=[], bizs_ignored=[], clusters_ignored=[], bk_cloud_ids=[])
    base["customized"] = kwargs.pop("customized", {})
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestConfCheckCandidateSelection:
    @staticmethod
    def _candidate_ids(config):
        with patch(
            "backend.flow.plugins.components.collections.redis.conf_check.candidate_selection.Cluster"
        ) as model:
            model.objects.filter.side_effect = lambda **kw: _FakeClusterQuery(_CANDIDATE_ROWS).filter(**kw)
            return sorted(cluster_id for _cloud, cluster_id in get_candidate_cluster_tuples(config))

    @pytest.mark.parametrize(
        "checker_cls,customized,expected_cloud,expected_ignored",
        [
            (StorageConfChecker, {"storage_conf": {"bk_cloud_ids": [0]}}, [0], []),
            (StorageConfChecker, {"role": {"bk_cloud_ids": [0], "bizs_ignored": [5]}}, [0], [5]),
            (StorageConfChecker, {"role": {"bk_cloud_ids": [0]}, "storage_conf": {"bk_cloud_ids": [1]}}, [1], [3]),
            (PredixyServersChecker, {"role": {"bk_cloud_ids": [0]}}, [], [3]),
        ],
    )
    def test_checker_query_filters_and_retired_role_alias(
        self, checker_cls, customized, expected_cloud, expected_ignored
    ):
        config = SimpleNamespace(bk_cloud_ids=[], bizs_ignored=[3], customized=customized, cluster_types=None)
        filters = checker_query_filters(config, checker_cls())
        assert filters["bk_cloud_ids"] == expected_cloud
        assert filters["bizs_ignored"] == (expected_ignored or [3])

    @patch(COMPONENTS + "._collapse_conf_check_report_rows", side_effect=lambda rows: rows)
    @patch(COMPONENTS + ".ingest_daily_cluster_rows")
    @patch(COMPONENTS + ".RedisReportWriter")
    def test_evaluate_passes_retired_role_override_as_checker_config(self, _writer, _ingest, _collapse):
        checker = MagicMock()
        checker.name = "storage_conf"
        checker.drs_request.return_value = None
        checker.evaluate.return_value = []
        target_info = {
            "cluster_id": 1,
            "cluster": "cache.test.db",
            "cluster_type": _PROXY_TYPE,
            "bk_biz_id": 1,
            "bk_cloud_id": 0,
            "checker": "storage_conf",
            "ip": "1.1.1.1",
            "port": 30000,
            "extra": {},
        }
        with patch(COMPONENTS + "._checker_by_name", return_value=checker):
            _evaluate_and_report(
                [], {}, "system", target_infos=[target_info], checker_customized={"role": {"foo": "bar"}}
            )
        assert checker.prepare_evaluation.call_args.kwargs["checker_config"] == {"foo": "bar"}
        assert checker.evaluate.call_args.kwargs["checker_config"] == {"foo": "bar"}

    @pytest.mark.parametrize(
        "cfg_kwargs,expected_ids",
        [
            ({}, [10, 20, 30, 40, 50, 60]),
            ({"bizs": [100, 200], "clusters": [10, 20, 30, 40, 60]}, [10, 20, 30, 60]),
            ({"bizs": [100, 200], "clusters": [10, 20, 30], "clusters_ignored": [20], "bizs_ignored": [200]}, [10]),
            ({"clusters": [10], "customized": {"predixy_servers": {"clusters": [60]}}}, [10, 60]),
            (
                {
                    "bizs": [100],
                    "customized": {"storage_conf": {"bizs": [200]}, "dbmon_conf": {"bizs": [200]}},
                },
                [30, 50, 60],
            ),
            (
                {
                    "customized": {
                        "storage_conf": {"bk_cloud_ids": [0]},
                        "dbmon_conf": {"bk_cloud_ids": [0]},
                        "predixy_servers": {"bk_cloud_ids": [1]},
                    }
                },
                [10, 20, 30, 50, 60],
            ),
        ],
    )
    def test_candidate_selection_filters(self, cfg_kwargs, expected_ids):
        assert self._candidate_ids(_candidate_config(**cfg_kwargs)) == expected_ids

    def test_candidate_config_from_settings_defaults_whitelists(self):
        from backend.db_periodic_task.local_tasks.redis_tasks.check_conf import RedisConfCheckConfig

        target = "backend.db_periodic_task.local_tasks.redis_tasks.check_conf.SystemSettings.get_setting_value"
        with patch(target, return_value={"enabled": True, "bizs_ignored": [3], "unknown_key": 1}):
            config = RedisConfCheckConfig.from_settings()
        assert (config.bizs, config.clusters, config.bizs_ignored) == ([], [], [3])
        with patch(target, return_value={"bizs": [100], "clusters": [10, 20]}):
            config = RedisConfCheckConfig.from_settings()
        assert (config.bizs, config.clusters) == ([100], [10, 20])
        assert checker_query_filters(config, DbmonConfChecker())["bizs"] == [100]
