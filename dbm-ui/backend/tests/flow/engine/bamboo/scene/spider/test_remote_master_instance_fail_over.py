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

import pytest

from backend.db_meta.api.cluster.tendbcluster.handler import TenDBClusterClusterHandler
from backend.db_meta.enums import InstanceInnerRole, InstanceRole, InstanceStatus
from backend.db_meta.exceptions import DBMetaException
from backend.flow.engine.bamboo.scene.spider.remote_master_instance_fail_over import RemoteMasterInstanceFailOverFlow
from backend.flow.plugins.components.collections.spider.check_same_host_unswitched import (
    CheckSameHostUnswitchedService,
)
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload

HANDLER_MOD = "backend.db_meta.api.cluster.tendbcluster.handler"
CHECK_MOD = "backend.flow.plugins.components.collections.spider.check_same_host_unswitched"


class FakeData:
    def __init__(self, inputs):
        self.inputs = inputs
        self.outputs = SimpleNamespace()

    def get_one_of_inputs(self, key):
        return self.inputs.get(key)


def _inst(inst_id, ip, port):
    return SimpleNamespace(
        id=inst_id,
        port=port,
        machine=SimpleNamespace(ip=ip),
        ip_port=f"{ip}:{port}",
        instance_role=None,
        instance_inner_role=None,
        status=InstanceStatus.RUNNING,
        save=MagicMock(),
    )


def _tuple_obj(ejector, receiver, shard_id=0):
    return SimpleNamespace(
        ejector=ejector,
        receiver=receiver,
        tendbclusterstorageset=SimpleNamespace(shard_id=shard_id),
        save=MagicMock(),
    )


class TestGetInstanceSwitchPairs:
    def test_missing_master_port_raises(self):
        cluster = SimpleNamespace(immute_domain="test.db")
        with pytest.raises(DBMetaException):
            TenDBClusterClusterHandler.get_instance_switch_pairs(
                cluster, [{"master": {"ip": "1.1.1.1"}, "slave": {"ip": "2.2.2.2"}}]
            )

    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    def test_resolves_and_deduplicates_pairs(self, mock_tuple_objs):
        m1, s1 = _inst(1, "1.1.1.1", 20000), _inst(2, "2.2.2.2", 20000)
        mock_tuple_objs.select_related.return_value.filter.return_value.first.return_value = _tuple_obj(
            m1, s1, shard_id=3
        )
        cluster = SimpleNamespace(immute_domain="test.db")
        tuples = [
            {"master": {"ip": "1.1.1.1", "port": 20000}, "slave": {"ip": "2.2.2.2"}},
            {"master": {"ip": "1.1.1.1", "port": 20000}, "slave": {"ip": "2.2.2.2"}},
        ]

        pairs = TenDBClusterClusterHandler.get_instance_switch_pairs(cluster, tuples)
        assert pairs == [
            {
                "shard_id": 3,
                "master": {"id": 1, "ip": "1.1.1.1", "port": 20000},
                "slave": {"id": 2, "ip": "2.2.2.2", "port": 20000},
            }
        ]

    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    def test_slave_ip_mismatch_raises(self, mock_tuple_objs):
        m1, s1 = _inst(1, "1.1.1.1", 20000), _inst(2, "3.3.3.3", 20000)
        mock_tuple_objs.select_related.return_value.filter.return_value.first.return_value = _tuple_obj(m1, s1)
        cluster = SimpleNamespace(immute_domain="test.db")

        with pytest.raises(DBMetaException, match="3.3.3.3:20000"):
            TenDBClusterClusterHandler.get_instance_switch_pairs(
                cluster, [{"master": {"ip": "1.1.1.1", "port": 20000}, "slave": {"ip": "2.2.2.2"}}]
            )

    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    def test_already_slave_raises_clear_error(self, mock_tuple_objs):
        mock_tuple_objs.select_related.return_value.filter.return_value.first.return_value = None
        mock_tuple_objs.filter.return_value.exists.return_value = True
        cluster = SimpleNamespace(immute_domain="test.db")

        with pytest.raises(DBMetaException, match="当前已是从库"):
            TenDBClusterClusterHandler.get_instance_switch_pairs(
                cluster, [{"master": {"ip": "1.1.1.1", "port": 20000}, "slave": {"ip": "2.2.2.2"}}]
            )

    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    def test_no_relation_raises(self, mock_tuple_objs):
        mock_tuple_objs.select_related.return_value.filter.return_value.first.return_value = None
        mock_tuple_objs.filter.return_value.exists.return_value = False
        cluster = SimpleNamespace(immute_domain="test.db")

        with pytest.raises(DBMetaException, match="不存在主从关系"):
            TenDBClusterClusterHandler.get_instance_switch_pairs(
                cluster, [{"master": {"ip": "1.1.1.1", "port": 20000}, "slave": {"ip": "2.2.2.2"}}]
            )


class TestRemoteInstanceSwitch:
    @patch(f"{HANDLER_MOD}.MysqlCCTopoOperator")
    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    @patch(f"{HANDLER_MOD}.StorageInstance.objects")
    @patch(f"{HANDLER_MOD}.Cluster.objects")
    def test_switches_tuple_roles_and_spiders(self, mock_cluster_objs, mock_inst_objs, mock_tuple_objs, mock_cc_cls):
        old_master, new_master = _inst(1, "1.1.1.1", 20000), _inst(2, "2.2.2.2", 20000)
        inst_tuple = _tuple_obj(old_master, new_master)
        spider_master = SimpleNamespace(storageinstance=MagicMock())
        spider_slave = SimpleNamespace(storageinstance=MagicMock())

        cluster = MagicMock()
        cluster.proxyinstance_set.filter.side_effect = [[spider_master], [spider_slave]]
        mock_cluster_objs.get.return_value = cluster
        mock_inst_objs.get.side_effect = [old_master, new_master]
        mock_tuple_objs.filter.return_value.first.return_value = inst_tuple

        switch_pairs = [
            {
                "shard_id": 0,
                "master": {"id": 1, "ip": "1.1.1.1", "port": 20000},
                "slave": {"id": 2, "ip": "2.2.2.2", "port": 20000},
            }
        ]
        TenDBClusterClusterHandler.remote_instance_switch.__wrapped__(TenDBClusterClusterHandler, 10, switch_pairs)

        assert inst_tuple.ejector is new_master
        assert inst_tuple.receiver is old_master
        inst_tuple.save.assert_called_once_with(update_fields=["ejector", "receiver"])
        assert new_master.instance_role == InstanceRole.REMOTE_MASTER
        assert new_master.instance_inner_role == InstanceInnerRole.MASTER
        assert old_master.instance_role == InstanceRole.REMOTE_SLAVE
        assert old_master.instance_inner_role == InstanceInnerRole.SLAVE
        assert old_master.status == InstanceStatus.UNAVAILABLE
        spider_master.storageinstance.remove.assert_called_once_with(old_master)
        spider_master.storageinstance.add.assert_called_once_with(new_master)
        spider_slave.storageinstance.remove.assert_called_once_with(new_master)
        spider_slave.storageinstance.add.assert_called_once_with(old_master)
        mock_cc_cls.return_value.transfer_instances_to_cluster_module.assert_called_once_with(
            instances=[old_master, new_master], is_increment=True
        )

    @patch(f"{HANDLER_MOD}.MysqlCCTopoOperator")
    @patch(f"{HANDLER_MOD}.StorageInstanceTuple.objects")
    @patch(f"{HANDLER_MOD}.StorageInstance.objects")
    @patch(f"{HANDLER_MOD}.Cluster.objects")
    def test_idempotent_retry_skips_already_switched(
        self, mock_cluster_objs, mock_inst_objs, mock_tuple_objs, mock_cc_cls
    ):
        old_master, new_master = _inst(1, "1.1.1.1", 20000), _inst(2, "2.2.2.2", 20000)
        cluster = MagicMock()
        cluster.proxyinstance_set.filter.side_effect = [[], []]
        mock_cluster_objs.get.return_value = cluster
        mock_inst_objs.get.side_effect = [old_master, new_master]
        mock_tuple_objs.filter.side_effect = [
            MagicMock(first=MagicMock(return_value=None)),
            MagicMock(exists=MagicMock(return_value=True)),
        ]

        switch_pairs = [
            {
                "shard_id": 0,
                "master": {"id": 1, "ip": "1.1.1.1", "port": 20000},
                "slave": {"id": 2, "ip": "2.2.2.2", "port": 20000},
            }
        ]
        TenDBClusterClusterHandler.remote_instance_switch.__wrapped__(TenDBClusterClusterHandler, 10, switch_pairs)

        old_master.save.assert_not_called()
        new_master.save.assert_not_called()
        mock_cc_cls.assert_not_called()


class TestCheckSameHostUnswitchedService:
    def _make_service(self):
        svc = CheckSameHostUnswitchedService()
        svc.log_info = MagicMock()
        svc.log_warning = MagicMock()
        svc.log_error = MagicMock()
        svc.setup_runtime_attrs(root_pipeline_id="root", id="node")
        return svc

    def test_parse_route_role(self):
        assert CheckSameHostUnswitchedService._parse_route_role("SPT_SLAVE0") == InstanceRole.REMOTE_SLAVE.value
        assert CheckSameHostUnswitchedService._parse_route_role("SPT0") == InstanceRole.REMOTE_MASTER.value
        assert CheckSameHostUnswitchedService._parse_route_role("SPIDER0") is None
        assert CheckSameHostUnswitchedService._parse_route_role(None) is None

    @pytest.mark.parametrize(
        "rpc_response",
        [
            [{"error_msg": "connect refused", "cmd_results": []}],
            [
                {
                    "error_msg": "",
                    "cmd_results": [
                        {"error_msg": "", "table_data": []},
                        {"error_msg": "Access denied", "table_data": None},
                    ],
                }
            ],
            [{"error_msg": "", "cmd_results": [{"error_msg": "", "table_data": []}]}],
        ],
    )
    @patch(f"{CHECK_MOD}.DRSApi.rpc")
    def test_query_ctl_routing_returns_none_on_errors(self, mock_rpc, rpc_response):
        mock_rpc.return_value = rpc_response
        svc = self._make_service()
        cluster = SimpleNamespace(bk_cloud_id=0)

        assert svc._query_ctl_routing(cluster, "127.0.0.1:26000") is None
        svc.log_error.assert_called_once()

    @patch(f"{CHECK_MOD}.DRSApi.rpc")
    def test_query_ctl_routing_handles_none_table_data(self, mock_rpc):
        mock_rpc.return_value = [
            {
                "error_msg": "",
                "cmd_results": [
                    {"error_msg": "", "table_data": None},
                    {"error_msg": "", "table_data": None},
                ],
            }
        ]
        svc = self._make_service()
        assert svc._query_ctl_routing(SimpleNamespace(bk_cloud_id=0), "127.0.0.1:26000") == {}

    @patch(f"{CHECK_MOD}.PipelineTodo.create")
    @patch(f"{CHECK_MOD}.StorageInstanceTuple.objects")
    @patch(f"{CHECK_MOD}.StorageInstance.objects")
    @patch(f"{CHECK_MOD}.DRSApi.rpc")
    @patch(f"{CHECK_MOD}.Cluster.objects")
    def test_passes_without_todo_when_other_instances_already_switched(
        self, mock_cluster_objs, mock_rpc, mock_inst_objs, mock_tuple_objs, mock_todo_create
    ):
        mock_cluster_objs.get.return_value = SimpleNamespace(id=1, bk_cloud_id=0)
        other_inst = _inst(99, "1.1.1.1", 20001)
        mock_inst_objs.filter.return_value.exclude.return_value = [other_inst]
        mock_tuple_objs.filter.return_value.exists.return_value = False
        mock_rpc.return_value = [
            {
                "error_msg": "",
                "cmd_results": [
                    {"error_msg": "", "table_data": []},
                    {
                        "error_msg": "",
                        "table_data": [{"Host": "1.1.1.1", "Port": 20001, "Server_name": "SPT_SLAVE1"}],
                    },
                ],
            }
        ]

        svc = self._make_service()
        data = FakeData(
            {
                "kwargs": {
                    "cluster_id": 1,
                    "ctl_primary": "127.0.0.1:26000",
                    "switch_pairs": [{"master": {"id": 1, "ip": "1.1.1.1"}, "slave": {"id": 2, "ip": "2.2.2.2"}}],
                },
                "global_data": {"uid": "100"},
            }
        )
        assert svc._execute(data, None) is True
        assert svc.need_schedule() is False
        mock_todo_create.assert_not_called()

    @patch(f"{CHECK_MOD}.PipelineTodo.create")
    @patch(f"{CHECK_MOD}.resolve_pause_ticket")
    @patch(f"{CHECK_MOD}.StorageInstanceTuple.objects")
    @patch(f"{CHECK_MOD}.StorageInstance.objects")
    @patch(f"{CHECK_MOD}.DRSApi.rpc")
    @patch(f"{CHECK_MOD}.Cluster.objects")
    def test_creates_todo_when_unswitched_instance_found(
        self, mock_cluster_objs, mock_rpc, mock_inst_objs, mock_tuple_objs, mock_resolve, mock_todo_create
    ):
        mock_cluster_objs.get.return_value = SimpleNamespace(id=1, bk_cloud_id=0)
        other_inst = _inst(99, "1.1.1.1", 20001)
        mock_inst_objs.filter.return_value.exclude.return_value = [other_inst]
        mock_tuple_objs.filter.return_value.exists.return_value = True
        mock_rpc.return_value = [
            {
                "error_msg": "",
                "cmd_results": [
                    {"error_msg": "", "table_data": []},
                    {"error_msg": "", "table_data": [{"Host": "1.1.1.1", "Port": 20001, "Server_name": "SPT1"}]},
                ],
            }
        ]
        ticket = MagicMock()
        flow = object()
        ticket.current_flow.return_value = flow
        mock_resolve.return_value = ticket

        svc = self._make_service()
        data = FakeData(
            {
                "kwargs": {
                    "cluster_id": 1,
                    "ctl_primary": "127.0.0.1:26000",
                    "switch_pairs": [{"master": {"id": 1, "ip": "1.1.1.1"}, "slave": {"id": 2, "ip": "2.2.2.2"}}],
                },
                "global_data": {"uid": "100"},
            }
        )
        assert svc._execute(data, None) is True
        assert svc.need_schedule() is True
        mock_todo_create.assert_called_once_with(ticket, flow, "root", "node")


class TestInstFailoverSwitchPayload:
    def test_add_master_switch_act_passes_ctl_port(self):
        flow = RemoteMasterInstanceFailOverFlow(root_id="root", data={})
        sub_pipeline = MagicMock()
        cluster = SimpleNamespace(bk_cloud_id=0)
        switch_pairs = [
            {
                "shard_id": 0,
                "master": {"id": 1, "ip": "1.1.1.1", "port": 20000},
                "slave": {"id": 2, "ip": "2.2.2.2", "port": 20000},
            }
        ]

        flow.add_master_switch_act(sub_pipeline, cluster, "127.0.0.1:26001", 10, switch_pairs, 1000)

        kwargs = sub_pipeline.add_act.call_args.kwargs["kwargs"]
        assert kwargs["exec_ip"] == "127.0.0.1"
        assert kwargs["cluster"]["ctl_port"] == 26001

    def test_payload_uses_ctl_port_directly(self):
        payload_handler = MysqlActPayload.__new__(MysqlActPayload)
        payload_handler.account = {"user": "u", "pwd": "p"}
        payload_handler.ticket_data = {"force": True}
        payload_handler.cluster = {
            "cluster_id": 10,
            "ctl_port": 26001,
            "batch_id": 1000,
            "switch_pairs": [
                {
                    "shard_id": 0,
                    "master": {"id": 1, "ip": "1.1.1.1", "port": 20000},
                    "slave": {"id": 2, "ip": "2.2.2.2", "port": 20000},
                }
            ],
        }

        result = payload_handler.tendb_cluster_inst_failover_switch(ip="127.0.0.1")
        assert result["payload"]["extend"]["host"] == "127.0.0.1"
        assert result["payload"]["extend"]["port"] == 26001
        assert result["payload"]["extend"]["slave_delay_check"] is False
        assert result["payload"]["extend"]["force"] is True
        assert result["payload"]["extend"]["switch_paris"] == [
            {
                "shard_id": 0,
                "master": {"host": "1.1.1.1", "port": 20000},
                "slave": {"host": "2.2.2.2", "port": 20000},
            }
        ]
