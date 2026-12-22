# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.db_meta.enums import ClusterType
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus
from backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export import MongoDataExportFlow


@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.GetFileList")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoRepository.fetch_one_cluster")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.ExecHostAllocator.acquire_for_cluster")
def test_mongo_export_uses_exechost(mock_acquire, mock_fetch, mock_files, mock_check):
    cluster = MagicMock()
    cluster.cluster_id = "101"
    cluster.bk_cloud_id = 0
    cluster.major_version = "4.4"
    cluster.cluster_type = ClusterType.MongoReplicaSet
    cluster.immute_domain = "m1.test.db"
    cluster.get_shards.return_value = [SimpleNamespace(get_not_backup_nodes=lambda: [SimpleNamespace(ip="127.0.0.1")])]
    mock_fetch.return_value = cluster
    mock_files.return_value.mongodb_pkg.return_value = ["a", "mongo.tgz"]
    mock_acquire.return_value = SimpleNamespace(ip="127.0.0.8")

    flow = MongoDataExportFlow(
        "root-m",
        {
            "bk_biz_id": 3,
            "uid": 1,
            "infos": [{"cluster_id": 101, "ns_filter": {}, "filename": "f", "export_options": {}}],
        },
    )
    assert flow.cluster_tasks[cluster]["export_center_ip"] == "127.0.0.8"
    mock_acquire.assert_called()


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.GetFileList")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoRepository.fetch_one_cluster")
def test_mongo_export_releases_slots_when_build_fails_before_run_pipeline(mock_fetch, mock_files, mock_check):
    host = ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=33,
        ip="127.0.0.33",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = MagicMock()
    cluster.cluster_id = 101
    cluster.id = 101
    cluster.bk_cloud_id = 0
    cluster.major_version = "4.4"
    cluster.cluster_type = ClusterType.MongoReplicaSet
    cluster.immute_domain = "m1.test.db"
    cluster.region = "深圳"
    cluster.get_shards.return_value = [SimpleNamespace(get_not_backup_nodes=lambda: [SimpleNamespace(ip="127.0.0.1")])]
    mock_fetch.return_value = cluster
    mock_files.return_value.mongodb_pkg.return_value = ["a", "mongo.tgz"]

    flow = MongoDataExportFlow(
        "root-m-leak",
        {
            "bk_biz_id": 3,
            "uid": 1,
            "created_by": "admin",
            "infos": [{"cluster_id": 101, "ns_filter": {}, "filename": "f", "export_options": {}}],
        },
    )
    host.refresh_from_db()
    assert host.used_slots == 1
    with patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoUtil",
        side_effect=RuntimeError("编排失败"),
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.export_flow()
    host.refresh_from_db()
    assert host.used_slots == 0
    assert ExecHostLease.objects.get(root_id="root-m-leak").status == "released"


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoBaseFlow.check_cluster_valid")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.GetFileList")
@patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoRepository.fetch_one_cluster")
def test_mongo_export_release_failure_does_not_mask_original_error(mock_fetch, mock_files, mock_check):
    ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=37,
        ip="127.0.0.37",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = MagicMock()
    cluster.cluster_id = 101
    cluster.id = 101
    cluster.bk_cloud_id = 0
    cluster.major_version = "4.4"
    cluster.cluster_type = ClusterType.MongoReplicaSet
    cluster.immute_domain = "m1.test.db"
    cluster.region = "深圳"
    cluster.get_shards.return_value = [SimpleNamespace(get_not_backup_nodes=lambda: [SimpleNamespace(ip="127.0.0.1")])]
    mock_fetch.return_value = cluster
    mock_files.return_value.mongodb_pkg.return_value = ["a", "mongo.tgz"]

    flow = MongoDataExportFlow(
        "root-m-mask",
        {
            "bk_biz_id": 3,
            "uid": 1,
            "created_by": "admin",
            "infos": [{"cluster_id": 101, "ns_filter": {}, "filename": "f", "export_options": {}}],
        },
    )
    with patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.MongoUtil",
        side_effect=RuntimeError("编排失败"),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_data_export.ExecHostAllocator.release_by_root_id",
        side_effect=RuntimeError("释放失败"),
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.export_flow()
