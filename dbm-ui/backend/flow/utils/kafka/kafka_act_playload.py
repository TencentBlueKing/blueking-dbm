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
import copy
import re
from typing import Any

from packaging import version
from packaging.version import InvalidVersion

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import ConfType, FormatType, LevelName
from backend.configuration.constants import DBType
from backend.flow.consts import (
    DBActuatorTypeEnum,
    KafkaActuatorActionEnum,
    ManagerDefaultPort,
    ManagerServiceType,
    NameSpaceEnum,
)
from backend.ticket.constants import TicketType

apply_list = [TicketType.MYSQL_SINGLE_APPLY.value, TicketType.MYSQL_HA_APPLY.value]
KAFKA_0102 = "0.10.2"


def is_kafka_kraft_version(db_version: str) -> bool:
    """
    判断 Kafka 版本是否为 KRaft 模式（>= 4.0），解析逻辑与 KafkaApplyFlow 保持一致。
    """
    ver_str = (db_version or "").strip()
    if not ver_str:
        return False
    try:
        parsed = version.parse(ver_str)
    except InvalidVersion:
        m = re.search(r"(\d+(?:\.\d+)*)(?:[-_+.]?(.*))?", ver_str)
        if not m:
            return False
        core = m.group(1)
        rest = (m.group(2) or "").strip()
        if rest:
            local = re.sub(r"[^A-Za-z0-9.]+", ".", rest).strip(".")
            try:
                parsed = version.parse(f"{core}+{local}") if local else version.parse(core)
            except InvalidVersion:
                parsed = version.parse(core)
        else:
            parsed = version.parse(core)
    return parsed >= version.parse("4.0")


def get_base_payload(action, host) -> dict:
    """
    拼接安装payload参数
    """
    return {
        "db_type": DBActuatorTypeEnum.Kafka.value,
        "action": action,
        "payload": {
            "general": {},
            "extend": {
                "host": host,
            },
        },
    }


def get_unregister_broker_payload(
    host: str,
    exclude_brokers: list,
    bootstrap_servers: str = "",
) -> dict:
    """
    拼接 KRaft 注销 broker 的 actuator payload 参数（在存活 broker 节点执行，
    负责等待 fenced、注销前可恢复性预检、执行 kafka-cluster.sh unregister 并在注销后补迁残留分区）
    """
    extend = {
        "host": host,
        "exclude_brokers": exclude_brokers,
    }
    if bootstrap_servers:
        extend["bootstrap_servers"] = bootstrap_servers
    return {
        "db_type": DBActuatorTypeEnum.Kafka.value,
        "action": KafkaActuatorActionEnum.UnregisterBroker.value,
        "payload": {
            "general": {},
            "extend": extend,
        },
    }


class KafkaActPayload(object):
    """
    定义mysql不同执行类型，拼接不同的payload参数，对应不同的dict结构体。
    """

    def __init__(self, ticket_data: dict, zookeeper_ip: str):
        """
        @param ticket_data 单据信息
        """
        self.bk_biz_id = str(ticket_data["bk_biz_id"])
        self.ticket_data = ticket_data
        self.zookeeper_ip = zookeeper_ip
        self.kafka_config = self.__get_kafka_config()

    def __get_kafka_config(self) -> Any:
        data = DBConfigApi.query_conf_item(
            {
                "bk_biz_id": str(self.ticket_data["bk_biz_id"]),
                "level_name": LevelName.APP,
                "level_value": str(self.ticket_data["bk_biz_id"]),
                "conf_file": self.ticket_data["db_version"],
                "conf_type": ConfType.DBCONF,
                "namespace": NameSpaceEnum.Kafka,
                "format": FormatType.MAP,
            }
        )
        return data["content"]

    def get_zookeeper_payload(self, action, my_id, host, zookeeper_conf) -> dict:
        """
        拼接安装zookeeper payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "my_id": my_id,
                    "host": host,
                    "username": self.ticket_data["username"],
                    "password": self.ticket_data["password"],
                    "zookeeper_conf": zookeeper_conf,
                    "no_security": self.ticket_data["no_security"],
                    "version": self.ticket_data["db_version"],
                },
            },
        }

    def get_payload(self, action, host, rack="RACK1", node_id=1, role="broker") -> dict:
        """
        拼接安装payload参数
        """
        kafka_config = copy.deepcopy(self.kafka_config)
        if not self.ticket_data.get("no_security"):
            self.ticket_data["no_security"] = 0
        # 0.10.2版本默认不开启鉴权
        if self.ticket_data["db_version"] == KAFKA_0102:
            self.ticket_data["no_security"] = 1
        if not self.ticket_data.get("retention_bytes"):
            self.ticket_data["retention_bytes"] = -1
        # 根据 ticket_type 选择 kafka_configs
        if self.ticket_data["ticket_type"] == "KAFKA_APPLY":
            selected_kafka_config = kafka_config
        else:
            selected_kafka_config = self.ticket_data["kafka_config"]

        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "host": host,
                    "zookeeper_ip": self.zookeeper_ip,
                    "version": self.ticket_data["db_version"],
                    "kafka_configs": selected_kafka_config,
                    "port": self.ticket_data["port"],
                    "jmx_port": int(kafka_config["jmx_port"]),
                    "retention": int(self.ticket_data["retention_hours"]),
                    "replication": int(self.ticket_data["replication_num"]),
                    "partition": int(self.ticket_data["partition_num"]),
                    "factor": int(self.ticket_data["factor"]),
                    "cluster_name": self.ticket_data["cluster_name"],
                    "username": self.ticket_data["username"],
                    "password": self.ticket_data["password"],
                    "no_security": int(self.ticket_data["no_security"]),
                    "retention_bytes": int(self.ticket_data["retention_bytes"]),
                    "rack": rack,
                    "node_id": node_id,
                    "role": role,
                    "controller_voters": self.ticket_data.get("controller_voters", ""),
                    "controller_servers": self.ticket_data.get("controller_servers", ""),
                },
            },
        }

    def get_manager_payload(self, action, host) -> dict:
        """
        拼接安装manager payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "host": host,
                    "port": ManagerDefaultPort.KAFKA_MANAGER,
                    "zookeeper_ip": self.zookeeper_ip,
                    "version": self.ticket_data["db_version"],
                    "username": self.ticket_data["username"],
                    "password": self.ticket_data["password"],
                    "cluster_name": self.ticket_data["cluster_name"],
                    "bk_biz_id": self.ticket_data["bk_biz_id"],
                    "db_type": DBType.Kafka,
                    "service_type": ManagerServiceType.KAFKA_MANAGER,
                },
            },
        }

    def get_admin_user_payload(self, action) -> dict:
        """
        拼接安装payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "zookeeper_ip": self.zookeeper_ip,
                    "version": self.ticket_data["db_version"],
                    "username": self.ticket_data["username"],
                    "password": self.ticket_data["password"],
                },
            },
        }

    def get_user_payload(self, action) -> dict:
        """
        拼接安装payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "zookeeper_ip": self.zookeeper_ip,
                    "version": self.ticket_data["db_version"],
                    "username": self.ticket_data["username"],
                    "password": self.ticket_data["password"],
                },
            },
        }

    def get_check_broker_configs_payload(self, host: str, configs_to_check: list) -> dict:
        """
        拼接检查broker配置项的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": KafkaActuatorActionEnum.CheckBrokerConfigs.value,
            "payload": {
                "general": {},
                "extend": {
                    "host": host,
                    "configs_to_check": configs_to_check,
                },
            },
        }

    def get_shrink_payload(self, action, host, new_host=None) -> dict:
        zookeeper_ip = self.zookeeper_ip.split(",")[0]
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "zookeeper_ip": zookeeper_ip,
                    "exclude_brokers": host,
                    "new_brokers": new_host,
                    "throttle_rate": self.ticket_data.get("throttle_rate", 100000000),
                    "topics": self.ticket_data.get("topics", ["*"]),
                },
            },
        }

    def get_restart_payload(self) -> dict:
        """
        拼接安装payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": KafkaActuatorActionEnum.RestartBroker.value,
            "payload": {
                "general": {},
                "extend": {
                    "zookeeper_ip": self.zookeeper_ip,
                },
            },
        }

    def get_rebalance_payload(self, action, host) -> dict:
        """
        拼接安装payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Kafka.value,
            "action": action,
            "payload": {
                "general": {},
                "extend": {
                    "brokers": host,
                    "throttle_rate": self.ticket_data.get("throttle_rate", 100000000),
                    "topics": self.ticket_data.get("topics", ["*"]),
                },
            },
        }
