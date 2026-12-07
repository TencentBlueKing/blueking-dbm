# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

import pytest

from backend.flow.utils.redis.redis_rollback_exercise_resource import (
    all_infos_have_redis,
    build_apply_detail_from_machine,
    build_resource_apply_summary,
    format_resource_hosts,
)


@pytest.mark.django_db
def test_build_apply_detail_from_machine_uses_disk_mem_and_cloud_region():
    cluster = MagicMock()
    cluster.bk_cloud_id = 0
    cluster.bk_cloud_region = "ap-guangzhou"

    machine = MagicMock()
    machine.spec_config = {"cpu": {"min": 4, "max": 8}, "mem": {"min": 16, "max": 32}}
    machine.storage_device = {"/data": {"size": 200, "disk_type": "SSD"}}
    machine.spec_id = 999

    detail = build_apply_detail_from_machine(0, cluster, machine)

    assert detail["group_mark"] == "0_redis"
    assert detail["bk_cloud_id"] == 0
    assert detail["spec"]["cpu"] == {"min": 0, "max": 0}
    assert detail["spec"]["ram"]["min"] == 16 * 1024
    assert detail["storage_spec"][0]["min"] == 200
    assert "spec_id" not in detail
    assert detail["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}


@pytest.mark.django_db
@pytest.mark.parametrize("cloud_region", ["", "default", "  default  "])
def test_build_apply_detail_from_machine_random_or_empty_region_omits_location_spec(cloud_region):
    cluster = MagicMock()
    cluster.bk_cloud_id = 0
    cluster.bk_cloud_region = cloud_region

    machine = MagicMock()
    machine.spec_config = {"cpu": {"min": 2}, "mem": {"min": 3}}
    machine.storage_device = {"/data": {"size": 50}}
    machine.spec_id = 0

    detail = build_apply_detail_from_machine(0, cluster, machine)

    assert "location_spec" not in detail


def test_all_infos_have_redis():
    assert all_infos_have_redis([{"redis": [{"ip": "1.1.1.1"}]}]) is True
    assert all_infos_have_redis([{"redis": []}]) is False
    assert all_infos_have_redis([]) is False


def test_format_resource_hosts_and_summary_preserve_cloud_location():
    hosts = [
        {
            "bk_biz_id": 100,
            "ip": "2.2.2.2",
            "bk_cloud_id": 0,
            "bk_host_id": 202,
            "idc_id": 1,
            "cpu_num": 4,
            "total_storage_cap": 200,
            "dram_cap": 16384,
            "os_name": "linux",
            "os_type": "1",
            "storage_device": {},
            "city": "深圳",
            "sub_zone": "光明",
            "sub_zone_id": 12,
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone": "ap-guangzhou-3",
            "rack_id": "r1",
            "device_class": "S5",
            "dedicated_biz": 100,
            "labels": [],
            "rs_type": "redis",
        }
    ]
    formatted = format_resource_hosts(hosts, {100: "demo"}, {})
    assert formatted[0]["bk_cloud_region"] == "ap-guangzhou"
    assert formatted[0]["bk_cloud_zone"] == "ap-guangzhou-3"
    assert formatted[0]["city"] == "深圳"

    cluster = MagicMock(id=1, immute_domain="test.db", bk_cloud_region="ap-shanghai", region="上海")
    info = {"instance_ip": "1.1.1.1", "instance_port": 30000}
    summary = build_resource_apply_summary(info, cluster, formatted[0])
    assert summary["region"] == "ap-guangzhou"

    fallback_host = dict(formatted[0], bk_cloud_region="", city="")
    fallback_summary = build_resource_apply_summary(info, cluster, fallback_host)
    assert fallback_summary["region"] == "ap-shanghai"


@patch("backend.flow.utils.redis.redis_rollback_exercise_resource.apply_resource")
@patch("backend.flow.utils.redis.redis_rollback_exercise_resource.MachineEvent.host_event_trigger")
@patch("backend.flow.utils.redis.redis_rollback_exercise_resource.get_instance_machine")
@patch("backend.flow.utils.redis.redis_rollback_exercise_resource.Cluster.objects.get")
def test_apply_exercise_resources_dispatches_v2_and_marks_failure_on_api_error(
    mock_cluster_get, mock_get_machine, mock_event, mock_apply
):
    from backend.db_services.dbresource.apply_protocol import build_v2_apply_params
    from backend.flow.utils.redis.redis_rollback_exercise_resource import apply_exercise_resources

    cluster = MagicMock()
    cluster.id = 1
    cluster.bk_cloud_id = 0
    cluster.bk_cloud_region = "ap-guangzhou"
    mock_cluster_get.return_value = cluster
    mock_get_machine.return_value = MagicMock(
        spec_config={"cpu": {"min": 1}, "mem": {"min": 1}},
        storage_device={"/data": {"size": 100}},
        spec_id=0,
    )
    mock_apply.return_value = {"code": 1, "message": "lake"}

    ticket_data = {
        "bk_biz_id": 100,
        "uid": 1,
        "ticket_type": "REDIS_ROLLBACK_EXERCISE",
        "created_by": "system",
        "infos": [
            {
                "cluster_id": 1,
                "instance_ip": "1.1.1.1",
                "instance_port": 30000,
                "report_id": 10,
            }
        ],
    }

    result = apply_exercise_resources(ticket_data, "root-id")

    assert result.success is False
    mock_event.assert_not_called()
    params = mock_apply.call_args.kwargs["params"]
    assert params["resource_type"] == "redis"
    assert params["details"][0]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}
    with patch("backend.db_services.dbresource.apply_protocol.CloudZoneIndex") as mock_index:
        mock_index.return_value.zones = set()
        v2_payload = build_v2_apply_params(params)
    assert v2_payload["affinity_dimension"] == "bk_cloud_zone"
    assert v2_payload["details"][0]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}
