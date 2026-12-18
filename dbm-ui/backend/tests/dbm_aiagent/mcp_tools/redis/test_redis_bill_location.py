# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from unittest.mock import MagicMock, patch

import pytest

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_services.dbresource.apply_protocol import validate_v2_apply_params
from backend.dbm_aiagent.mcp_tools.redis.impl import redis_bill_impl as bill_impl
from backend.dbm_aiagent.mcp_tools.redis.serializers.redis_bill import (
    SubmitBillRedisClusterApplyInputSerializer,
    SubmitBillRedisClusterNewApplyInputSerializer,
    SubmitBillRedisInsApplyInputSerializer,
)
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.base import set_cloud_zone_list
from backend.ticket.constants import TicketType

MODULE = "backend.dbm_aiagent.mcp_tools.redis.impl.redis_bill_impl"


def _make_machine(ip="1.1.1.1", spec_id=101, bk_cloud_region="ap-shanghai", bk_host_id=1, bk_cloud_id=0):
    machine = MagicMock()
    machine.ip = ip
    machine.spec_id = spec_id
    machine.bk_cloud_region = bk_cloud_region
    machine.bk_host_id = bk_host_id
    machine.bk_cloud_id = bk_cloud_id
    return machine


def _make_instance(machine):
    ins = MagicMock()
    ins.machine = machine
    ins.instance_role = "redis_master"
    return ins


def _make_spec(spec_id):
    spec = MagicMock()
    spec.spec_id = spec_id
    spec.capacity = 10
    spec.cpu = {"min": 2, "max": 2}
    spec.mem = {"min": 4, "max": 4}
    spec.qps = {}
    spec.spec_name = "spec-{}".format(spec_id)
    spec.storage_spec = []
    spec.spec_cluster_type = "Redis"
    spec.spec_machine_type = "proxy"
    return spec


def _make_cluster(
    cluster_type="PredixyRedisCluster",
    region="深圳",
    bk_cloud_region="ap-shanghai",
    cloud_zone_list=None,
    disaster_tolerance_level=AffinityEnum.NONE.value,
    proxy_instances=None,
    master_instances=None,
):
    cluster = MagicMock()
    cluster.id = 1
    cluster.bk_biz_id = 2005000002
    cluster.bk_cloud_id = 0
    cluster.name = "src-cluster"
    cluster.cluster_type = cluster_type
    cluster.region = region
    cluster.bk_cloud_region = bk_cloud_region
    cluster.cloud_zone_list = cloud_zone_list if cloud_zone_list is not None else []
    cluster.disaster_tolerance_level = disaster_tolerance_level
    cluster.major_version = "Redis-6.2.7"
    cluster.access_port = 50000

    default_machine_region = bk_cloud_region
    proxy_instances = proxy_instances or [
        _make_instance(_make_machine(spec_id=201, bk_cloud_region=default_machine_region))
    ]
    master_instances = master_instances or [
        _make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_cloud_region=default_machine_region, bk_host_id=2)),
        _make_instance(_make_machine(ip="3.3.3.3", spec_id=202, bk_cloud_region=default_machine_region, bk_host_id=3)),
        _make_instance(_make_machine(ip="4.4.4.4", spec_id=202, bk_cloud_region=default_machine_region, bk_host_id=4)),
    ]
    cluster.proxyinstance_set.select_related.return_value.all.return_value = proxy_instances
    cluster.storageinstance_set.select_related.return_value.filter.return_value = master_instances
    return cluster


def _run_with_ticket(mock_create_ticket):
    """执行并返回 Ticket.create_ticket 拿到的 details"""
    assert mock_create_ticket.call_count == 1
    return mock_create_ticket.call_args.kwargs["details"]


def _cluster_manager(cluster, exists=False):
    manager = MagicMock()
    manager.get.return_value = cluster
    manager.filter.return_value.exists.return_value = exists
    return manager


class TestCloudLocationHelpers:
    @pytest.mark.parametrize(
        "affinity,region,zones,expected_error_part",
        [
            (AffinityEnum.NONE.value, "", [], None),
            (AffinityEnum.NONE.value, "", ["ap-shanghai-1"], "云可用区"),
            (AffinityEnum.NONE.value, "default", ["ap-shanghai-1"], "云可用区"),
            (AffinityEnum.SAME_SUBZONE.value, "", [], "云地域"),
            (AffinityEnum.SAME_SUBZONE.value, "default", [], "云地域"),
            (AffinityEnum.SAME_SUBZONE.value, "ap-shanghai", [], None),
            (AffinityEnum.SAME_SUBZONE_CROSS_SWTICH.value, "", [], "云地域"),
            (AffinityEnum.CROS_SUBZONE.value, "ap-shanghai", ["ap-shanghai-1"], "至少指定"),
            (AffinityEnum.CROS_SUBZONE.value, "ap-shanghai", ["ap-shanghai-1", "ap-shanghai-2"], None),
            (AffinityEnum.CROSS_SUBZONE_STRONG.value, "ap-shanghai", ["ap-shanghai-1", "ap-shanghai-2"], "至少指定"),
            (
                AffinityEnum.CROSS_SUBZONE_STRONG.value,
                "ap-shanghai",
                ["ap-shanghai-1", "ap-shanghai-2", "ap-shanghai-3"],
                None,
            ),
            (AffinityEnum.CROSS_RACK.value, "ap-shanghai", ["ap-shanghai-1"], None),
        ],
    )
    def test_validate_cloud_location(self, affinity, region, zones, expected_error_part):
        error = bill_impl._validate_cloud_location(affinity, region, zones)
        if expected_error_part is None:
            assert error is None
        else:
            assert expected_error_part in error

    def test_normalize_cloud_location(self):
        region, zones = bill_impl._normalize_cloud_location(
            " ap-shanghai ", [" ap-shanghai-1 ", "", "ap-shanghai-1", None, "ap-shanghai-2"]
        )
        assert region == "ap-shanghai"
        assert zones == ["ap-shanghai-1", "ap-shanghai-2"]

    def test_normalize_cloud_location_empty(self):
        assert bill_impl._normalize_cloud_location(None, None) == ("", [])


class TestBuildClusterApplyDetails:
    @pytest.mark.parametrize("spec_id", [201, 202])
    @patch(f"{MODULE}.Spec")
    def test_write_cloud_location_and_legacy_city(self, mock_spec, spec_id):
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        details = bill_impl._build_redis_cluster_apply_details(
            bk_cloud_id=0,
            db_app_abbr="dba",
            city_code="深圳",
            disaster_tolerance_level=AffinityEnum.CROS_SUBZONE.value,
            cluster_type="PredixyRedisCluster",
            db_version="Redis-6.2.7",
            cluster_name="new-cluster",
            cluster_alias=None,
            proxy_pwd="pwd",
            port=50000,
            proxy_spec_id=201,
            proxy_count=2,
            backend_spec_id=202,
            group_num=3,
            shard_num=3,
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-1", "ap-shanghai-2"],
        )
        assert details["city_code"] == "深圳"
        assert details["bk_cloud_region"] == "ap-shanghai"
        assert details["bk_cloud_zone_list"] == ["ap-shanghai-1", "ap-shanghai-2"]
        expected_location = {
            "bk_cloud_region": "ap-shanghai",
            "bk_cloud_zone_list": ["ap-shanghai-1", "ap-shanghai-2"],
        }
        for role in ("proxy", "backend_group"):
            location_spec = details["resource_spec"][role]["location_spec"]
            assert location_spec == expected_location
            assert "city" not in location_spec
            assert "sub_zone_ids" not in location_spec

    @patch(f"{MODULE}.Spec")
    def test_empty_location_omits_cloud_fields(self, mock_spec):
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        details = bill_impl._build_redis_cluster_apply_details(
            bk_cloud_id=0,
            db_app_abbr="dba",
            city_code="",
            disaster_tolerance_level=AffinityEnum.NONE.value,
            cluster_type="PredixyRedisCluster",
            db_version="Redis-6.2.7",
            cluster_name="new-cluster",
            cluster_alias=None,
            proxy_pwd="pwd",
            port=50000,
            proxy_spec_id=201,
            proxy_count=2,
            backend_spec_id=202,
            group_num=3,
            shard_num=3,
        )
        assert details["bk_cloud_region"] == ""
        assert details["bk_cloud_zone_list"] == []
        assert details["resource_spec"]["proxy"]["location_spec"] == {}
        assert details["resource_spec"]["backend_group"]["location_spec"] == {}


@patch(f"{MODULE}.Ticket")
@patch(f"{MODULE}.DBPasswordHandler")
@patch(f"{MODULE}.AppCache")
@patch(f"{MODULE}.Spec")
@patch(f"{MODULE}.Cluster")
class TestRedisClusterApplyClone:
    def _call(self, mock_cluster_cls, cluster, **kwargs):
        mock_cluster_cls.objects = _cluster_manager(cluster)
        request = MagicMock()
        request.user.username = "admin"
        return bill_impl.redis_cluster_apply(
            request,
            bk_biz_id=2005000002,
            cluster_domain="cache.src.dba.db",
            new_cluster_name="new-cluster",
            **kwargs,
        )

    def test_inherit_source_cloud_location(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=1, url="http://x")
        cluster = _make_cluster(bk_cloud_region="ap-guangzhou", cloud_zone_list=["ap-guangzhou-3"])

        result = self._call(mock_cluster_cls, cluster)
        assert result == {"bill_id": 1, "bill_url": "http://x"}
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-guangzhou"
        assert details["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
        assert details["city_code"] == "深圳"
        for role in ("proxy", "backend_group"):
            assert details["resource_spec"][role]["location_spec"] == {
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_zone_list": ["ap-guangzhou-3"],
            }

    def test_old_cluster_fallback_region_from_machine(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket
    ):
        mock_app.get_app_attr.return_value = "dba"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=1, url="http://x")
        cluster = _make_cluster(
            bk_cloud_region="",
            cloud_zone_list=[],
            proxy_instances=[_make_instance(_make_machine(spec_id=201, bk_cloud_region=""))],
            master_instances=[
                _make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_cloud_region="ap-chengdu", bk_host_id=2)),
                _make_instance(_make_machine(ip="3.3.3.3", spec_id=202, bk_cloud_region="", bk_host_id=3)),
                _make_instance(_make_machine(ip="4.4.4.4", spec_id=202, bk_cloud_region="", bk_host_id=4)),
            ],
        )

        self._call(mock_cluster_cls, cluster)
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-chengdu"
        assert details["bk_cloud_zone_list"] == []
        assert details["resource_spec"]["backend_group"]["location_spec"] == {"bk_cloud_region": "ap-chengdu"}

    def test_override_cloud_location(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=1, url="http://x")
        cluster = _make_cluster(bk_cloud_region="ap-guangzhou", cloud_zone_list=["ap-guangzhou-3"])

        self._call(
            mock_cluster_cls,
            cluster,
            bk_cloud_region="ap-beijing",
            cloud_zone_list=["ap-beijing-1", "ap-beijing-2"],
        )
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-beijing"
        assert details["bk_cloud_zone_list"] == ["ap-beijing-1", "ap-beijing-2"]
        # 云地域覆盖后，旧口径城市留空由元数据层按实际部署机器回填
        assert details["city_code"] == ""
        assert details["resource_spec"]["proxy"]["location_spec"] == {
            "bk_cloud_region": "ap-beijing",
            "bk_cloud_zone_list": ["ap-beijing-1", "ap-beijing-2"],
        }

    def test_override_empty_zones_clears_zones(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=1, url="http://x")
        cluster = _make_cluster(bk_cloud_region="ap-guangzhou", cloud_zone_list=["ap-guangzhou-3"])

        self._call(mock_cluster_cls, cluster, cloud_zone_list=[])
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_zone_list"] == []
        assert details["resource_spec"]["backend_group"]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}

    def test_zones_without_region_rejected(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        cluster = _make_cluster(bk_cloud_region="", cloud_zone_list=[])

        result = self._call(mock_cluster_cls, cluster, cloud_zone_list=["ap-shanghai-1"])
        assert "云可用区" in result["error"]
        mock_ticket.create_ticket.assert_not_called()


@patch(f"{MODULE}.Ticket")
@patch(f"{MODULE}.DBPasswordHandler")
@patch(f"{MODULE}.AppCache")
@patch(f"{MODULE}.Spec")
@patch(f"{MODULE}.Cluster")
class TestRedisClusterNewApply:
    def _call(self, mock_cluster_cls, **kwargs):
        mock_cluster_cls.objects = _cluster_manager(None, exists=False)
        request = MagicMock()
        request.user.username = "admin"
        params = {
            "bk_biz_id": 2005000002,
            "cluster_name": "new-cluster",
            "cluster_type": "PredixyRedisCluster",
            "db_version": "Tendisplus-2.7.6",
            "proxy_spec_id": 201,
            "proxy_count": 2,
            "backend_spec_id": 202,
            "group_num": 3,
            "shard_num": 3,
        }
        params.update(kwargs)
        return bill_impl.redis_cluster_new_apply(request, **params)

    def test_new_apply_passes_cloud_location(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        mock_pwd.get_random_password.return_value = "pwd"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=2, url="http://y")

        result = self._call(
            mock_cluster_cls,
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-1", "ap-shanghai-2", "ap-shanghai-3"],
            disaster_tolerance_level=AffinityEnum.CROS_SUBZONE.value,
        )
        assert result == {"bill_id": 2, "bill_url": "http://y"}
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-shanghai"
        assert details["bk_cloud_zone_list"] == ["ap-shanghai-1", "ap-shanghai-2", "ap-shanghai-3"]
        for role in ("proxy", "backend_group"):
            assert details["resource_spec"][role]["location_spec"] == {
                "bk_cloud_region": "ap-shanghai",
                "bk_cloud_zone_list": ["ap-shanghai-1", "ap-shanghai-2", "ap-shanghai-3"],
            }

    def test_new_apply_without_cloud_location(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        mock_pwd.get_random_password.return_value = "pwd"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=2, url="http://y")

        self._call(mock_cluster_cls)
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == ""
        assert details["bk_cloud_zone_list"] == []
        assert details["resource_spec"]["backend_group"]["location_spec"] == {}

    def test_new_apply_zones_without_region_rejected(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket
    ):
        mock_app.get_app_attr.return_value = "dba"
        result = self._call(mock_cluster_cls, cloud_zone_list=["ap-shanghai-1"])
        assert "云可用区" in result["error"]
        mock_ticket.create_ticket.assert_not_called()

    def test_new_apply_same_subzone_requires_region(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket
    ):
        mock_app.get_app_attr.return_value = "dba"
        result = self._call(mock_cluster_cls, disaster_tolerance_level=AffinityEnum.SAME_SUBZONE.value)
        assert "云地域" in result["error"]
        mock_ticket.create_ticket.assert_not_called()

    def test_new_apply_cross_zone_min_zone_count(self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket):
        mock_app.get_app_attr.return_value = "dba"
        result = self._call(
            mock_cluster_cls,
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-1"],
            disaster_tolerance_level=AffinityEnum.CROS_SUBZONE.value,
        )
        assert "至少指定" in result["error"]
        mock_ticket.create_ticket.assert_not_called()


@patch(f"{MODULE}._get_redis_databases", return_value=16)
@patch(f"{MODULE}.Ticket")
@patch(f"{MODULE}.DBPasswordHandler")
@patch(f"{MODULE}.AppCache")
@patch(f"{MODULE}.Spec")
@patch(f"{MODULE}.Cluster")
class TestRedisInsApply:
    def _call(self, mock_cluster_cls, cluster, **kwargs):
        mock_cluster_cls.objects = _cluster_manager(cluster)
        request = MagicMock()
        request.user.username = "admin"
        params = {
            "bk_biz_id": 2005000002,
            "cluster_domain": "ins.src.dba.db",
            "new_cluster_name": "new-ins",
        }
        params.update(kwargs)
        return bill_impl.redis_ins_apply(request, **params)

    def test_resource_pool_inherits_source_cloud_location(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket, mock_databases
    ):
        mock_app.get_app_attr.return_value = "dba"
        mock_pwd.get_random_password.return_value = "pwd"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=3, url="http://z")
        cluster = _make_cluster(
            cluster_type="RedisInstance",
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-2"],
            master_instances=[_make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_host_id=2))],
        )

        result = self._call(mock_cluster_cls, cluster, spec_id=202)
        assert result == {"bill_id": 3, "bill_url": "http://z"}
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-shanghai"
        assert details["bk_cloud_zone_list"] == ["ap-shanghai-2"]
        assert details["city_code"] == "深圳"
        assert details["ip_source"] == "resource_pool"
        assert details["resource_spec"]["backend_group"]["location_spec"] == {
            "bk_cloud_region": "ap-shanghai",
            "bk_cloud_zone_list": ["ap-shanghai-2"],
        }

    def test_resource_pool_override_cloud_location(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket, mock_databases
    ):
        mock_app.get_app_attr.return_value = "dba"
        mock_pwd.get_random_password.return_value = "pwd"
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        mock_ticket.create_ticket.return_value = MagicMock(pk=3, url="http://z")
        cluster = _make_cluster(
            cluster_type="RedisInstance",
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-2"],
            master_instances=[_make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_host_id=2))],
        )

        self._call(
            mock_cluster_cls,
            cluster,
            spec_id=202,
            bk_cloud_region="ap-guangzhou",
            cloud_zone_list=[],
        )
        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["bk_cloud_region"] == "ap-guangzhou"
        assert details["bk_cloud_zone_list"] == []
        assert details["city_code"] == ""
        assert details["resource_spec"]["backend_group"]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}

    def test_resource_pool_zones_without_region_rejected(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket, mock_databases
    ):
        mock_app.get_app_attr.return_value = "dba"
        cluster = _make_cluster(
            cluster_type="RedisInstance",
            bk_cloud_region="",
            cloud_zone_list=[],
            master_instances=[
                _make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_cloud_region="", bk_host_id=2))
            ],
        )

        result = self._call(mock_cluster_cls, cluster, spec_id=202, cloud_zone_list=["ap-shanghai-1"])
        assert "云可用区" in result["error"]
        mock_ticket.create_ticket.assert_not_called()

    def test_append_uses_source_cloud_location(
        self, mock_cluster_cls, mock_spec, mock_app, mock_pwd, mock_ticket, mock_databases
    ):
        mock_app.get_app_attr.return_value = "dba"
        mock_pwd.get_random_password.return_value = "pwd"
        mock_ticket.create_ticket.return_value = MagicMock(pk=3, url="http://z")
        master_ins = _make_instance(_make_machine(ip="2.2.2.2", spec_id=202, bk_host_id=2))
        slave_ins = _make_instance(_make_machine(ip="5.5.5.5", spec_id=202, bk_host_id=5))
        cluster = _make_cluster(
            cluster_type="RedisInstance",
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-2"],
            master_instances=[master_ins],
        )

        with patch(f"{MODULE}.StorageInstanceTuple") as mock_tuple:
            mock_tuple.objects.select_related.return_value.filter.return_value.first.return_value = MagicMock(
                receiver=slave_ins
            )
            self._call(mock_cluster_cls, cluster, master_ip="2.2.2.2")

        details = _run_with_ticket(mock_ticket.create_ticket)
        assert details["append_apply"] is True
        assert details["ip_source"] == "manual_input"
        assert details["bk_cloud_region"] == "ap-shanghai"
        assert details["bk_cloud_zone_list"] == ["ap-shanghai-2"]
        assert "resource_spec" not in details
        backend_group = details["infos"][0]["backend_group"]
        assert backend_group["master"]["ip"] == "2.2.2.2"
        assert backend_group["slave"]["ip"] == "5.5.5.5"


class TestDetailsCompatibleWithResourceApplyV2:
    @patch(f"{MODULE}.Spec")
    def test_cluster_apply_details_v2_compatible(self, mock_spec):
        """MCP 拼出的 location_spec 能被 V2 协议接受，flow 也能从中取到云可用区"""
        mock_spec.objects.get.side_effect = lambda spec_id: _make_spec(spec_id)
        details = bill_impl._build_redis_cluster_apply_details(
            bk_cloud_id=0,
            db_app_abbr="dba",
            city_code="上海",
            disaster_tolerance_level=AffinityEnum.CROS_SUBZONE.value,
            cluster_type=ClusterType.TendisPredixyRedisCluster.value,
            db_version="Tendisplus-2.7.6",
            cluster_name="new-cluster",
            cluster_alias=None,
            proxy_pwd="pwd",
            port=50000,
            proxy_spec_id=201,
            proxy_count=2,
            backend_spec_id=202,
            group_num=3,
            shard_num=3,
            bk_cloud_region="ap-shanghai",
            cloud_zone_list=["ap-shanghai-1", "ap-shanghai-2"],
        )
        details["ip_source"] = "resource_pool"

        with patch.object(
            BuilderFactory,
            "ticket_type__resource_apply_v2",
            {TicketType.REDIS_CLUSTER_APPLY, TicketType.REDIS_INS_APPLY},
        ):
            set_cloud_zone_list(details, ticket_type=TicketType.REDIS_CLUSTER_APPLY)

        assert details["bk_cloud_zone_list"] == ["ap-shanghai-1", "ap-shanghai-2"]
        assert details["zone_list"] == []

        params = {
            "details": [
                {
                    "group_mark": role,
                    "count": details["resource_spec"][role]["count"],
                    "affinity": details["resource_spec"][role]["affinity"],
                    "location_spec": details["resource_spec"][role]["location_spec"],
                }
                for role in ("proxy", "backend_group")
            ]
        }
        validate_v2_apply_params(params)

    def test_redis_apply_tickets_registered_as_v2(self):
        """Redis 集群部署、主从部署单据已注册走资源池 V2"""
        for ticket_type in [TicketType.REDIS_CLUSTER_APPLY, TicketType.REDIS_INS_APPLY]:
            assert BuilderFactory.need_resource_apply_v2(ticket_type) is True


class TestSerializers:
    def test_cluster_apply_location_defaults(self):
        slz = SubmitBillRedisClusterApplyInputSerializer(
            data={"bk_biz_id": 1, "cluster_domain": "cache.a.dba.db", "new_cluster_name": "b"}
        )
        slz.is_valid(raise_exception=True)
        assert slz.validated_data.get("bk_cloud_region") is None
        assert slz.validated_data.get("cloud_zone_list") is None

    def test_cluster_apply_location_override(self):
        slz = SubmitBillRedisClusterApplyInputSerializer(
            data={
                "bk_biz_id": 1,
                "cluster_domain": "cache.a.dba.db",
                "new_cluster_name": "b",
                "bk_cloud_region": "ap-shanghai",
                "cloud_zone_list": ["ap-shanghai-1", "ap-shanghai-2"],
            }
        )
        slz.is_valid(raise_exception=True)
        assert slz.validated_data["bk_cloud_region"] == "ap-shanghai"
        assert slz.validated_data["cloud_zone_list"] == ["ap-shanghai-1", "ap-shanghai-2"]

    def test_cluster_apply_empty_zone_list_preserved(self):
        slz = SubmitBillRedisClusterApplyInputSerializer(
            data={"bk_biz_id": 1, "cluster_domain": "cache.a.dba.db", "new_cluster_name": "b", "cloud_zone_list": []}
        )
        slz.is_valid(raise_exception=True)
        assert slz.validated_data["cloud_zone_list"] == []

    def test_cluster_new_apply_location_fields(self):
        base = {
            "bk_biz_id": 1,
            "cluster_name": "b",
            "cluster_type": "PredixyRedisCluster",
            "db_version": "Tendisplus-2.7.6",
            "proxy_spec_id": 1,
            "proxy_count": 2,
            "backend_spec_id": 2,
            "group_num": 3,
            "shard_num": 3,
        }
        slz = SubmitBillRedisClusterNewApplyInputSerializer(data=base)
        slz.is_valid(raise_exception=True)
        assert slz.validated_data["bk_cloud_region"] == ""
        assert slz.validated_data.get("cloud_zone_list") is None

        slz = SubmitBillRedisClusterNewApplyInputSerializer(
            data={**base, "bk_cloud_region": "ap-shanghai", "cloud_zone_list": ["ap-shanghai-1", "ap-shanghai-2"]}
        )
        slz.is_valid(raise_exception=True)
        assert slz.validated_data["bk_cloud_region"] == "ap-shanghai"
        assert slz.validated_data["cloud_zone_list"] == ["ap-shanghai-1", "ap-shanghai-2"]

    def test_ins_apply_location_fields(self):
        base = {
            "bk_biz_id": 1,
            "cluster_domain": "ins.a.dba.db",
            "new_cluster_name": "b",
            "spec_id": 2,
        }
        slz = SubmitBillRedisInsApplyInputSerializer(data=base)
        slz.is_valid(raise_exception=True)
        assert slz.validated_data.get("bk_cloud_region") is None
        assert slz.validated_data.get("cloud_zone_list") is None

        slz = SubmitBillRedisInsApplyInputSerializer(
            data={**base, "bk_cloud_region": "ap-shanghai", "cloud_zone_list": []}
        )
        slz.is_valid(raise_exception=True)
        assert slz.validated_data["bk_cloud_region"] == "ap-shanghai"
        assert slz.validated_data["cloud_zone_list"] == []
