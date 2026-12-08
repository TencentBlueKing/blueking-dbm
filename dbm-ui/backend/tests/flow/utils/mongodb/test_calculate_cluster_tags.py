# -*- coding: utf-8 -*-
"""部署计算要把前端传入的集群标签带到 flow payload。"""

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums.cluster_type import ClusterType
from backend.flow.utils.mongodb.calculate_cluster import calculate_cluster, replicase_calc


def _machine():
    return {
        "ip": "127.0.0.1",
        "bk_cloud_id": 0,
        "bk_mem": 8192,
        "storage_device": {"/data1": {"size": 100}},
    }


def _replicaset_payload(replica_sets, tags=None):
    payload = {
        "spec_id": 1,
        "infos": [
            {
                "resource_spec": {"spec_config": {"id": 1}},
                "mongo_machine_set": [_machine()],
            }
        ],
        "node_replica_count": len(replica_sets),
        "node_count": 1,
        "start_port": 27001,
        "oplog_percent": 10,
        "disaster_tolerance_level": AffinityEnum.NONE,
        "replica_sets": replica_sets,
    }
    if tags is not None:
        payload["tags"] = tags
    return payload


def test_replicase_calc_keeps_per_set_tags():
    payload = _replicaset_payload(
        [
            {"set_id": "rs1", "name": "one", "tags": [{"env": "test"}]},
            {"set_id": "rs2", "name": "two"},
        ]
    )
    result = replicase_calc(payload, {}, "app", ["m1"])

    assert result["sets"][0]["tags"] == [{"env": "test"}]
    assert result["sets"][1]["tags"] == []


def test_replicase_calc_falls_back_to_ticket_tags():
    payload = _replicaset_payload([{"set_id": "rs1", "name": "one"}], tags=[{"team": "db"}])
    result = replicase_calc(payload, {}, "app", ["m1"])

    assert result["sets"][0]["tags"] == [{"team": "db"}]


def test_calculate_cluster_keeps_sharded_ticket_tags(monkeypatch):
    payload = {
        "uid": 1,
        "created_by": "tester",
        "bk_biz_id": 3,
        "ticket_type": "MONGODB_SHARD_APPLY",
        "cluster_type": ClusterType.MongoShardedCluster.value,
        "city_code": "sz",
        "bk_app_abbr": "app",
        "disaster_tolerance_level": AffinityEnum.NONE,
        "db_version": "6.0.4",
        "tags": [{"env": "prod"}],
    }

    def _keep(payload, payload_clusters, app):
        return payload_clusters

    monkeypatch.setattr("backend.flow.utils.mongodb.calculate_cluster.cluster_calc", _keep)

    result = calculate_cluster(payload)

    assert result["tags"] == [{"env": "prod"}]
