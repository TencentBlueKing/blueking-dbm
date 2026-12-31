# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.db_meta.enums import ClusterType
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus
from backend.flow.engine.bamboo.scene.redis.redis_value_extract import RedisValueExtractFlow

pytestmark = pytest.mark.django_db


class _RecorderBuilder:
    def __init__(self, root_id=None, data=None):
        self.root_id = root_id
        self.data = data
        self.acts = []

    def add_act(self, **kwargs):
        self.acts.append(kwargs)

    def add_parallel_acts(self, acts_list=None):
        self.acts.extend(acts_list or [])

    def run_pipeline(self):
        return None


def test_value_extract_rejects_non_slave():
    cluster = MagicMock()
    cluster.immute_domain = "cache.test.db"
    slave = SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.1"), port=30000)
    cluster.storageinstance_set.filter.return_value.select_related.return_value = [slave]
    with pytest.raises(Exception):
        RedisValueExtractFlow._select_slaves(cluster, ["127.0.0.2:30000"])


@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_value_extract.snapshot_keystat_pkg",
    return_value={"pkg": "a", "pkg_md5": "b"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.ExecHostAllocator")
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Cluster")
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.PayloadHandler")
def test_value_extract_flow_payload(mock_pwd, mock_cluster_model, mock_alloc, mock_files, mock_pkg):
    mock_pwd.redis_get_password_by_domain.return_value = {"redis_password": "pwd"}
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["redis-keystat"]
    host = SimpleNamespace(ip="127.0.0.9", bk_cloud_id=0)
    mock_alloc.acquire_for_cluster.return_value = host

    cluster = MagicMock()
    cluster.id = 11
    cluster.immute_domain = "cache.test.db"
    cluster.bk_cloud_id = 0
    cluster.cluster_type = ClusterType.TendisRedisInstance.value
    slave = SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.1"), port=30000)
    cluster.storageinstance_set.filter.return_value.select_related.return_value = [slave]
    mock_cluster_model.objects.get.return_value = cluster

    flow = RedisValueExtractFlow(
        root_id="root-x",
        data={
            "bk_biz_id": 3,
            "uid": 1,
            "created_by": "admin",
            "rules": [{"cluster_id": 11, "domain": "cache.test.db", "white_regex": "a", "path": "/p"}],
        },
    )
    flow.run_flow()
    mock_alloc.acquire_for_cluster.assert_called()


@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_value_extract.snapshot_keystat_pkg",
    return_value={"pkg": "a", "pkg_md5": "b"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Cluster")
def test_value_extract_releases_slots_when_build_fails_before_run_pipeline(mock_cluster_model, mock_files, mock_pkg):
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["redis-keystat"]
    host = ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=32,
        ip="127.0.0.32",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = MagicMock()
    cluster.id = 11
    cluster.immute_domain = "cache.test.db"
    cluster.bk_cloud_id = 0
    cluster.cluster_type = ClusterType.TendisRedisInstance.value
    cluster.region = "深圳"
    slave = SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.1"), port=30000)
    cluster.storageinstance_set.filter.return_value.select_related.return_value = [slave]
    mock_cluster_model.objects.get.return_value = cluster

    flow = RedisValueExtractFlow(
        root_id="root-x-leak",
        data={
            "bk_biz_id": 3,
            "uid": 1,
            "created_by": "admin",
            "rules": [{"cluster_id": 11, "domain": "cache.test.db", "white_regex": "a", "path": "/p"}],
        },
    )
    with patch.object(RedisValueExtractFlow, "make_kwargs", side_effect=RuntimeError("编排失败")):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.run_flow()
    host.refresh_from_db()
    assert host.used_slots == 0
    assert ExecHostLease.objects.get(root_id="root-x-leak").status == "released"


@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_value_extract.snapshot_keystat_pkg",
    return_value={"pkg": "a", "pkg_md5": "b"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_value_extract.Cluster")
def test_value_extract_release_failure_does_not_mask_original_error(mock_cluster_model, mock_files, mock_pkg):
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["redis-keystat"]
    ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=36,
        ip="127.0.0.36",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = MagicMock()
    cluster.id = 11
    cluster.immute_domain = "cache.test.db"
    cluster.bk_cloud_id = 0
    cluster.cluster_type = ClusterType.TendisRedisInstance.value
    cluster.region = "深圳"
    slave = SimpleNamespace(machine=SimpleNamespace(ip="127.0.0.1"), port=30000)
    cluster.storageinstance_set.filter.return_value.select_related.return_value = [slave]
    mock_cluster_model.objects.get.return_value = cluster

    flow = RedisValueExtractFlow(
        root_id="root-x-mask",
        data={
            "bk_biz_id": 3,
            "uid": 1,
            "created_by": "admin",
            "rules": [{"cluster_id": 11, "domain": "cache.test.db", "white_regex": "a", "path": "/p"}],
        },
    )
    with patch.object(RedisValueExtractFlow, "make_kwargs", side_effect=RuntimeError("编排失败")), patch(
        "backend.flow.engine.bamboo.scene.redis.redis_value_extract.ExecHostAllocator.release_by_root_id",
        side_effect=RuntimeError("释放失败"),
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.run_flow()
