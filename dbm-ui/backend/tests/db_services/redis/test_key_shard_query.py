from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.db_services.redis.toolbox.key_shard_query import (
    ExactShardRouter,
    KeyShardQueryPermission,
    KeyShardQuerySerializer,
    query_key_shards,
    uses_cluster_protocol,
)

MODULE = "backend.db_services.redis.toolbox.key_shard_query"


def test_preserve_exact_keys_and_duplicates():
    keys = [' a "quoted" key* ', "a''b", "a?b", "a?b"]
    serializer = KeyShardQuerySerializer(data={"rows": [{"domain": "cache.test", "keys": keys}]})
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["rows"][0]["keys"] == keys


@pytest.mark.parametrize(
    "rows",
    [[], [{"domain": "a", "keys": []}], [{"domain": "a", "keys": ["k"] * 101}], [{"domain": "a", "keys": ["k"]}] * 2],
)
def test_reject_invalid_requests(rows):
    assert not KeyShardQuerySerializer(data={"rows": rows}).is_valid()


def test_drs_receives_existing_string_command():
    cluster = SimpleNamespace(bk_cloud_id=0)
    router = ExactShardRouter(cluster)
    key = "user:*?[]"
    with patch(MODULE + ".DRSApi.redis_rpc", return_value=[{"result": 123}]) as rpc:
        assert router._rpc("1.1.1.1:6379", "secret", "cluster keyslot " + key) == "123"
    assert "command_args" not in rpc.call_args.args[0]
    assert rpc.call_args.args[0]["command"] == "cluster keyslot " + key


@pytest.mark.parametrize("key", ["user name", " user", "user\tname", "user\nname", 'user:"alice"', "user:''alice''"])
@pytest.mark.parametrize("prefix", ["getserver ", "cluster keyslot "])
def test_unsafe_keys_are_rejected_before_drs(prefix, key):
    router = ExactShardRouter(SimpleNamespace(bk_cloud_id=0))
    with patch(MODULE + ".DRSApi.redis_rpc") as rpc:
        with pytest.raises(ValueError, match="DRS"):
            router._rpc("1.1.1.1:6379", "secret", prefix + key)
    rpc.assert_not_called()


def test_cluster_failure_is_atomic_and_order_is_preserved():
    clusters = [
        SimpleNamespace(id=i, immute_domain=domain, status="normal", phase="online")
        for i, domain in enumerate(["first", "bad", "last"])
    ]
    shard = SimpleNamespace(current_master="1.1.1.1:6379", current_slave=None)
    rows = [
        {"domain": "first", "keys": ["z", "a", "z"]},
        {"domain": "bad", "keys": ["ok", "bad"]},
        {"domain": "missing", "keys": ["k"]},
        {"domain": "last", "keys": ["last"]},
    ]
    with patch(MODULE + ".Cluster.objects.filter", return_value=clusters), patch(
        MODULE + ".ClusterOperateRecord.get_cluster_records_map", return_value={}
    ), patch.object(ExactShardRouter, "locate", side_effect=[[shard] * 3, ValueError(), [shard]]):
        result = query_key_shards(3, rows)
    assert [(r["domain"], r["key"]) for r in result["results"]] == [
        ("first", "z"),
        ("first", "a"),
        ("first", "z"),
        ("last", "last"),
    ]
    assert result["failed_clusters"] == ["bad", "missing"]
    assert result["success_cluster_count"] == result["failed_cluster_count"] == 2
    assert all(row["slave"] == "-" for row in result["results"])


@pytest.mark.parametrize(
    "cluster_type", ["RedisCluster", "TendisplusCluster", "PredixyRedisCluster", "PredixyTendisplusCluster"]
)
def test_cluster_protocol_variants(cluster_type):
    assert uses_cluster_protocol(cluster_type)


def test_permission_resolves_domains_in_url_business():
    request = SimpleNamespace(data={"rows": [{"domain": "cache.test", "keys": ["key"]}]})
    view = SimpleNamespace(kwargs={"bk_biz_id": 3})
    with patch(MODULE + ".Cluster.objects.filter") as query:
        query.return_value.values_list.return_value = [42]
        assert KeyShardQueryPermission.cluster_ids(request, view) == [42]
    query.assert_called_once_with(bk_biz_id=3, immute_domain__in=["cache.test"])


def test_all_failed_clusters_return_empty_results():
    with patch(MODULE + ".Cluster.objects.filter", return_value=[]), patch(
        MODULE + ".ClusterOperateRecord.get_cluster_records_map", return_value={}
    ):
        result = query_key_shards(3, [{"domain": "missing", "keys": ["k"]}])
    assert result["results"] == []
    assert result["failed_clusters"] == ["missing"]
    assert result["success_cluster_count"] == result["total"] == 0


def test_cluster_topology_failure_never_falls_back_to_metadata():
    router = ExactShardRouter(SimpleNamespace(cluster_type="RedisCluster"))
    with patch.object(router.resolver, "_from_cluster_nodes", return_value=(None, "unavailable")), patch.object(
        router.resolver, "from_db_meta"
    ) as metadata:
        with pytest.raises(ValueError, match="unavailable"):
            router.locate(["key"])
    metadata.assert_not_called()


@pytest.mark.parametrize(
    "status,phase,records",
    [
        ("abnormal", "online", []),
        ("normal", "offline", []),
        ("normal", "online", [{"ticket_type": "REDIS_SHARD_ADD"}]),
    ],
)
def test_unavailable_or_changing_cluster_is_not_queried(status, phase, records):
    cluster = SimpleNamespace(id=1, immute_domain="cache", status=status, phase=phase)
    with patch(MODULE + ".Cluster.objects.filter", return_value=[cluster]), patch(
        MODULE + ".ClusterOperateRecord.get_cluster_records_map", return_value={1: records}
    ), patch.object(ExactShardRouter, "locate") as locate:
        result = query_key_shards(3, [{"domain": "cache", "keys": ["key"]}])
    locate.assert_not_called()
    assert result["failed_clusters"] == ["cache"]
