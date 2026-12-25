# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.db_meta.enums.cluster_type import ClusterType
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus
from backend.flow.engine.bamboo.scene.redis.redis_keystat import RedisKeystatFlow


class _RecorderBuilder:
    created = []

    def __init__(self, root_id=None, data=None):
        self.acts = []
        _RecorderBuilder.created.append(self)

    def add_act(self, **kwargs):
        self.acts.append(kwargs)

    def add_parallel_acts(self, acts_list=None):
        self.acts.extend(acts_list or [])

    def run_pipeline(self):
        return None


@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_keystat.snapshot_keystat_pkg",
    return_value={"pkg": "p", "pkg_md5": "m"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.ExecHostAllocator")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.DbmClusterRepository")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.PayloadHandler")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.AsymmetricHandler.encrypt", return_value="token")
def test_keystat_uses_exechost(mock_token, mock_pwd, mock_repo, mock_alloc, mock_files, mock_pkg):
    mock_pwd.redis_get_password_by_domain.return_value = {"redis_password": "pwd"}
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["keystat-pkg"]
    cluster = SimpleNamespace(
        id=1,
        bk_biz_id=3,
        cluster_type=ClusterType.TendisRedisInstance.value,
        major_version="Redis-6",
        immute_domain="cache.test.db",
        bk_cloud_id=0,
        region="深圳",
    )
    mock_repo.fetch_many_cluster_dict.return_value = {1: cluster}
    mock_repo.fetch_storage_list.return_value = [{"ip": "127.0.0.1", "port": 30000, "instance_role": "redis_master"}]
    mock_alloc.acquire_for_cluster.return_value = SimpleNamespace(ip="127.0.0.8", bk_cloud_id=0)

    flow = RedisKeystatFlow(
        "root-k",
        {
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "uid": 1,
            "created_by": "admin",
            "infos": [
                {
                    "cluster_id": 1,
                    "ins": [{"addr": "127.0.0.1:30000"}],
                    "record_id": 1,
                    "check_last_visit": True,
                    "delimiter": "#",
                }
            ],
        },
    )
    with patch.object(RedisKeystatFlow, "_RedisKeystatFlow__get_nginx_ip", return_value="127.0.0.7"):
        flow.run_flow()
    mock_alloc.acquire_for_cluster.assert_called()
    builder = _RecorderBuilder.created[-1]
    file_lists = [act.get("kwargs", {}).get("file_list") for act in builder.acts if act.get("kwargs")]
    assert any(item and "keystat-pkg" in item for item in file_lists)


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_keystat.snapshot_keystat_pkg",
    return_value={"pkg": "p", "pkg_md5": "m"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.DbmClusterRepository")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.AsymmetricHandler.encrypt", return_value="token")
def test_keystat_releases_slots_when_build_fails_before_run_pipeline(mock_token, mock_repo, mock_files, mock_pkg):
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["keystat-pkg"]
    host = ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=31,
        ip="127.0.0.31",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = SimpleNamespace(
        id=1,
        bk_biz_id=3,
        cluster_type=ClusterType.TendisRedisInstance.value,
        major_version="Redis-6",
        immute_domain="cache.test.db",
        bk_cloud_id=0,
        region="深圳",
    )
    mock_repo.fetch_many_cluster_dict.return_value = {1: cluster}
    mock_repo.fetch_storage_list.return_value = [{"ip": "127.0.0.1", "port": 30000, "instance_role": "redis_master"}]
    flow = RedisKeystatFlow(
        "root-k-leak",
        {
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "uid": 1,
            "created_by": "admin",
            "infos": [
                {
                    "cluster_id": 1,
                    "ins": [{"addr": "127.0.0.1:30000"}],
                    "record_id": 1,
                    "check_last_visit": True,
                    "delimiter": "#",
                }
            ],
        },
    )
    with patch.object(RedisKeystatFlow, "_RedisKeystatFlow__get_nginx_ip", return_value="127.0.0.7"), patch.object(
        RedisKeystatFlow, "make_kwargs", side_effect=RuntimeError("编排失败")
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.run_flow()
    host.refresh_from_db()
    assert host.used_slots == 0
    assert ExecHostLease.objects.get(root_id="root-k-leak").status == "released"


@pytest.mark.django_db
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.Builder", _RecorderBuilder)
@patch(
    "backend.flow.engine.bamboo.scene.redis.redis_keystat.snapshot_keystat_pkg",
    return_value={"pkg": "p", "pkg_md5": "m"},
)
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.GetFileList")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.DbmClusterRepository")
@patch("backend.flow.engine.bamboo.scene.redis.redis_keystat.AsymmetricHandler.encrypt", return_value="token")
def test_keystat_release_failure_does_not_mask_original_error(mock_token, mock_repo, mock_files, mock_pkg):
    mock_files.return_value.get_db_actuator_package.return_value = ["dbactuator"]
    mock_files.return_value.redis_keystat_package.return_value = ["keystat-pkg"]
    ExecHost.objects.create(
        bk_cloud_id=0,
        bk_host_id=35,
        ip="127.0.0.35",
        region="深圳",
        status=ExecHostStatus.RUNNING.value,
        max_slots=1,
        used_slots=0,
        creator="admin",
        updater="admin",
    )
    cluster = SimpleNamespace(
        id=1,
        bk_biz_id=3,
        cluster_type=ClusterType.TendisRedisInstance.value,
        major_version="Redis-6",
        immute_domain="cache.test.db",
        bk_cloud_id=0,
        region="深圳",
    )
    mock_repo.fetch_many_cluster_dict.return_value = {1: cluster}
    mock_repo.fetch_storage_list.return_value = [{"ip": "127.0.0.1", "port": 30000, "instance_role": "redis_master"}]
    flow = RedisKeystatFlow(
        "root-k-mask",
        {
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "uid": 1,
            "created_by": "admin",
            "infos": [
                {
                    "cluster_id": 1,
                    "ins": [{"addr": "127.0.0.1:30000"}],
                    "record_id": 1,
                    "check_last_visit": True,
                    "delimiter": "#",
                }
            ],
        },
    )
    with patch.object(RedisKeystatFlow, "_RedisKeystatFlow__get_nginx_ip", return_value="127.0.0.7"), patch.object(
        RedisKeystatFlow, "make_kwargs", side_effect=RuntimeError("编排失败")
    ), patch(
        "backend.flow.engine.bamboo.scene.redis.redis_keystat.ExecHostAllocator.release_by_root_id",
        side_effect=RuntimeError("释放失败"),
    ):
        with pytest.raises(RuntimeError, match="编排失败"):
            flow.run_flow()
