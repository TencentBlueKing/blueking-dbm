# -*- coding: utf-8 -*-
"""MongoDB 自愈替换：同反亲和组一次申请，并带上存活机器。"""

import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.utils import timezone

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType, MachineType
from backend.db_services.dbresource.apply_protocol import build_v2_apply_params
from backend.db_services.mongodb.autofix.enums import MongoAutofixConfirmResult, MongoAutofixStatus
from backend.db_services.mongodb.autofix.mongodb_autofix_ticket import (
    GROUP_WAIT_MINUTES,
    _core_is_untriaged,
    _core_needs_replace_slot,
    _merge_connected_shard_groups,
    _refresh_open_replace_ticket,
    applied_hosts_as_current,
    ensure_affinity_groups,
    survivor_current_hosts,
)
from backend.ticket.builders.mongodb.mongo_autofix import (
    MongoDBAutofixResourceParamBuilder,
    assign_applied_hosts,
    iter_replace_groups,
)
from backend.ticket.constants import TicketType


def _host(ip, spec_id=1, group="shard:9:s1", bk_host_id=None):
    return {
        "ip": ip,
        "spec_id": spec_id,
        "bk_host_id": bk_host_id or int(ip.split(".")[-1]),
        "affinity_group": group,
        "spec_config": {"id": spec_id},
        "labels": ["3"],
        "label_names": ["cyc"],
    }


class TestReplaceGroups:
    def test_same_group_and_spec_is_one_apply(self):
        hosts = [_host("127.0.0.2"), _host("127.0.0.1")]
        groups = list(iter_replace_groups(hosts))
        assert len(groups) == 1
        key, members = groups[0]
        assert key == "replace-1-shard:9:s1"
        assert [item["ip"] for item in members] == ["127.0.0.1", "127.0.0.2"]

    def test_different_shard_or_spec_splits(self):
        hosts = [
            _host("127.0.0.1", group="shard:9:s1"),
            _host("127.0.0.2", group="shard:9:s2"),
            _host("127.0.0.3", spec_id=8, group="shard:9:s1"),
        ]
        keys = [key for key, _ in iter_replace_groups(hosts)]
        assert len(keys) == 3

    def test_assign_applied_hosts_back_to_fault_ip(self):
        info = {
            "mongod_list": [_host("127.0.0.2"), _host("127.0.0.1")],
            "mongos_list": [],
            "replace-1-shard:9:s1": [{"ip": "127.0.0.11"}, {"ip": "127.0.0.12"}],
        }
        assign_applied_hosts(info)
        assert info["127.0.0.1"] == [{"ip": "127.0.0.11"}]
        assert info["127.0.0.2"] == [{"ip": "127.0.0.12"}]


class TestReplaceAffinitySpec:
    def _builder(self, info):
        builder = MongoDBAutofixResourceParamBuilder.__new__(MongoDBAutofixResourceParamBuilder)
        builder.ticket = SimpleNamespace(bk_biz_id=3, ticket_type=TicketType.MONGODB_AUTOFIX)
        builder.ticket_data = {"infos": [info]}
        return builder

    def test_keeps_exclude_zones_and_skips_short_include_list(self):
        """排除可用区要带到分组申请；集群只有 1 个可用区时不能写成包含列表，否则跨可用区会被拒单。"""
        hosts = [_host("127.0.0.1", bk_host_id=11), _host("127.0.0.2", bk_host_id=12)]
        info = {
            "cluster_ids": [9],
            "bk_biz_id": 3,
            "mongod_list": hosts,
            "mongos_list": [],
            "prior_current_hosts": [
                {"ip": "127.0.0.99", "bk_host_id": 99, "sub_zone": "sz", "sub_zone_id": "3", "rack_id": "7"},
                {
                    "ip": "127.0.0.98",
                    "bk_host_id": 98,
                    "bk_cloud_zone": "ap-shenzhen-2",
                    "sub_zone": "sz",
                    "sub_zone_id": "3",
                    "rack_id": "7",
                },
            ],
            "resource_spec": {
                "127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}},
                "127.0.0.2": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}},
            },
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            region="深圳",
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-3"],
            disaster_tolerance_level=AffinityEnum.CROSS_SUBZONE_STRONG,
            zone_list=[5, 6],
        )
        survivors = [
            {
                "ip": "127.0.0.8",
                "bk_host_id": 8,
                "bk_cloud_zone": "ap-shenzhen-2",
                "sub_zone": "a",
                "sub_zone_id": "1",
                "rack_id": "2",
            }
        ]
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=survivors,
        ):
            self._builder(info).patch_replace_affinity()
        spec = info["resource_spec"]["replace-1-shard:9:s1"]
        assert spec["count"] == 2
        assert spec["affinity"] == AffinityEnum.CROSS_SUBZONE_STRONG
        assert spec["tolerance"] == 0.33
        assert spec["location_spec"] == {
            "bk_cloud_region": "ap-shenzhen",
            "exclude_bk_cloud_zone_list": ["ap-shenzhen-1"],
        }
        assert "bk_cloud_zone_list" not in spec["location_spec"]
        assert "city" not in spec["location_spec"]
        assert [item["bk_host_id"] for item in spec["current_hosts"]] == [8, 98]
        built = build_v2_apply_params({"details": [{**spec, "group_mark": "replace-1-shard:9:s1"}]})
        assert built["details"][0]["location_spec"]["exclude_bk_cloud_zone_list"] == ["ap-shenzhen-1"]

    def test_includes_cloud_zones_only_when_count_is_enough(self):
        hosts = [_host("127.0.0.1", bk_host_id=11), _host("127.0.0.2", bk_host_id=12)]
        info = {
            "cluster_ids": [9],
            "mongod_list": hosts,
            "mongos_list": [],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}}},
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-2", "ap-shenzhen-3", "ap-shenzhen-4"],
            disaster_tolerance_level=AffinityEnum.CROSS_SUBZONE_STRONG,
        )
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=[],
        ):
            self._builder(info).patch_replace_affinity()
        location = info["resource_spec"]["replace-1-shard:9:s1"]["location_spec"]
        assert location["exclude_bk_cloud_zone_list"] == ["ap-shenzhen-1"]
        assert location["bk_cloud_zone_list"] == ["ap-shenzhen-2", "ap-shenzhen-3", "ap-shenzhen-4"]

    def test_three_node_one_fault_skips_short_include_list(self):
        """3 节点跨可用区坏 1 台时，集群只记了 1 个可用区就不能下发包含列表"""
        hosts = [_host("127.0.0.1", bk_host_id=11)]
        info = {
            "cluster_ids": [9],
            "mongod_list": hosts,
            "mongos_list": [],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}}},
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-3"],
            disaster_tolerance_level=AffinityEnum.CROSS_SUBZONE_STRONG,
        )
        survivors = [
            {"ip": "127.0.0.8", "bk_host_id": 8, "bk_cloud_zone": "ap-shenzhen-2"},
            {"ip": "127.0.0.9", "bk_host_id": 9, "bk_cloud_zone": "ap-shenzhen-4"},
        ]
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=survivors,
        ):
            self._builder(info).patch_replace_affinity()
        spec = info["resource_spec"]["replace-1-shard:9:s1"]
        assert spec["count"] == 1
        assert len(spec["current_hosts"]) == 2
        assert spec["location_spec"] == {
            "bk_cloud_region": "ap-shenzhen",
            "exclude_bk_cloud_zone_list": ["ap-shenzhen-1"],
        }
        assert "bk_cloud_zone_list" not in spec["location_spec"]
        built = build_v2_apply_params({"details": [{**spec, "group_mark": "replace-1-shard:9:s1"}]})
        assert "bk_cloud_zone_list" not in built["details"][0]["location_spec"]

    def test_drops_include_list_when_excluding_zone_makes_it_short(self):
        """包含列表必须先去掉排除区。去掉后不够跨 3 可用区时，只保留排除列表"""
        hosts = [_host("127.0.0.1", bk_host_id=11)]
        info = {
            "cluster_ids": [9],
            "mongod_list": hosts,
            "mongos_list": [],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}}},
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-1", "ap-shenzhen-2", "ap-shenzhen-3"],
            disaster_tolerance_level=AffinityEnum.CROSS_SUBZONE_STRONG,
        )
        survivors = [
            {"ip": "127.0.0.8", "bk_host_id": 8, "bk_cloud_zone": "ap-shenzhen-2"},
            {"ip": "127.0.0.9", "bk_host_id": 9, "bk_cloud_zone": "ap-shenzhen-3"},
        ]
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=survivors,
        ):
            self._builder(info).patch_replace_affinity()
        location = info["resource_spec"]["replace-1-shard:9:s1"]["location_spec"]
        assert location == {
            "bk_cloud_region": "ap-shenzhen",
            "exclude_bk_cloud_zone_list": ["ap-shenzhen-1"],
        }
        assert "bk_cloud_zone_list" not in location
        built = build_v2_apply_params(
            {"details": [{**info["resource_spec"]["replace-1-shard:9:s1"], "group_mark": "replace-1-shard:9:s1"}]}
        )
        assert "bk_cloud_zone_list" not in built["details"][0]["location_spec"]

    def test_include_and_exclude_zone_lists_do_not_overlap(self):
        """去掉排除区后仍够下限时，包含列表与排除列表不能有交集"""
        hosts = [_host("127.0.0.1", bk_host_id=11)]
        info = {
            "cluster_ids": [9],
            "mongod_list": hosts,
            "mongos_list": [],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}}},
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-1", "ap-shenzhen-2", "ap-shenzhen-3", "ap-shenzhen-4"],
            disaster_tolerance_level=AffinityEnum.CROSS_SUBZONE_STRONG,
        )
        survivors = [
            {"ip": "127.0.0.8", "bk_host_id": 8, "bk_cloud_zone": "ap-shenzhen-2"},
            {"ip": "127.0.0.9", "bk_host_id": 9, "bk_cloud_zone": "ap-shenzhen-3"},
        ]
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=survivors,
        ):
            self._builder(info).patch_replace_affinity()
        location = info["resource_spec"]["replace-1-shard:9:s1"]["location_spec"]
        assert location["bk_cloud_zone_list"] == ["ap-shenzhen-2", "ap-shenzhen-3", "ap-shenzhen-4"]
        assert location["exclude_bk_cloud_zone_list"] == ["ap-shenzhen-1"]
        assert set(location["bk_cloud_zone_list"]).isdisjoint(location["exclude_bk_cloud_zone_list"])

    def test_none_affinity_still_strips_excluded_zone_from_include_list(self):
        """NONE 没有最少可用区数，包含列表仍要去掉排除区"""
        hosts = [_host("127.0.0.1", bk_host_id=11)]
        info = {
            "cluster_ids": [9],
            "mongod_list": hosts,
            "mongos_list": [],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}}},
        }
        cluster = SimpleNamespace(
            id=9,
            bk_cloud_id=0,
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-1", "ap-shenzhen-2"],
            disaster_tolerance_level=AffinityEnum.NONE,
        )
        with patch(
            "backend.ticket.builders.mongodb.mongo_autofix.Cluster.objects.filter", return_value=[cluster]
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.survivor_current_hosts",
            return_value=[],
        ):
            self._builder(info).patch_replace_affinity()
        location = info["resource_spec"]["replace-1-shard:9:s1"]["location_spec"]
        assert location["bk_cloud_zone_list"] == ["ap-shenzhen-2"]
        assert location["exclude_bk_cloud_zone_list"] == ["ap-shenzhen-1"]
        assert set(location["bk_cloud_zone_list"]).isdisjoint(location["exclude_bk_cloud_zone_list"])

    def test_applied_hosts_keep_cloud_zone(self):
        inner = SimpleNamespace(
            details={
                "ticket_data": {
                    "infos": [
                        {
                            "mongod_list": [{"ip": "127.0.0.1"}],
                            "mongos_list": [],
                            "127.0.0.1": [
                                {
                                    "ip": "127.0.0.21",
                                    "bk_host_id": 21,
                                    "bk_cloud_zone": "ap-shenzhen-2",
                                    "sub_zone": "a",
                                    "sub_zone_id": 1,
                                    "rack_id": 2,
                                }
                            ],
                        }
                    ]
                }
            }
        )
        ticket = SimpleNamespace(flows=SimpleNamespace(filter=lambda **_kwargs: SimpleNamespace(first=lambda: inner)))
        hosts = applied_hosts_as_current(ticket)
        assert hosts == [
            {
                "ip": "127.0.0.21",
                "bk_host_id": 21,
                "sub_zone": "a",
                "sub_zone_id": "1",
                "rack_id": "2",
                "bk_cloud_zone": "ap-shenzhen-2",
            }
        ]


class TestRefreshOpenReplaceTicket:
    def test_merge_recomputes_resource_spec_from_final_hosts(self):
        """合单新增故障机后，排除可用区按合并后的机器重算，不复用旧列表"""
        info = {
            "cluster_ids": [9],
            "mongos_list": [],
            "mongod_list": [_host("127.0.0.1", bk_host_id=11)],
            "resource_spec": {"127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-9"]}}},
        }
        ticket = SimpleNamespace(
            details={"infos": [info]},
            save=lambda **_kwargs: None,
            flows=SimpleNamespace(filter=lambda **_kwargs: SimpleNamespace(first=lambda: None)),
        )
        rebuilt = {
            "127.0.0.1": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}},
            "127.0.0.2": {"location_spec": {"exclude_bk_cloud_zone_list": ["ap-shenzhen-1"]}},
        }
        with patch("backend.db_services.mongodb.autofix.mongodb_autofix_ticket.ensure_affinity_groups"), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.mongod_get_resource_spec",
            return_value=rebuilt,
        ) as mongod_spec, patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket._resource_flow",
            return_value=None,
        ):
            _refresh_open_replace_ticket(ticket, [], [_host("127.0.0.2", bk_host_id=12)])

        merged = ticket.details["infos"][0]
        assert [host["ip"] for host in merged["mongod_list"]] == ["127.0.0.1", "127.0.0.2"]
        assert merged["resource_spec"] == rebuilt
        mongod_spec.assert_called_once()
        assert [host["ip"] for host in mongod_spec.call_args[0][1]] == ["127.0.0.1", "127.0.0.2"]


class TestGroupSlot:
    def test_confirmed_replace_without_ticket_joins(self):
        core = SimpleNamespace(id=2, confirm_result=MongoAutofixConfirmResult.MACHINE_DEAD.value, ticket_id=-1)
        assert _core_needs_replace_slot(core, 1) is True

    def test_untriaged_pre_does_not_join_and_blocks_execute(self):
        core = SimpleNamespace(
            id=2,
            confirm_result="",
            ticket_id=-1,
            deal_status=MongoAutofixStatus.PRE_RUNNING.value,
            update_at=timezone.now(),
        )
        assert _core_needs_replace_slot(core, 1) is False
        assert _core_is_untriaged(core) is True

    def test_stale_untriaged_no_longer_blocks(self):
        core = SimpleNamespace(
            id=2,
            confirm_result="",
            ticket_id=-1,
            deal_status=MongoAutofixStatus.PRE_RUNNING.value,
            update_at=timezone.now() - datetime.timedelta(minutes=GROUP_WAIT_MINUTES + 1),
        )
        assert _core_is_untriaged(core) is False

    def test_current_core_always_occupies_a_slot(self):
        core = SimpleNamespace(id=1, confirm_result="", ticket_id=-1)
        assert _core_needs_replace_slot(core, 1) is True


class TestMultiShardAffinity:
    def test_intersecting_shard_hosts_share_one_group(self):
        merged = _merge_connected_shard_groups(
            [
                (1, frozenset({"s1", "s2"})),
                (2, frozenset({"s2", "s3"})),
                (3, frozenset({"s9"})),
            ]
        )
        assert merged[1] == frozenset({"s1", "s2", "s3"})
        assert merged[2] == frozenset({"s1", "s2", "s3"})
        assert merged[3] == frozenset({"s9"})

    def test_ensure_affinity_groups_merges_connected_hosts(self):
        cluster = SimpleNamespace(id=9, cluster_type=ClusterType.MongoShardedCluster.value)
        hosts = [
            {"ip": "127.0.0.1", "bk_host_id": 1, "machine_type": MachineType.MONGODB.value, "affinity_group": "old"},
            {"ip": "127.0.0.2", "bk_host_id": 2, "machine_type": MachineType.MONGODB.value},
            {"ip": "127.0.0.3", "bk_host_id": 3, "machine_type": MachineType.MONGODB.value},
        ]
        cluster_qs = SimpleNamespace(first=lambda: cluster)
        with patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.Cluster.objects.filter",
            return_value=cluster_qs,
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket._shard_names_by_host",
            return_value={
                1: frozenset({"s1", "s2"}),
                2: frozenset({"s2", "s3"}),
                3: frozenset({"s9"}),
            },
        ):
            ensure_affinity_groups(9, [], hosts)
        assert hosts[0]["affinity_group"] == "shard:9:s1,s2,s3"
        assert hosts[1]["affinity_group"] == "shard:9:s1,s2,s3"
        assert hosts[2]["affinity_group"] == "shard:9:s9"

    def test_survivor_current_hosts_only_covers_group_shards(self):
        cluster = SimpleNamespace(id=9)
        machines = {
            8: SimpleNamespace(
                ip="127.0.0.8",
                bk_host_id=8,
                bk_sub_zone="a",
                bk_sub_zone_id=1,
                bk_rack_id=2,
                bk_cloud_zone="ap-shenzhen-2",
                machine_type=MachineType.MONGODB.value,
            ),
            9: SimpleNamespace(
                ip="127.0.0.9",
                bk_host_id=9,
                bk_sub_zone="b",
                bk_sub_zone_id=2,
                bk_rack_id=3,
                bk_cloud_zone="ap-shenzhen-3",
                machine_type=MachineType.MONGODB.value,
            ),
            10: SimpleNamespace(
                ip="127.0.0.10",
                bk_host_id=10,
                bk_sub_zone="c",
                bk_sub_zone_id=3,
                bk_rack_id=4,
                bk_cloud_zone="ap-shenzhen-4",
                machine_type=MachineType.MONGODB.value,
            ),
        }
        insts = [
            SimpleNamespace(id=101, machine=machines[8]),
            SimpleNamespace(id=102, machine=machines[9]),
            SimpleNamespace(id=103, machine=machines[10]),
        ]
        storage_qs = SimpleNamespace(filter=lambda **_kwargs: insts)
        with patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.StorageInstance.objects.select_related",
            return_value=storage_qs,
        ), patch(
            "backend.db_services.mongodb.autofix.mongodb_autofix_ticket.MongoDBListRetrieveResource.query_storage_shard",
            return_value=(None, {101: "s1", 102: "s2", 103: "s9"}),
        ):
            survivors = survivor_current_hosts(cluster, "shard:9:s1,s2,s3", fault_host_ids={1, 2})
        assert sorted(item["bk_host_id"] for item in survivors) == [8, 9]
