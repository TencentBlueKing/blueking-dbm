# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.configuration.constants import DBType
from backend.db_proxy.constants import ClusterServiceType, ExtensionType
from backend.utils.string import base64_decode


class FakeExtensionList(list):
    def exists(self):
        return bool(self)


@pytest.mark.django_db
def test_clean_deleted_conf_uses_shared_qdrant_file_name():
    from backend.db_periodic_task.local_tasks.db_proxy import sync_cluster_nginx_conf as mod

    deleted_extension = SimpleNamespace(
        id=99,
        bk_cloud_id=0,
        bk_biz_id=10,
        db_type=DBType.K8sQdrant.value,
        cluster_name="bkop-alex-1",
        service_type=ClusterServiceType.QDRANT_WEB_UI.value,
    )
    nginx_extension = SimpleNamespace(details={"bk_cloud_id": 0, "ip": "nginx.example.com"})
    nginx_extensions = FakeExtensionList([nginx_extension])
    filter_result = MagicMock()
    filter_result.order_by.return_value = filter_result
    filter_result.__getitem__.return_value = [deleted_extension]

    with (
        patch.object(mod.env, "CLOUD_CONTAINER_ENABLE", False),
        patch.object(mod.ClusterExtension.objects, "filter", return_value=filter_result),
        patch.object(
            mod.DBExtension,
            "get_extension_in_cloud",
            return_value=nginx_extensions,
        ) as get_extensions,
        patch.object(
            mod.JobApi,
            "fast_execute_script",
            return_value={"result": True, "data": {"job_instance_id": 1}},
        ) as execute,
        patch.object(mod.RedisConn, "lpush"),
        patch.object(mod.RedisConn, "expire"),
        patch.object(mod.time, "sleep"),
        patch.object(mod, "build_job_callback_url", return_value="https://dbm/callback"),
    ):
        mod.clean_deleted_cluster_service_nginx_conf()

    get_extensions.assert_called_once_with(bk_cloud_id=0, extension_type=ExtensionType.NGINX)
    payload = execute.call_args.args[0]
    script = base64_decode(payload["script_content"])
    assert (
        "rm -f -- /usr/local/bkdb/nginx-portable/conf/cluster_service/10_k8s_qdrant_bkop-alex-1_nginx.conf" in script
    )


@pytest.mark.django_db
def test_inspect_conf_uses_shared_qdrant_file_name():
    from backend.db_periodic_task.local_tasks.db_proxy import sync_cluster_nginx_conf as mod

    flushed_extension = SimpleNamespace(
        id=99,
        bk_cloud_id=0,
        bk_biz_id=10,
        db_type=DBType.K8sQdrant.value,
        cluster_name="bkop-alex-1",
        service_type=ClusterServiceType.QDRANT_WEB_UI.value,
    )
    nginx_extension = SimpleNamespace(details={"bk_cloud_id": 0, "ip": "nginx.example.com"})
    nginx_extensions = FakeExtensionList([nginx_extension])
    filter_result = MagicMock()
    filter_result.order_by.return_value = [flushed_extension]

    with (
        patch.object(mod.env, "CLOUD_CONTAINER_ENABLE", False),
        patch.object(mod.ClusterExtension.objects, "filter", return_value=filter_result),
        patch.object(mod.DBExtension, "get_extension_in_cloud", return_value=nginx_extensions) as get_extensions,
        patch.object(
            mod.JobApi,
            "fast_execute_script",
            return_value={"result": True, "data": {"job_instance_id": 1}},
        ) as execute,
        patch.object(mod.RedisConn, "lpush"),
        patch.object(mod.RedisConn, "expire"),
        patch.object(mod.time, "sleep"),
        patch.object(mod, "build_job_callback_url", return_value="https://dbm/callback"),
    ):
        mod.inspect_cluster_service_nginx_conf()

    get_extensions.assert_called_once_with(bk_cloud_id=0, extension_type=ExtensionType.NGINX)
    payload = execute.call_args.args[0]
    script = base64_decode(payload["script_content"])
    assert "test -f /usr/local/bkdb/nginx-portable/conf/cluster_service/10_k8s_qdrant_bkop-alex-1_nginx.conf" in script
