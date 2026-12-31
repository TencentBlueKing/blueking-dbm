# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus
from backend.flow.engine.bamboo.scene.mongodb.mongodb_dts import MongoDBDtsFlow


def _cluster(cluster_id):
    cluster = MagicMock()
    cluster.cluster_id = cluster_id
    cluster.id = cluster_id
    cluster.bk_cloud_id = 0
    cluster.bk_biz_id = 3
    cluster.major_version = "4.4"
    cluster.region = "深圳"
    cluster.is_sharded_cluster.return_value = False
    return cluster


@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.ExecHostAllocator.release_by_root_id")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.assert_mongoshake_supported_version")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.compare_mongodb_versions", return_value=0)
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoRepository.fetch_one_cluster")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.ExecHostAllocator.acquire_for_cluster")
def test_dts_start_acquires_pool_host(mock_acquire, mock_fetch, mock_check, mock_compare, mock_shake, mock_release):
    src = _cluster(11)
    dst = _cluster(12)
    mock_fetch.side_effect = [src, dst]
    mock_acquire.return_value = SimpleNamespace(id=9, ip="127.0.0.9", bk_cloud_id=0)

    flow = MongoDBDtsFlow(
        "rootdts00000001",
        {
            "bk_biz_id": 3,
            "created_by": "tester",
            "infos": [{"source_cluster_id": 11, "target_cluster_id": 12}],
        },
    )
    with patch.object(flow, "_persist_exec_host") as persist, patch.object(
        MongoDBDtsFlow, "dts_task_identity", side_effect=RuntimeError("stop-after-acquire")
    ):
        with pytest.raises(RuntimeError, match="stop-after-acquire"):
            flow.start()

    mock_acquire.assert_called_once()
    assert mock_acquire.call_args.kwargs.get("exec_host_id") is None
    persist.assert_called_once()
    assert persist.call_args[0][1].ip == "127.0.0.9"
    mock_release.assert_called_with("rootdts00000001")


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.assert_mongoshake_supported_version")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.compare_mongodb_versions", return_value=0)
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoRepository.fetch_one_cluster")
def test_dts_releases_slots_when_build_fails_before_run_pipeline(mock_fetch, mock_check, mock_compare, mock_shake):
    host = ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=34,
        ip="127.0.0.34",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    src = _cluster(11)
    dst = _cluster(12)
    mock_fetch.side_effect = [src, dst]
    flow = MongoDBDtsFlow(
        "rootdtsleak0001",
        {
            "bk_biz_id": 3,
            "created_by": "tester",
            "infos": [{"source_cluster_id": 11, "target_cluster_id": 12}],
        },
    )
    with patch.object(flow, "_persist_exec_host"), patch.object(
        MongoDBDtsFlow, "dts_task_identity", side_effect=RuntimeError("编排失败")
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.start()
    host.refresh_from_db()
    assert host.used_slots == 0
    assert ExecHostLease.objects.get(root_id="rootdtsleak0001").status == "released"


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.assert_mongoshake_supported_version")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.compare_mongodb_versions", return_value=0)
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.MongoRepository.fetch_one_cluster")
def test_dts_release_failure_does_not_mask_original_error(mock_fetch, mock_check, mock_compare, mock_shake):
    ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=38,
        ip="127.0.0.38",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    src = _cluster(11)
    dst = _cluster(12)
    mock_fetch.side_effect = [src, dst]
    flow = MongoDBDtsFlow(
        "rootdtsmask0001",
        {
            "bk_biz_id": 3,
            "created_by": "tester",
            "infos": [{"source_cluster_id": 11, "target_cluster_id": 12}],
        },
    )
    with patch.object(flow, "_persist_exec_host"), patch.object(
        MongoDBDtsFlow, "dts_task_identity", side_effect=RuntimeError("编排失败")
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_dts.ExecHostAllocator.release_by_root_id",
        side_effect=RuntimeError("释放失败"),
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.start()
