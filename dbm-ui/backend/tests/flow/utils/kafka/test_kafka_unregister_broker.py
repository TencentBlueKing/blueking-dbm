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

from backend.flow.consts import KafkaActuatorActionEnum
from backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow import KafkaReplaceFlow
from backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow import KafkaShrinkFlow
from backend.flow.plugins.components.collections.kafka.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.kafka.trans_flies import TransFileComponent
from backend.flow.utils.kafka.kafka_act_playload import get_unregister_broker_payload, is_kafka_kraft_version


class TestIsKafkaKraftVersion:
    @pytest.mark.parametrize(
        "db_version, expected",
        [
            ("4.1.0", True),
            ("4.0.0", True),
            ("4.0", True),
            ("kafka-4.1.0", True),
            ("3.8.0", False),
            ("2.4.0", False),
            ("2.4.bkbase", False),
            ("0.10.2", False),
            ("", False),
        ],
    )
    def test_version_detection(self, db_version, expected):
        assert is_kafka_kraft_version(db_version) is expected


class TestGetUnregisterBrokerPayload:
    def test_payload_default(self):
        payload = get_unregister_broker_payload(
            host="127.0.0.2",
            exclude_brokers=["127.0.0.1"],
            bootstrap_servers="127.0.0.2:9092,127.0.0.3:9092",
        )
        assert payload["action"] == KafkaActuatorActionEnum.UnregisterBroker.value
        assert payload["payload"]["extend"] == {
            "host": "127.0.0.2",
            "exclude_brokers": ["127.0.0.1"],
            "bootstrap_servers": "127.0.0.2:9092,127.0.0.3:9092",
        }

    def test_payload_without_bootstrap_servers(self):
        payload = get_unregister_broker_payload(
            host="127.0.0.2",
            exclude_brokers=["127.0.0.1"],
        )
        assert payload["payload"]["extend"] == {
            "host": "127.0.0.2",
            "exclude_brokers": ["127.0.0.1"],
        }


class _FakeSubBuilder:
    def __init__(self, root_id, data):
        self.acts = []

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.acts.append({"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs})

    def build_sub_process(self, sub_name):
        return {"sub_name": sub_name, "acts": list(self.acts)}


class _FakeBuilder:
    def __init__(self, root_id, data):
        self.steps = []

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.steps.append(("act", act_name, act_component_code, kwargs))

    def add_parallel_acts(self, acts_list):
        self.steps.append(("parallel_acts", acts_list))

    def add_sub_pipeline(self, sub_flow):
        self.steps.append(("sub_pipeline", sub_flow))

    def add_parallel_sub_pipeline(self, sub_flow_list):
        self.steps.append(("parallel_sub_pipeline", sub_flow_list))

    def run_pipeline_with_sidecar(self, **kwargs):
        pass


def _extract_decom_actions(builder: _FakeBuilder):
    """Collect broker decommission actuator actions (top-level & parallel sub-pipelines) in execution order."""
    decom_actions = {
        KafkaActuatorActionEnum.BrokerIsEmpty.value,
        KafkaActuatorActionEnum.StopProcess.value,
        KafkaActuatorActionEnum.UnregisterBroker.value,
        KafkaActuatorActionEnum.CleanData.value,
    }
    actions = []
    for step in builder.steps:
        if step[0] == "act":
            _, _, code, kwargs = step
            if code != ExecuteDBActuatorScriptComponent.code:
                continue
            tpl = kwargs.get("template") or {}
            if tpl.get("action") in decom_actions:
                actions.append((tpl["action"], kwargs["exec_ip"], tpl["payload"]["extend"]))
        elif step[0] == "parallel_sub_pipeline":
            for sub in step[1]:
                for act in sub["acts"]:
                    if act["act_component_code"] != ExecuteDBActuatorScriptComponent.code:
                        continue
                    tpl = act["kwargs"].get("template") or {}
                    if tpl.get("action") in decom_actions:
                        actions.append((tpl["action"], act["kwargs"]["exec_ip"], tpl["payload"]["extend"]))
    return actions


def _find_prev_step_before_unregister(builder: _FakeBuilder):
    """Return the top-level step immediately preceding the UnregisterBroker act, or None."""
    for idx, step in enumerate(builder.steps):
        if step[0] != "act":
            continue
        _, _, code, kwargs = step
        tpl = kwargs.get("template") or {}
        if code == ExecuteDBActuatorScriptComponent.code and tpl.get("action") == (
            KafkaActuatorActionEnum.UnregisterBroker.value
        ):
            return builder.steps[idx - 1] if idx > 0 else None
    return None


class TestKafkaShrinkUnregisterFlow:
    def _run_shrink(self, db_version: str):
        flow = object.__new__(KafkaShrinkFlow)
        flow.root_id = "root-shrink-1"
        flow.data = {
            "bk_biz_id": 1,
            "bk_cloud_id": 0,
            "cluster_id": 100,
            "cluster_name": "demo-kafka",
            "domain": "demo.kafka.local",
            "zookeeper_ip": "127.0.0.10,127.0.0.11,127.0.0.12",
            "port": 9092,
            "db_version": db_version,
            "broker_ips": ["127.0.0.1", "127.0.0.2", "127.0.0.3"],
            "nodes": {"broker": [{"ip": "127.0.0.1"}]},
            "username": "admin",
            "password": "pwd",
        }
        flow.remain_brokers = ["127.0.0.2", "127.0.0.3"]

        captured = {}

        def make_builder(root_id, data):
            b = _FakeBuilder(root_id, data)
            captured["builder"] = b
            return b

        mock_file_list = MagicMock()
        mock_file_list.get_db_actuator_package.return_value = ["dbactuator"]

        with (
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow.Builder", side_effect=make_builder),
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow.SubBuilder", _FakeSubBuilder),
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow.GetFileList", return_value=mock_file_list),
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow.KafkaActPayload") as mock_payload_cls,
            patch(
                "backend.flow.engine.bamboo.scene.kafka.kafka_shrink_flow.get_manager_ip",
                return_value="127.0.0.2",
            ),
        ):
            mock_payload_cls.return_value.get_shrink_payload.return_value = {"action": "mock"}
            flow.shrink_kafka_flow()

        return _extract_decom_actions(captured["builder"]), captured["builder"]

    def test_kraft_41_unregisters_on_surviving_broker_between_stop_and_clean(self):
        actions, builder = self._run_shrink("4.1.0")
        action_names = [a[0] for a in actions]
        assert action_names == [
            KafkaActuatorActionEnum.BrokerIsEmpty.value,
            KafkaActuatorActionEnum.StopProcess.value,
            KafkaActuatorActionEnum.UnregisterBroker.value,
            KafkaActuatorActionEnum.CleanData.value,
        ]
        _, exec_ip, unregister_extend = actions[2]
        assert exec_ip == [{"ip": "127.0.0.2"}]
        assert unregister_extend == {
            "host": "127.0.0.2",
            "exclude_brokers": ["127.0.0.1"],
            "bootstrap_servers": "127.0.0.2:9092,127.0.0.3:9092",
        }
        prev_step = _find_prev_step_before_unregister(builder)
        assert prev_step is not None
        assert prev_step[0] == "act"
        assert prev_step[2] == TransFileComponent.code
        assert prev_step[3]["exec_ip"] == [{"ip": "127.0.0.2"}]
        assert prev_step[3]["file_list"] == ["dbactuator"]

    def test_zk_38_skips_unregister(self):
        actions, builder = self._run_shrink("3.8.0")
        action_names = [a[0] for a in actions]
        assert action_names == [
            KafkaActuatorActionEnum.BrokerIsEmpty.value,
            KafkaActuatorActionEnum.StopProcess.value,
            KafkaActuatorActionEnum.CleanData.value,
        ]
        assert _find_prev_step_before_unregister(builder) is None


class TestKafkaReplaceUnregisterFlow:
    def _run_replace(self, db_version: str):
        flow = object.__new__(KafkaReplaceFlow)
        flow.root_id = "root-replace-1"
        flow.new_nodes = {"broker": [{"ip": "127.0.0.4", "rack_id": "RACK1"}]}
        flow.old_nodes = {"broker": [{"ip": "127.0.0.1"}]}
        flow.data = {
            "uid": 10,
            "bk_biz_id": 1,
            "bk_cloud_id": 0,
            "cluster_id": 100,
            "cluster_name": "demo-kafka",
            "domain": "demo.kafka.local",
            "zookeeper_ip": "127.0.0.10,127.0.0.11,127.0.0.12",
            "port": 9092,
            "db_version": db_version,
            "broker_ip": ["127.0.0.1", "127.0.0.2", "127.0.0.3"],
            "broker_max_id": 3,
            "kafka_config": {"broker.rack": "{{.BrokerRack}}"},
            "new_nodes": flow.new_nodes,
            "old_nodes": flow.old_nodes,
            "username": "admin",
            "password": "pwd",
        }

        captured = {}

        def make_builder(root_id, data):
            b = _FakeBuilder(root_id, data)
            captured["builder"] = b
            return b

        mock_file_list = MagicMock()
        mock_file_list.kafka_apply.return_value = ["pkg"]
        mock_file_list.kafka_dbactuator.return_value = ["dbactuator"]

        with (
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.Builder", side_effect=make_builder),
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.SubBuilder", _FakeSubBuilder),
            patch(
                "backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.GetFileList", return_value=mock_file_list
            ),
            patch(
                "backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.new_machine_common_sub_flow",
                return_value=None,
            ),
            patch("backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.KafkaActPayload") as mock_payload_cls,
            patch(
                "backend.flow.engine.bamboo.scene.kafka.kafka_replace_flow.get_manager_ip",
                return_value="127.0.0.2",
            ),
        ):
            mock_payload = mock_payload_cls.return_value
            mock_payload.get_payload.return_value = {"action": "mock"}
            mock_payload.get_check_broker_configs_payload.return_value = {"action": "mock"}
            mock_payload.get_shrink_payload.return_value = {"action": "mock"}
            flow.replace_kafka_flow()

        return _extract_decom_actions(captured["builder"]), captured["builder"]

    def test_kraft_41_unregisters_on_new_broker_between_stop_and_clean(self):
        actions, builder = self._run_replace("4.1.0")
        action_names = [a[0] for a in actions]
        assert action_names == [
            KafkaActuatorActionEnum.BrokerIsEmpty.value,
            KafkaActuatorActionEnum.StopProcess.value,
            KafkaActuatorActionEnum.UnregisterBroker.value,
            KafkaActuatorActionEnum.CleanData.value,
        ]
        _, exec_ip, unregister_extend = actions[2]
        assert exec_ip == [{"ip": "127.0.0.4", "rack_id": "RACK1"}]
        assert unregister_extend == {
            "host": "127.0.0.4",
            "exclude_brokers": ["127.0.0.1"],
            "bootstrap_servers": "127.0.0.2:9092,127.0.0.3:9092,127.0.0.4:9092",
        }
        prev_step = _find_prev_step_before_unregister(builder)
        assert prev_step is not None
        assert prev_step[0] == "act"
        assert prev_step[2] == TransFileComponent.code
        assert prev_step[3]["exec_ip"] == [{"ip": "127.0.0.4", "rack_id": "RACK1"}]
        assert prev_step[3]["file_list"] == ["dbactuator"]

    def test_zk_38_skips_unregister(self):
        actions, builder = self._run_replace("3.8.0")
        action_names = [a[0] for a in actions]
        assert action_names == [
            KafkaActuatorActionEnum.BrokerIsEmpty.value,
            KafkaActuatorActionEnum.StopProcess.value,
            KafkaActuatorActionEnum.CleanData.value,
        ]
        assert _find_prev_step_before_unregister(builder) is None
