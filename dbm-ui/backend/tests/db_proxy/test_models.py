# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType, SystemSettingsEnum
from backend.db_meta.enums import ClusterType
from backend.db_proxy.constants import ClusterServiceType
from backend.db_proxy.models import ClusterExtension


def _extension(db_type, service_type):
    return ClusterExtension(
        ip="backend.example.com",
        port="8080",
        service_type=service_type,
        cluster_name="bkop-alex-1",
        db_type=db_type,
        bk_biz_id=10,
        bk_cloud_id=0,
    )


@pytest.mark.parametrize(
    "db_type, service_type, expected_path",
    [
        (DBType.Es.value, ClusterServiceType.KIBANA.value, "/10/es/bkop-alex-1/kibana"),
        (DBType.Doris.value, ClusterServiceType.DORIS_MANAGER.value, "/10/doris/bkop-alex-1/doris_web_ui"),
        (DBType.Hdfs.value, ClusterServiceType.HAPROXY.value, "/10/hdfs/bkop-alex-1/ha_proxy"),
        (DBType.Kafka.value, ClusterServiceType.KAFKA_MANAGER.value, "/10/kafka/bkop-alex-1/kafka_manager"),
        (DBType.Pulsar.value, ClusterServiceType.PULSAR_MANAGER.value, "/10/pulsar/bkop-alex-1/pulsar_manager"),
        (
            DBType.K8sQdrant.value,
            ClusterServiceType.QDRANT_WEB_UI.value,
            "/10/qdrant/bkop-alex-1/qdrant_web_ui",
        ),
    ],
)
def test_service_path_routes_all_supported_components(db_type, service_type, expected_path):
    assert _extension(db_type, service_type).service_path == expected_path


@pytest.mark.parametrize(
    "db_type, service_type, expected_suffix",
    [
        (DBType.Es.value, ClusterServiceType.KIBANA.value, "/"),
        (DBType.Doris.value, ClusterServiceType.DORIS_MANAGER.value, "/"),
        (DBType.Hdfs.value, ClusterServiceType.HAPROXY.value, "/"),
        (DBType.Kafka.value, ClusterServiceType.KAFKA_MANAGER.value, ""),
        (DBType.Pulsar.value, ClusterServiceType.PULSAR_MANAGER.value, ""),
        (DBType.K8sQdrant.value, ClusterServiceType.QDRANT_WEB_UI.value, "/dashboard"),
    ],
)
def test_save_access_url_preserves_component_suffixes(db_type, service_type, expected_suffix):
    extension = _extension(db_type, service_type)

    with (
        patch(
            "backend.db_proxy.models.SystemSettings.get_setting_value",
            return_value={"0": "nginx.example.com"},
        ) as get_setting_value,
        patch.object(extension, "save") as save,
    ):
        extension.save_access_url("nginx.example.com:8081")

    get_setting_value.assert_called_once_with(key=SystemSettingsEnum.DBM_MANAGE_ADDRESS, default={})
    save.assert_called_once_with()
    assert extension.access_url == f"http://nginx.example.com:8081{extension.service_path}{expected_suffix}"


@pytest.mark.parametrize(
    "cluster_type, db_type, service_type",
    [
        (ClusterType.Es.value, DBType.Es.value, ClusterServiceType.KIBANA.value),
        (ClusterType.Doris.value, DBType.Doris.value, ClusterServiceType.DORIS_MANAGER.value),
        (ClusterType.Hdfs.value, DBType.Hdfs.value, ClusterServiceType.HAPROXY.value),
        (ClusterType.Kafka.value, DBType.Kafka.value, ClusterServiceType.KAFKA_MANAGER.value),
        (ClusterType.Pulsar.value, DBType.Pulsar.value, ClusterServiceType.PULSAR_MANAGER.value),
        (ClusterType.K8sQdrantHa.value, DBType.K8sQdrant.value, ClusterServiceType.QDRANT_WEB_UI.value),
    ],
)
def test_get_cluster_service_url_maps_cluster_type_to_db_type(cluster_type, db_type, service_type):
    cluster = SimpleNamespace(bk_biz_id=10, name="bkop-alex-1", cluster_type=cluster_type)
    extension = SimpleNamespace(access_url=f"https://proxy/{db_type}")

    with patch.object(ClusterExtension.objects, "get", return_value=extension) as get_extension:
        assert ClusterExtension.get_cluster_service_url(cluster) == extension.access_url

    get_extension.assert_called_once_with(
        bk_biz_id=10,
        db_type=db_type,
        cluster_name="bkop-alex-1",
        service_type=service_type,
        is_deleted=False,
    )


def test_get_cluster_service_url_returns_empty_for_unsupported_cluster_type():
    cluster = SimpleNamespace(bk_biz_id=10, name="bkop-alex-1", cluster_type="unsupported")

    with patch.object(ClusterExtension.objects, "get") as get_extension:
        assert ClusterExtension.get_cluster_service_url(cluster) == ""

    get_extension.assert_not_called()


def test_get_cluster_service_url_returns_empty_when_extension_is_missing():
    cluster = SimpleNamespace(bk_biz_id=10, name="bkop-alex-1", cluster_type=ClusterType.K8sQdrantHa.value)

    with patch.object(ClusterExtension.objects, "get", side_effect=ClusterExtension.DoesNotExist):
        assert ClusterExtension.get_cluster_service_url(cluster) == ""
