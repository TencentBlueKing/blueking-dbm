# -*- coding: utf-8 -*-
import pytest

from backend.configuration.constants import DBType
from backend.db_proxy import nginxconf_tpl
from backend.db_proxy.constants import ClusterServiceType
from backend.db_proxy.models import ClusterExtension
from backend.utils.string import base64_decode


def _extension(db_type, service_type):
    return ClusterExtension(
        ip="qdrant-backend.example.com",
        port="8080",
        service_type=service_type,
        cluster_name="bkop-alex-1",
        db_type=db_type,
        bk_biz_id=10,
        bk_cloud_id=0,
    )


@pytest.mark.parametrize(
    "db_type, service_type, expected_file_name",
    [
        (DBType.Es.value, ClusterServiceType.KIBANA.value, "10_es_bkop-alex-1_nginx.conf"),
        (DBType.Doris.value, ClusterServiceType.DORIS_MANAGER.value, "10_doris_bkop-alex-1_nginx.conf"),
        (DBType.Hdfs.value, ClusterServiceType.HAPROXY.value, "10_hdfs_bkop-alex-1_nginx.conf"),
        (DBType.Kafka.value, ClusterServiceType.KAFKA_MANAGER.value, "10_kafka_bkop-alex-1_nginx.conf"),
        (DBType.Pulsar.value, ClusterServiceType.PULSAR_MANAGER.value, "10_pulsar_bkop-alex-1_nginx.conf"),
        (
            DBType.K8sQdrant.value,
            ClusterServiceType.QDRANT_WEB_UI.value,
            "10_k8s_qdrant_bkop-alex-1_nginx.conf",
        ),
    ],
)
def test_get_nginx_conf_file_name_is_stable_for_all_supported_components(db_type, service_type, expected_file_name):
    assert nginxconf_tpl.get_nginx_conf_file_name(_extension(db_type, service_type)) == expected_file_name


def test_render_qdrant_nginx_template():
    extension = _extension(DBType.K8sQdrant.value, ClusterServiceType.QDRANT_WEB_UI.value)
    service_path = "/10/qdrant/bkop-alex-1/qdrant_web_ui"

    result = nginxconf_tpl.render_nginx_tpl(extension, conf_tpl=nginxconf_tpl.k8s_qdrant_conf_tpl, encode=False)
    content = result["content"]

    assert result["file_name"] == "10_k8s_qdrant_bkop-alex-1_nginx.conf"
    assert f"location = {service_path} {{" in content
    assert f"return 302 {service_path}/dashboard;" in content
    assert f"location ^~ {service_path}/ {{" in content
    assert "proxy_pass http://qdrant-backend.example.com:8080/;" in content
    assert f"proxy_cookie_path / {service_path}/;" in content
    assert "proxy_redirect default;" in content
    assert f"proxy_redirect / {service_path}/;" in content
    assert f"sub_filter '/dashboard/' '{service_path}/dashboard/';" in content
    assert f"sub_filter 'path(\"/' 'path(\"{service_path}/';" in content
    assert f"sub_filter 'new URL(`/collections/' 'new URL(`{service_path}/collections/';" in content


def test_render_nginx_tpl_encodes_content_by_default():
    extension = _extension(DBType.Es.value, ClusterServiceType.KIBANA.value)

    result = nginxconf_tpl.render_nginx_tpl(extension, conf_tpl=nginxconf_tpl.es_conf_tpl)

    assert base64_decode(result["content"]).startswith("\nlocation /10/es/bkop-alex-1/kibana {")


def test_render_vmselect_nginx_template():
    extension = _extension(DBType.K8sVictoriametrics.value, ClusterServiceType.VM_WEB_UI.value)
    extension.ip, extension.port = "vm-clb.example.com", "8481"
    service_path = "/10/vm/bkop-alex-1/vm_web_ui"
    template = getattr(nginxconf_tpl, f"{extension.db_type}_conf_tpl")
    result = nginxconf_tpl.render_nginx_tpl(extension, conf_tpl=template, encode=False)

    assert result["file_name"] == "10_k8s_victoriametrics_bkop-alex-1_nginx.conf"
    assert f"return 302 {service_path}/select/0/vmui/$is_args$args;" in result["content"]
    assert f"location ^~ {service_path}/select/0/ {{" in result["content"]
    assert "proxy_pass http://vm-clb.example.com:8481/select/0/;" in result["content"]


def test_render_existing_bigdata_templates_keep_their_routes():
    cases = [
        (
            DBType.Es.value,
            ClusterServiceType.KIBANA.value,
            nginxconf_tpl.es_conf_tpl,
            "http://qdrant-backend.example.com:8080;",
        ),
        (
            DBType.Doris.value,
            ClusterServiceType.DORIS_MANAGER.value,
            nginxconf_tpl.doris_conf_tpl,
            "http://qdrant-backend.example.com:8080;",
        ),
        (
            DBType.Hdfs.value,
            ClusterServiceType.HAPROXY.value,
            nginxconf_tpl.hdfs_conf_tpl,
            "http://qdrant-backend.example.com:8080;",
        ),
        (
            DBType.Kafka.value,
            ClusterServiceType.KAFKA_MANAGER.value,
            nginxconf_tpl.kafka_conf_tpl,
            "http://qdrant-backend.example.com:8080;",
        ),
        (
            DBType.Pulsar.value,
            ClusterServiceType.PULSAR_MANAGER.value,
            nginxconf_tpl.pulsar_conf_tpl,
            "http://qdrant-backend.example.com:8080/ui/index.html;",
        ),
    ]

    for db_type, service_type, template, proxy_pass in cases:
        extension = _extension(db_type, service_type)
        content = nginxconf_tpl.render_nginx_tpl(extension, conf_tpl=template, encode=False)["content"]
        service_path = f"/10/{db_type}/bkop-alex-1/{service_type}"

        assert f"location {service_path} {{" in content
        assert f"proxy_pass {proxy_pass}" in content
        assert "/10/qdrant/" not in content
