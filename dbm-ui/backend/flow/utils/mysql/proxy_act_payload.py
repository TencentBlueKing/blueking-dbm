"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName
from backend.configuration.constants import DBType
from backend.db_meta.api.db_module.version import get_layer_package_or_latest
from backend.db_meta.enums import AccessLayer, InstanceInnerRole, InstanceStatus
from backend.db_meta.exceptions import MasterInstanceNotExistException
from backend.db_meta.models import Cluster, StorageInstance
from backend.db_package.models import Package
from backend.flow.consts import DBActuatorActionEnum, DBActuatorTypeEnum, MediumEnum

logger = logging.getLogger("flow")


class ProxyActPayload(object):
    """
    定义proxy不同执行类型，拼接不同的payload参数，对应不同的dict结构体.
    """

    def __get_proxy_config(self):
        """获取proxy安装配置, 平台层级的配置，没有业务区分"""
        data = DBConfigApi.query_conf_item(
            {
                "bk_biz_id": "0",
                "level_name": LevelName.PLAT,
                "level_value": "0",
                "conf_file": "default",
                "conf_type": "proxyconf",
                "namespace": self.cluster_type,
                "format": FormatType.MAP,
            }
        )
        return data["content"]

    def get_install_proxy_for_deploy_payload_with_module(self, **kwargs) -> dict:
        """
        集群部署专用：proxy 介质取模块接入层绑定的版本，其余同 get_install_proxy_for_deploy_payload
        """
        return self.get_install_proxy_for_deploy_payload(with_module=True, **kwargs)

    def get_install_proxy_for_deploy_payload(self, with_module: bool = False, **kwargs) -> dict:
        """
        拼接安装proxy的payload参数, 集群部署专属
        """
        if with_module:
            proxy_pkg = get_layer_package_or_latest(
                self.db_module_id,
                AccessLayer.PROXY,
                version=MediumEnum.Latest,
                pkg_type=MediumEnum.MySQLProxy,
                db_type=DBType.MySQL,
            )
        else:
            proxy_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLProxy)
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                    "ports": self.ticket_data.get("proxy_ports", []),
                    "proxy_configs": {"mysql-proxy": self.__get_proxy_config()},
                },
            },
        }

    def get_install_proxy_for_add_payload(self, **kwargs) -> dict:
        """
        拼接安装proxy的payload参数, 扩容或者替换proxy专属，指定介质包处理
        """
        proxy_pkg = Package.objects.get(id=kwargs["pkg_id"], pkg_type=MediumEnum.MySQLProxy)
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                    "ports": self.ticket_data.get("proxy_ports", []),
                    "proxy_configs": {"mysql-proxy": self.__get_proxy_config()},
                },
            },
        }

    def get_proxy_upgrade_relink_payload(self, **kwargs) -> dict:
        """
        local upgrade mysql proxy
        """
        proxy_pkg = Package.objects.get(id=self.cluster["pkg_id"], pkg_type=MediumEnum.MySQLProxy)
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.UpgradeRelink.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["proxy_ports"],
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                },
            },
        }

    def get_proxy_upgrade_payload(self, **kwargs) -> dict:
        """
        local upgrade mysql proxy
        """
        proxy_pkg = Package.objects.get(id=self.cluster["pkg_id"], pkg_type=MediumEnum.MySQLProxy)
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.Upgrade.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["proxy_ports"],
                    "force": self.cluster["force_upgrade"],
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                },
            },
        }

    def get_set_proxy_backends(self, **kwargs) -> dict:
        """
        拼接proxy配置后端实例的payload参数
        """
        set_backend_ip = (
            self.cluster.get("set_backend_ip")
            if self.cluster.get("set_backend_ip")
            else kwargs["trans_data"].get("set_backend_ip")
        )

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.SetBackend.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["proxy_port"],
                    "backend_host": set_backend_ip,
                    "backend_port": self.cluster["mysql_port"],
                },
            },
        }

    def get_set_proxy_backends_in_cluster(self, **kwargs) -> dict:
        """
        拼接proxy配置后端实例的payload参数
        这个根据集群元信息实时计算它的master
        应用在proxy替换、添加单据上
        """
        master = ""
        cluster = Cluster.objects.get(id=kwargs["cluster_id"])
        first_proxy = cluster.proxyinstance_set.first()
        # 救援场景下旧 Proxy 元数据可能不存在，此时从 kwargs 获取端口（由调用方传入）
        proxy_port = first_proxy.port if first_proxy else kwargs.get("proxy_port")
        try:
            master = cluster.storageinstance_set.get(
                instance_inner_role=InstanceInnerRole.MASTER, status=InstanceStatus.RUNNING
            )
        except StorageInstance.DoesNotExist:
            MasterInstanceNotExistException(cluster_type=cluster.cluster_type, cluster_id=cluster.id)

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.SetBackend.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": proxy_port,
                    "backend_host": master.machine.ip,
                    "backend_port": master.port,
                    "force": kwargs.get("force", False),
                },
            },
        }

    def get_uninstall_proxy_payload(self, proxy_port: int, force: bool = False, **kwargs) -> dict:
        """
        卸载proxy进程的payload 参数
        @param proxy_port: 下架的端口号
        @param force: 是否强制下架
        """
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.UnInstall.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "force": force,
                    "ports": [proxy_port],
                },
            },
        }

    def get_clone_proxy_user_payload(self, **kwargs):
        """
        克隆proxy上的user白名单
        """
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.CloneProxyUser.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "source_proxy_host": kwargs["ip"],
                    "source_proxy_port": self.cluster["proxy_port"],
                    "target_proxy_host": self.cluster["target_proxy_ip"],
                    "target_proxy_port": self.cluster["proxy_port"],
                },
            },
        }

    def get_restart_proxy_payload(self, **kwargs):
        """
        重启proxy
        """
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.RestartProxy.value,
            "payload": {
                "general": {"runtime_account": self.proxy_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["proxy_port"],
                },
            },
        }
