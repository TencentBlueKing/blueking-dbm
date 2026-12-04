# -*- coding: utf-8 -*-
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_proxy.constants import ClusterServiceType
from backend.db_proxy.models import ClusterExtension
from backend.flow.utils.k8s_db.qdrant.qdrant_db_meta import QdrantDBMeta


@pytest.mark.django_db
def test_k8s_qdrant_delete_soft_deletes_only_qdrant_web_ui_extension():
    cluster = Cluster.objects.create(
        name="bkop-alex-1",
        immute_domain="bkop-alex-1.qdrant.test",
        bk_biz_id=10,
        cluster_type=ClusterType.K8sQdrantHa.value,
    )
    ClusterExtension.objects.create(
        creator="tester",
        updater="tester",
        ip="qdrant-clb.example.com",
        port="6333",
        service_type=ClusterServiceType.QDRANT_WEB_UI.value,
        cluster_name=cluster.name,
        db_type=DBType.K8sQdrant.value,
        bk_biz_id=cluster.bk_biz_id,
        bk_cloud_id=0,
        is_flush=True,
    )
    ClusterExtension.objects.create(
        creator="tester",
        updater="tester",
        ip="es-manager.example.com",
        port="5601",
        service_type=ClusterServiceType.KIBANA.value,
        cluster_name=cluster.name,
        db_type=DBType.Es.value,
        bk_biz_id=cluster.bk_biz_id,
        bk_cloud_id=0,
        is_flush=True,
    )

    with patch("backend.flow.utils.k8s_db.qdrant.qdrant_db_meta.api.cluster.qdrantha.delete") as delete:
        assert QdrantDBMeta({"cluster_id": cluster.id}).k8s_qdrant_delete() == {"id": cluster.id}

    qdrant_extension = ClusterExtension.objects.get(
        db_type=DBType.K8sQdrant.value,
        cluster_name=cluster.name,
        service_type=ClusterServiceType.QDRANT_WEB_UI.value,
    )
    old_extension = ClusterExtension.objects.get(
        db_type=DBType.Es.value,
        cluster_name=cluster.name,
        service_type=ClusterServiceType.KIBANA.value,
    )
    qdrant_extension.refresh_from_db()
    old_extension.refresh_from_db()
    assert qdrant_extension.is_deleted is True
    assert qdrant_extension.is_flush is False
    assert old_extension.is_deleted is False
    assert old_extension.is_flush is True
    delete.assert_called_once_with(cluster.id)
