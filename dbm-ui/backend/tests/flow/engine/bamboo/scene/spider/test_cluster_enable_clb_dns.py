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
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType
from backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow import MySQLHAEnableFlow
from backend.flow.engine.bamboo.scene.spider.spider_cluster_enable import SpiderClusterEnableFlow
from backend.flow.utils.dns_manage import DnsManage, get_clb_dns_target


def _make_qs(items):
    qs = MagicMock()
    qs.__iter__.side_effect = lambda: iter(items)
    qs.all.return_value = items
    qs.first.return_value = items[0] if items else None
    qs.select_related.return_value = qs
    qs.exists.return_value = bool(items)
    return qs


def _make_proxy(ip, port):
    return SimpleNamespace(machine=SimpleNamespace(ip=ip), port=port)


def _make_clb_entry(clb_ip, clb_port, proxies=None):
    detail = SimpleNamespace(clb_ip=clb_ip, clb_port=clb_port)
    return SimpleNamespace(
        cluster_entry_type=ClusterEntryType.CLB.value,
        entry=clb_ip,
        clbentrydetail_set=_make_qs([detail]),
        proxyinstance_set=_make_qs(proxies or []),
    )


def test_delete_domain_only_slave_includes_clbdns():
    cluster = SimpleNamespace(id=1)
    entries = [
        SimpleNamespace(entry="spider.dr.test.db"),
        SimpleNamespace(entry="clb.spider.dr.test.db"),
    ]
    with (
        patch("backend.flow.utils.dns_manage.Cluster.objects.get", return_value=cluster),
        patch("backend.flow.utils.dns_manage.ClusterEntry.objects.filter", return_value=_make_qs(entries)) as flt,
        patch("backend.flow.utils.dns_manage.DnsApi.delete_domain", return_value={"code": 0}) as del_api,
    ):
        assert DnsManage(bk_biz_id=10, bk_cloud_id=0).delete_domain(cluster_id=1, is_only_delete_slave_domain=True)

    flt.assert_called_once_with(
        cluster=cluster,
        cluster_entry_type__in=[ClusterEntryType.DNS, ClusterEntryType.CLBDNS],
        role=ClusterEntryRole.SLAVE_ENTRY.value,
    )
    deleted_domains = [call.args[0]["domains"][0]["domain_name"] for call in del_api.call_args_list]
    assert deleted_domains == ["spider.dr.test.db.", "clb.spider.dr.test.db."]


def test_spider_enable_resolves_dns_and_clbdns_targets():
    cluster = SimpleNamespace(id=1, bk_cloud_id=0, name="spider-test")
    master_proxies = [_make_proxy("127.0.0.1", 25000), _make_proxy("127.0.0.2", 25000)]
    slave_proxies = [_make_proxy("127.0.0.3", 26000)]
    master_clb = _make_clb_entry("127.0.0.11", 25000, master_proxies)
    slave_clb = _make_clb_entry("127.0.0.12", 26000, slave_proxies)

    master_entries = [
        # 主域名已绑定 CLB，应恢复为 clb_ip#clb_port
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.DNS.value,
            entry="spider.master.db",
            forward_to=master_clb,
            proxyinstance_set=_make_qs(master_proxies),
        ),
        # CLBDNS，应恢复为 clb_ip#clb_port
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.CLBDNS.value,
            entry="clb.spider.master.db",
            forward_to=master_clb,
            proxyinstance_set=_make_qs([]),
        ),
    ]
    slave_entries = [
        # 普通从 DNS，应恢复为 spider_slave ip#port
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.DNS.value,
            entry="spider.slave.db",
            forward_to=None,
            proxyinstance_set=_make_qs(slave_proxies),
        ),
        # 从 CLBDNS，应恢复为 slave clb_ip#clb_port
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.CLBDNS.value,
            entry="clb.spider.slave.db",
            forward_to=slave_clb,
            proxyinstance_set=_make_qs([]),
        ),
    ]

    def fake_filter(**kwargs):
        assert kwargs["cluster_entry_type__in"] == [ClusterEntryType.DNS.value, ClusterEntryType.CLBDNS.value]
        if kwargs["role"] == ClusterEntryRole.MASTER_ENTRY.value:
            return _make_qs(master_entries)
        return _make_qs(slave_entries)

    flow = SpiderClusterEnableFlow(
        root_id="root-1",
        data={
            "bk_biz_id": 10,
            "cluster_ids": [1],
            "is_only_add_slave_domain": False,
            "is_only_delete_slave_domain": False,
        },
    )
    with (
        patch(
            "backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.Cluster.objects.get", return_value=cluster
        ),
        patch(
            "backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.ClusterEntry.objects.filter",
            side_effect=fake_filter,
        ),
    ):
        info = flow._SpiderClusterEnableFlow__get_tendb_cluster_info(cluster_id=1, is_only_add_slave_domain=False)

    assert info["master_dns_entries"] == [
        {"domain": "spider.master.db", "port": 25000, "ips": ["127.0.0.11"]},
        {"domain": "clb.spider.master.db", "port": 25000, "ips": ["127.0.0.11"]},
    ]
    assert info["slave_dns_entries"] == [
        {"domain": "spider.slave.db", "port": 26000, "ips": ["127.0.0.3"]},
        {"domain": "clb.spider.slave.db", "port": 26000, "ips": ["127.0.0.12"]},
    ]


def test_spider_enable_only_slave_filters_slave_clb():
    cluster = SimpleNamespace(id=1, bk_cloud_id=0, name="spider-test")
    slave_proxies = [_make_proxy("127.0.0.3", 26000)]
    slave_clb = _make_clb_entry("127.0.0.12", 26000, slave_proxies)

    clb_filter_calls = []

    def fake_filter(**kwargs):
        if kwargs.get("cluster_entry_type") == ClusterEntryType.CLB:
            clb_filter_calls.append(kwargs)
            return _make_qs([slave_clb])
        return _make_qs([])

    flow = SpiderClusterEnableFlow(
        root_id="root-2",
        data={
            "bk_biz_id": 10,
            "cluster_ids": [1],
            "is_only_add_slave_domain": True,
            "is_only_delete_slave_domain": False,
        },
    )
    with (
        patch(
            "backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.Cluster.objects.get", return_value=cluster
        ),
        patch(
            "backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.ClusterEntry.objects.filter",
            side_effect=fake_filter,
        ),
        patch("backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.Builder") as builder_cls,
        patch("backend.flow.engine.bamboo.scene.spider.spider_cluster_enable.SubBuilder"),
    ):
        flow.enable_spider_cluster_flow()
        assert builder_cls.return_value.run_pipeline.called

    assert clb_filter_calls == [
        {
            "cluster__id": 1,
            "cluster_entry_type": ClusterEntryType.CLB,
            "role": ClusterEntryRole.SLAVE_ENTRY.value,
        }
    ]


def test_mysql_ha_enable_resolves_dns_and_clbdns_targets():
    cluster = SimpleNamespace(id=1, bk_cloud_id=0, name="ha-test")
    proxies = [_make_proxy("127.0.0.4", 10000), _make_proxy("127.0.0.5", 10000)]
    clb_entry = _make_clb_entry("127.0.0.19", 10000, proxies)
    master_entries = [
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.DNS.value,
            entry="ha.master.db",
            forward_to=None,
        ),
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.DNS.value,
            entry="ha.bound.db",
            forward_to=clb_entry,
        ),
        SimpleNamespace(
            cluster_entry_type=ClusterEntryType.CLBDNS.value,
            entry="clb.ha.master.db",
            forward_to=clb_entry,
        ),
    ]

    with (
        patch("backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow.Cluster.objects.get", return_value=cluster),
        patch(
            "backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow.ProxyInstance.objects.filter",
            return_value=_make_qs(proxies),
        ),
        patch(
            "backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow.StorageInstance.objects.filter",
            return_value=_make_qs([]),
        ),
        patch(
            "backend.flow.engine.bamboo.scene.mysql.mysql_ha_enable_flow.ClusterEntry.objects.filter",
            return_value=_make_qs(master_entries),
        ),
    ):
        info = MySQLHAEnableFlow._MySQLHAEnableFlow__get_ha_cluster_info(cluster_id=1)

    assert info["proxy_dns_entries"] == [
        {"domain": "ha.master.db", "port": 10000, "ips": ["127.0.0.4", "127.0.0.5"]},
        {"domain": "ha.bound.db", "port": 10000, "ips": ["127.0.0.19"]},
        {"domain": "clb.ha.master.db", "port": 10000, "ips": ["127.0.0.19"]},
    ]


def test_get_clb_dns_target_falls_back_when_clb_port_is_zero():
    proxies = [_make_proxy("127.0.0.1", 25000)]
    clb_entry = _make_clb_entry("127.0.0.15", 0, proxies)
    clb_dns = SimpleNamespace(
        cluster_entry_type=ClusterEntryType.CLBDNS.value,
        entry="clb.legacy.db",
        forward_to=clb_entry,
    )

    assert get_clb_dns_target(clb_dns) == {"domain": "clb.legacy.db", "port": 25000, "ips": ["127.0.0.15"]}
    assert get_clb_dns_target(clb_dns, fallback_port=10000) == {
        "domain": "clb.legacy.db",
        "port": 10000,
        "ips": ["127.0.0.15"],
    }
