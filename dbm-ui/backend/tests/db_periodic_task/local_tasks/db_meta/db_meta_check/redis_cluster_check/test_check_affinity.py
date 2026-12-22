# -*- coding: utf-8 -*-
import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(scope="module")
def redis_affinity_module(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module(
            "backend.db_periodic_task.local_tasks.db_meta.db_meta_check.redis_cluster_check.check_affinity"
        )


def _storage(
    ip: str,
    cloud_zone: str,
    rack_id: str,
    cloud_region: str = "ap-guangzhou",
    slaves=None,
    subzone_id: int = 1,
):
    slave_tuples = [SimpleNamespace(receiver=s) for s in (slaves or [])]
    return SimpleNamespace(
        ip_port=f"{ip}:30000",
        machine_type="tendiscache",
        as_ejector=SimpleNamespace(all=lambda: slave_tuples),
        machine=SimpleNamespace(
            ip=ip,
            bk_cloud_region=cloud_region,
            bk_cloud_zone=cloud_zone,
            bk_sub_zone_id=subzone_id,
            bk_rack_id=rack_id,
        ),
    )


def test_normalize_and_resolve_cloud_location_helpers(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    assert checker._normalize_cloud_value(None) == ""
    assert checker._normalize_cloud_value("   ") == ""
    assert checker._normalize_cloud_value(" ap-guangzhou ") == "ap-guangzhou"

    assert checker._resolve_expected_cloud_region(None) is None
    assert checker._resolve_expected_cloud_region("") is None
    assert checker._resolve_expected_cloud_region("   ") is None
    assert checker._resolve_expected_cloud_region("default") is None
    assert checker._resolve_expected_cloud_region("DEFAULT") is None
    assert checker._resolve_expected_cloud_region(" ap-guangzhou ") == "ap-guangzhou"

    assert checker._resolve_expected_cloud_zone(None) is None
    assert checker._resolve_expected_cloud_zone([]) is None
    assert checker._resolve_expected_cloud_zone(["", "  "]) is None
    assert checker._resolve_expected_cloud_zone(["", " ap-guangzhou-1 ", "ap-guangzhou-2"]) == "ap-guangzhou-1"

    m_missing_both = SimpleNamespace(bk_cloud_region="", bk_cloud_zone="  ", bk_sub_zone_id=1)
    assert checker._get_missing_cloud_fields(m_missing_both) == ["bk_cloud_region", "bk_cloud_zone"]
    m_missing_zone = SimpleNamespace(bk_cloud_region="ap-guangzhou", bk_cloud_zone=None, bk_sub_zone_id=1)
    assert checker._get_missing_cloud_fields(m_missing_zone) == ["bk_cloud_zone"]
    m_complete = SimpleNamespace(bk_cloud_region="ap-guangzhou", bk_cloud_zone="ap-guangzhou-1")
    assert checker._get_missing_cloud_fields(m_complete) == []


def _proxy(
    ip: str,
    cloud_zone: str,
    rack_id: str,
    cloud_region: str = "ap-guangzhou",
    subzone_id: int = 1,
):
    return SimpleNamespace(
        machine_type="twemproxy",
        machine=SimpleNamespace(
            ip=ip,
            bk_cloud_region=cloud_region,
            bk_cloud_zone=cloud_zone,
            bk_sub_zone_id=subzone_id,
            bk_rack_id=rack_id,
        ),
    )


def test_proxy_affinity_missing_cloud_metadata_returns_warning(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker
    proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a", cloud_region="ap-guangzhou", subzone_id=101),
        _proxy("1.1.1.2", "", "rack-b", cloud_region="ap-guangzhou", subzone_id=101),
    ]

    result = checker._validate_proxies_affinity(
        proxy_instances=proxies,
        affinity_level=redis_affinity_module.AffinityEnum.SAME_SUBZONE_CROSS_SWTICH,
        expected_cloud_zone="ap-guangzhou-1",
        expected_cloud_region="ap-guangzhou",
    )

    assert result["state"] == redis_affinity_module.ReportStateType.WARNING
    assert "1.1.1.2(bk_cloud_zone)" in result["msg"]


def test_proxy_affinity_cloud_region_mismatch_with_cluster_and_cross_region(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker
    proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a", cloud_region="ap-guangzhou"),
        _proxy("1.1.1.2", "ap-shanghai-1", "rack-b", cloud_region="ap-shanghai"),
    ]

    res_expected = checker._validate_proxies_affinity(
        proxy_instances=proxies,
        affinity_level=redis_affinity_module.AffinityEnum.CROS_SUBZONE,
        expected_cloud_region="ap-guangzhou",
    )
    assert res_expected["state"] == redis_affinity_module.ReportStateType.ABNORMAL
    assert "1.1.1.2(ap-shanghai)" in res_expected["msg"]
    assert "ap-guangzhou" in res_expected["msg"]

    res_unset = checker._validate_proxies_affinity(
        proxy_instances=proxies,
        affinity_level=redis_affinity_module.AffinityEnum.CROS_SUBZONE,
        expected_cloud_region=None,
    )
    assert res_unset["state"] == redis_affinity_module.ReportStateType.ABNORMAL
    assert "2 个不同云地域" in res_unset["msg"]
    assert "ap-guangzhou" in res_unset["msg"]
    assert "ap-shanghai" in res_unset["msg"]


def test_proxy_affinity_same_subzone_cross_switch_cloud_zone_and_rack(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker
    level = redis_affinity_module.AffinityEnum.SAME_SUBZONE_CROSS_SWTICH

    ok_proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        _proxy("1.1.1.2", "ap-guangzhou-1", "rack-b"),
    ]
    ok_res = checker._validate_proxies_affinity(
        proxy_instances=ok_proxies,
        affinity_level=level,
        expected_cloud_zone="ap-guangzhou-1",
        expected_cloud_region="ap-guangzhou",
    )
    assert ok_res["state"] == redis_affinity_module.ReportStateType.NORMAL.value

    wrong_zone_proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-2", "rack-a"),
        _proxy("1.1.1.2", "ap-guangzhou-2", "rack-b"),
    ]
    wrong_zone_res = checker._validate_proxies_affinity(
        proxy_instances=wrong_zone_proxies,
        affinity_level=level,
        expected_cloud_zone="ap-guangzhou-1",
        expected_cloud_region="ap-guangzhou",
    )
    assert wrong_zone_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL
    assert "可用区(ap-guangzhou-2)" in wrong_zone_res["msg"]
    assert "可用区(ap-guangzhou-1)" in wrong_zone_res["msg"]

    same_rack_proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        _proxy("1.1.1.2", "ap-guangzhou-1", "rack-a"),
    ]
    rack_res = checker._validate_proxies_affinity(
        proxy_instances=same_rack_proxies,
        affinity_level=level,
        expected_cloud_zone="ap-guangzhou-1",
        expected_cloud_region="ap-guangzhou",
    )
    assert rack_res["state"] == redis_affinity_module.ReportStateType.WARNING
    assert "可用区(ap-guangzhou-1)" in rack_res["msg"]


def test_proxy_affinity_cross_subzone_and_cross_rack(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    overloaded_proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        _proxy("1.1.1.2", "ap-guangzhou-1", "rack-b"),
        _proxy("1.1.1.3", "ap-guangzhou-1", "rack-c"),
    ]
    cross_sz_res = checker._validate_proxies_affinity(
        proxy_instances=overloaded_proxies,
        affinity_level=redis_affinity_module.AffinityEnum.CROS_SUBZONE,
        expected_cloud_region="ap-guangzhou",
    )
    assert cross_sz_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL
    assert "可用区(ap-guangzhou-1)" in cross_sz_res["msg"]

    same_rack_proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        _proxy("1.1.1.2", "ap-guangzhou-1", "rack-a"),
    ]
    cross_rack_res = checker._validate_proxies_affinity(
        proxy_instances=same_rack_proxies,
        affinity_level=redis_affinity_module.AffinityEnum.CROSS_RACK,
        expected_cloud_region="ap-guangzhou",
    )
    assert cross_rack_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL
    assert "可用区(ap-guangzhou-1)" in cross_rack_res["msg"]


def test_same_subzone_cross_switch_suggests_moving_slave_to_expected_subzone(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    msg = checker._check_backend_same_subzone(
        master_obj=_storage("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        slave_obj=_storage("1.1.1.2", "ap-guangzhou-2", "rack-b"),
        expected_cloud_zone="ap-guangzhou-1",
    )

    assert "请将副节点机器 1.1.1.2 替换或迁移到 可用区(ap-guangzhou-1) 且不同机架" in msg
    assert "主节点机器 1.1.1.1 替换" not in msg


def test_same_subzone_cross_switch_suggests_moving_master_when_slave_is_in_expected_subzone(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    msg = checker._check_backend_same_subzone(
        master_obj=_storage("1.1.1.2", "ap-guangzhou-2", "rack-b"),
        slave_obj=_storage("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        expected_cloud_zone="ap-guangzhou-1",
    )

    assert "请将主节点机器 1.1.1.2 替换或迁移到 可用区(ap-guangzhou-1) 且不同机架" in msg
    assert "副节点机器 1.1.1.1 替换" not in msg


def test_backend_same_subzone_both_outside_expected_cloud_zone(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    msg = checker._check_backend_same_subzone(
        master_obj=_storage("1.1.1.1", "ap-guangzhou-2", "rack-a"),
        slave_obj=_storage("1.1.1.2", "ap-guangzhou-2", "rack-b"),
        expected_cloud_zone="ap-guangzhou-1",
    )

    assert "主节点机器 1.1.1.1" in msg
    assert "副节点机器 1.1.1.2" in msg
    assert "可用区(ap-guangzhou-1) 且不同机架" in msg


def test_backend_cross_subzone_and_cross_rack_cloud_zone(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker

    same_zone_msg = checker._check_backend_cross_subzone(
        master_obj=_storage("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        slave_obj=_storage("1.1.1.2", "ap-guangzhou-1", "rack-b"),
    )
    assert "可用区(ap-guangzhou-1)" in same_zone_msg

    diff_zone_same_rack = checker._check_backend_cross_rack(
        master_obj=_storage("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        slave_obj=_storage("1.1.1.2", "ap-guangzhou-2", "rack-a"),
    )
    assert diff_zone_same_rack is None

    same_zone_same_rack = checker._check_backend_cross_rack(
        master_obj=_storage("1.1.1.1", "ap-guangzhou-1", "rack-a"),
        slave_obj=_storage("1.1.1.2", "ap-guangzhou-1", "rack-a"),
    )
    assert "可用区(ap-guangzhou-1)" in same_zone_same_rack
    assert "同一机架" in same_zone_same_rack


def test_backend_cloud_region_consistency_and_missing_metadata_aggregation(redis_affinity_module):
    checker = redis_affinity_module.RedisAffinityChecker
    level = redis_affinity_module.AffinityEnum.CROS_SUBZONE.value

    # Missing cloud metadata on slave -> WARNING (no fallback to bk_sub_zone_id)
    slave_missing = _storage("1.1.1.2", "", "rack-b", cloud_region="ap-guangzhou", subzone_id=2)
    master_warn = _storage("1.1.1.1", "ap-guangzhou-1", "rack-a", slaves=[slave_missing], subzone_id=1)
    warn_res, warn_slaves = checker._check_master_slave_affinity(
        master_instances=[master_warn],
        affinity_level=level,
        expected_cloud_region="ap-guangzhou",
    )
    assert warn_res["state"] == redis_affinity_module.ReportStateType.WARNING.value
    assert warn_slaves == ["1.1.1.2"]
    assert "bk_cloud_zone" in warn_res["msg"]

    # Region mismatch against cluster expected_cloud_region -> ABNORMAL
    slave_wrong_region = _storage("1.1.1.3", "ap-shanghai-1", "rack-c", cloud_region="ap-shanghai")
    master_reg = _storage("1.1.1.1", "ap-guangzhou-1", "rack-a", slaves=[slave_wrong_region])
    reg_res, reg_slaves = checker._check_master_slave_affinity(
        master_instances=[master_reg],
        affinity_level=level,
        expected_cloud_region="ap-guangzhou",
    )
    assert reg_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL.value
    assert reg_slaves == ["1.1.1.3"]
    assert "云地域(ap-guangzhou)" in reg_res["msg"]
    assert "副节点机器 1.1.1.3" in reg_res["msg"]

    # Region mismatch when cluster expected_cloud_region is None -> ABNORMAL
    unset_reg_res, _ = checker._check_master_slave_affinity(
        master_instances=[master_reg],
        affinity_level=level,
        expected_cloud_region=None,
    )
    assert unset_reg_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL.value
    assert "同一云地域" in unset_reg_res["msg"]

    # Multi-slave aggregation: WARNING + ABNORMAL -> ABNORMAL
    master_multi = _storage(
        "1.1.1.1",
        "ap-guangzhou-1",
        "rack-a",
        slaves=[slave_missing, slave_wrong_region],
    )
    multi_res, multi_slaves = checker._check_master_slave_affinity(
        master_instances=[master_multi],
        affinity_level=level,
        expected_cloud_region="ap-guangzhou",
    )
    assert multi_res["state"] == redis_affinity_module.ReportStateType.ABNORMAL.value
    assert multi_slaves == ["1.1.1.2", "1.1.1.3"]


def test_check_redis_affinity_exits_when_disabled(redis_affinity_module):
    config = redis_affinity_module.RedisAffinityCheckConfig(enabled=False)

    with patch.object(redis_affinity_module.RedisAffinityCheckConfig, "from_settings", return_value=config):
        with patch.object(redis_affinity_module, "RedisAffinityChecker") as checker_cls:
            redis_affinity_module.check_redis_affinity()

    checker_cls.assert_not_called()


def test_get_candidate_clusters_filters_by_bk_cloud_ids(redis_affinity_module):
    config = redis_affinity_module.RedisAffinityCheckConfig(
        cluster_types=["RedisInstance"],
        bk_cloud_ids=[0],
    )
    query = MagicMock()
    query.exclude.return_value = query
    query.filter.return_value = query
    query.values_list.return_value = [1, 2]

    with patch.object(redis_affinity_module.Cluster.objects, "filter", return_value=query) as cluster_filter:
        redis_affinity_module._get_candidate_cluster_ids(config)

    cluster_filter.assert_called_once_with(cluster_type__in=["RedisInstance"])
    query.filter.assert_called_once_with(bk_cloud_id__in=[0])
    query.values_list.assert_called_once_with("id", flat=True)


def test_get_candidate_clusters_checks_all_clouds_when_bk_cloud_ids_empty(redis_affinity_module):
    config = redis_affinity_module.RedisAffinityCheckConfig(cluster_types=["RedisInstance"])
    query = MagicMock()
    query.exclude.return_value = query
    query.values_list.return_value = []

    with patch.object(redis_affinity_module.Cluster.objects, "filter", return_value=query):
        redis_affinity_module._get_candidate_cluster_ids(config)

    query.filter.assert_not_called()


def test_check_all_clusters_ingests_portrait_and_survives_ingest_failure(redis_affinity_module):
    config = redis_affinity_module.RedisAffinityCheckConfig(enabled=True, cluster_types=["RedisInstance"])
    cluster = SimpleNamespace(id=1, immute_domain="a.redis.db", bk_biz_id=1001)
    warning_row = {
        "cluster": cluster,
        "state": redis_affinity_module.ReportStateType.WARNING,
        "msg": "affinity warning",
        "subtype": redis_affinity_module.MetaCheckSubType.AffinityViolation,
    }

    with patch.object(redis_affinity_module, "RedisReportWriter"):
        checker = redis_affinity_module.RedisAffinityChecker(config)

    with patch.object(redis_affinity_module, "delete_old_meta_check_reports"), patch.object(
        redis_affinity_module, "_get_candidate_cluster_ids", return_value=[1]
    ), patch.object(redis_affinity_module, "_fetch_affinity_ignore_cluster_ids", return_value=set()), patch.object(
        redis_affinity_module, "_load_affinity_clusters_page", return_value=[cluster]
    ), patch.object(
        checker, "_should_ignore_cluster", return_value=False
    ), patch.object(
        checker, "_check_cluster_affinity", return_value=[warning_row]
    ), patch.object(
        redis_affinity_module, "safe_write_meta_reports"
    ) as write_mock, patch.object(
        redis_affinity_module, "ingest_daily_cluster_rows"
    ) as ingest:
        checker.check_all_clusters()

    write_mock.assert_called_once()
    ingest.assert_called_once()
    assert ingest.call_args.kwargs["prefix"] == "[亲和性]"
    assert ingest.call_args.kwargs["dimension"] == redis_affinity_module.RedisPortraitDimensionCode.TOPOLOGY_SCALE

    with patch.object(redis_affinity_module, "delete_old_meta_check_reports"), patch.object(
        redis_affinity_module, "_get_candidate_cluster_ids", return_value=[1]
    ), patch.object(redis_affinity_module, "_fetch_affinity_ignore_cluster_ids", return_value=set()), patch.object(
        redis_affinity_module, "_load_affinity_clusters_page", return_value=[cluster]
    ), patch.object(
        checker, "_should_ignore_cluster", return_value=False
    ), patch.object(
        checker, "_check_cluster_affinity", return_value=[warning_row]
    ), patch.object(
        redis_affinity_module, "safe_write_meta_reports"
    ), patch(
        "backend.db_report.portrait.redis_ingest.ingest_summary",
        side_effect=RuntimeError("portrait boom"),
    ):
        checker.check_all_clusters()


def test_check_cluster_affinity_end_to_end_uses_cloud_fields_and_ignores_legacy_zone_list(redis_affinity_module):
    config = redis_affinity_module.RedisAffinityCheckConfig(enabled=True)
    with patch.object(redis_affinity_module, "RedisReportWriter"):
        checker = redis_affinity_module.RedisAffinityChecker(config)

    proxies = [
        _proxy("1.1.1.1", "ap-guangzhou-2", "rack-a", cloud_region="ap-guangzhou"),
        _proxy("1.1.1.2", "ap-guangzhou-2", "rack-b", cloud_region="ap-guangzhou"),
    ]
    slave = _storage("1.1.1.4", "ap-guangzhou-2", "rack-b", cloud_region="ap-guangzhou")
    master = _storage("1.1.1.3", "ap-guangzhou-2", "rack-a", cloud_region="ap-guangzhou", slaves=[slave])
    master.instance_role = redis_affinity_module.InstanceRole.REDIS_MASTER.value

    # cloud_zone_list is empty while legacy zone_list is non-empty -> must NOT fall back to zone_list
    cluster_empty_cloud_zone = SimpleNamespace(
        id=1,
        bk_biz_id=1001,
        immute_domain="cache.redis.db",
        cluster_type=redis_affinity_module.ClusterType.TendisTwemproxyRedisInstance.value,
        disaster_tolerance_level=redis_affinity_module.AffinityEnum.SAME_SUBZONE_CROSS_SWTICH.value,
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=[],
        zone_list=[999],
        proxyinstance_set=SimpleNamespace(all=lambda: proxies),
        storageinstance_set=SimpleNamespace(all=lambda: [master, slave]),
    )
    slave.instance_role = redis_affinity_module.InstanceRole.REDIS_SLAVE.value

    with patch.object(redis_affinity_module, "is_cluster_labeled_with", return_value=False):
        rows_ok = checker._check_cluster_affinity(cluster_empty_cloud_zone, dba_cache={1001: "dba"})

    assert len(rows_ok) == 1
    assert rows_ok[0]["state"] == redis_affinity_module.ReportStateType.NORMAL

    # Now pin cloud_zone_list to ap-guangzhou-1 -> both proxy and backend must report ABNORMAL
    cluster_pinned_zone = SimpleNamespace(
        **{**cluster_empty_cloud_zone.__dict__, "cloud_zone_list": ["ap-guangzhou-1"]}
    )
    with patch.object(redis_affinity_module, "is_cluster_labeled_with", return_value=False):
        rows_fail = checker._check_cluster_affinity(cluster_pinned_zone, dba_cache={1001: "dba"})

    assert len(rows_fail) == 2
    assert all(row["state"] == redis_affinity_module.ReportStateType.ABNORMAL for row in rows_fail)
    assert all("可用区(ap-guangzhou-1)" in str(row["msg"]) for row in rows_fail)
