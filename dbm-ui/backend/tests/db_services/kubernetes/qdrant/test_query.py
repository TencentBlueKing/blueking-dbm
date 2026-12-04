# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

from backend.db_services.kubernetes.qdrant.query import QdrantHaListRetrieveResource


def test_qdrant_cluster_representation_includes_access_url():
    cluster = MagicMock()

    with (
        patch(
            "backend.db_services.kubernetes.qdrant.query."
            "KubernetesBaseListRetrieveResource._to_cluster_representation",
            return_value={"name": "bkop-alex-1"},
        ),
        patch(
            "backend.db_services.kubernetes.qdrant.query.ClusterExtension.get_cluster_service_url",
            return_value="https://proxy.example.com/10/qdrant/bkop-alex-1/qdrant_web_ui/dashboard",
        ) as get_cluster_service_url,
    ):
        result = QdrantHaListRetrieveResource._to_cluster_representation(cluster)

    assert result == {
        "name": "bkop-alex-1",
        "access_url": "https://proxy.example.com/10/qdrant/bkop-alex-1/qdrant_web_ui/dashboard",
    }
    get_cluster_service_url.assert_called_once_with(cluster)
