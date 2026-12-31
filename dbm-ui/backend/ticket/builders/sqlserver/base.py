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

from typing import Optional

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_meta.api.db_module.version import get_layer_package, get_module_layer_version
from backend.db_meta.enums import AccessLayer, ClusterSqlserverStatusFlags, ClusterType
from backend.db_meta.exceptions import DBModuleVersionException
from backend.db_meta.models import Cluster, DBModule
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import Package
from backend.db_services.ipchooser.constants import BkOsType
from backend.flow.consts import MediumEnum
from backend.flow.utils.sqlserver.sqlserver_bk_config import get_module_infos
from backend.ticket import builders
from backend.ticket.builders import TicketFlowBuilder
from backend.ticket.builders.common.base import (
    BaseOperateResourceParamBuilder,
    CommonValidate,
    ParamValidateSerializerMixin,
    SkipToRepresentationMixin,
    SQLServerTicketFlowBuilderPatchMixin,
    TicketBaseValidateSerializerMixin,
    fetch_cluster_ids,
)
from backend.ticket.builders.mysql.base import MySQLClustersTakeDownDetailsSerializer
from backend.ticket.constants import FlowRetryType, TicketType
from backend.ticket.exceptions import TicketResourceApplyException


class BaseSQLServerTicketFlowBuilder(SQLServerTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.Sqlserver.value
    retry_type = FlowRetryType.MANUAL_RETRY
    cluster_types = [ClusterType.SqlserverHA.value, ClusterType.SqlserverSingle.value]


class BaseSQLServerHATicketFlowBuilder(SQLServerTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.Sqlserver.value
    retry_type = FlowRetryType.MANUAL_RETRY
    cluster_types = [ClusterType.SqlserverHA.value]


class BaseSQLServerSingleTicketFlowBuilder(SQLServerTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.Sqlserver.value
    retry_type = FlowRetryType.MANUAL_RETRY
    cluster_types = [ClusterType.SqlserverSingle.value]


class SQLServerBasePauseParamBuilder(builders.PauseParamBuilder):
    pass


class SQLServerTakeDownDetailsSerializer(MySQLClustersTakeDownDetailsSerializer):
    """sqlserver的下架逻辑同mysql"""

    pass


class SQLServerBaseOperateDetailSerializer(
    TicketBaseValidateSerializerMixin, SkipToRepresentationMixin, ParamValidateSerializerMixin, serializers.Serializer
):
    """
    sqlserver操作的基类，主要功能:
    1. 屏蔽序列化的to_representation
    2. 存放sqlserver操作的各种校验逻辑
    """

    # 实例不可用时，还能正常提单类型的白名单
    SLAVE_UNAVAILABLE_WHITELIST = [
        TicketType.SQLSERVER_IMPORT_SQLFILE.value,
        TicketType.SQLSERVER_DBRENAME.value,
        TicketType.SQLSERVER_CLEAR_DBS.value,
        TicketType.SQLSERVER_BACKUP_DBS.value,
        TicketType.SQLSERVER_FULL_MIGRATE.value,
        TicketType.SQLSERVER_INCR_MIGRATE.value,
        TicketType.SQLSERVER_ROLLBACK.value,
        TicketType.SQLSERVER_RESTORE_SLAVE.value,
        TicketType.SQLSERVER_RESTORE_LOCAL_SLAVE.value,
        TicketType.SQLSERVER_ADD_SLAVE.value,
        TicketType.SQLSERVER_AUTHORIZE_RULES.value,
    ]
    MASTER_UNAVAILABLE_WHITELIST = [
        TicketType.SQLSERVER_MASTER_FAIL_OVER.value,
    ]
    # 集群的flag状态与白名单的映射表
    unavailable_whitelist__status_flag = {
        ClusterSqlserverStatusFlags.BackendSlaveUnavailable: SLAVE_UNAVAILABLE_WHITELIST,
        ClusterSqlserverStatusFlags.BackendMasterUnavailable: MASTER_UNAVAILABLE_WHITELIST,
    }

    def validate_cluster_can_access(self, attrs):
        """校验集群状态是否可以提单"""
        clusters = Cluster.objects.filter(id__in=fetch_cluster_ids(details=attrs))
        ticket_type = self.context["ticket_type"]

        for cluster in clusters:
            if cluster.cluster_type == ClusterType.SqlserverSingle:
                # 如果副本集异常，则直接报错
                if cluster.status_flag:
                    raise serializers.ValidationError(_("副本集实例状态异常，暂时无法执行该单据类型：{}").format(ticket_type))
                continue

            for status_flag, whitelist in self.unavailable_whitelist__status_flag.items():
                if cluster.status_flag & status_flag and ticket_type not in whitelist:
                    raise serializers.ValidationError(
                        _("集群实例状态异常:{}，暂时无法执行该单据类型：{}").format(status_flag.flag_text(), ticket_type)
                    )

        return attrs

    def validated_cluster_type(self, attrs, cluster_type: ClusterType):
        """校验集群类型为高可用"""
        cluster_ids = fetch_cluster_ids(attrs)
        CommonValidate.validated_cluster_type(cluster_ids, cluster_type)

    def validate_database_table_selector(self, attrs, role_key=None):
        """校验库表选择器的数据是否合法"""
        is_valid, message = CommonValidate.validate_sqlserver_table_selector(
            bk_biz_id=self.context["bk_biz_id"], infos=attrs["infos"], role_key=role_key
        )
        if not is_valid:
            raise serializers.ValidationError(message)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # 默认全局校验只需要校验集群的状态
        attrs = super().validated_params(attrs)
        return attrs


def _patch_sqlserver_legacy_os(resource_spec: dict, system_version):
    """存量兜底：按 dbconfig 的 system_version 与 Windows 类型补充操作系统参数。"""
    os_names = system_version.split(",") if isinstance(system_version, str) else list(system_version or [])
    for role, resource_info in resource_spec.items():
        if resource_info and "hosts" not in resource_info:
            resource_info.update(os_names=os_names, os_type=BkOsType.WINDOWS.value)


def get_sqlserver_package(db_version: str) -> Optional[Package]:
    """取 SQLServer 安装介质包，与安装取包链路保持一致；未找到时返回 None。"""
    if not db_version:
        return None
    try:
        return Package.get_latest_package(
            version=db_version, pkg_type=MediumEnum.Sqlserver.value, db_type=DBType.Sqlserver.value
        )
    except PackageNotExistException:
        return None


def patch_sqlserver_deploy_os_constraint(resource_spec: dict, db_module_id: int, db_version: str, system_version=None):
    """新建部署：按模块绑定版本的介质包及模块「指定范围」补充操作系统约束。

    模块未绑定版本、绑定版本的介质包缺失或未配置 OS 类型时，保持原有申请行为。
    """
    db_module = DBModule.objects.filter(db_module_id=db_module_id).first()
    layer = get_module_layer_version(db_module, AccessLayer.STORAGE) if db_module else None
    package = None
    if layer:
        try:
            package = get_layer_package(db_module_id, AccessLayer.STORAGE)
        except DBModuleVersionException:
            package = None
    if not package or not package.permit_os_type:
        _patch_sqlserver_legacy_os(resource_spec, system_version)
        return
    if package.version != db_version:
        raise TicketResourceApplyException(
            _("模块 {} 绑定版本的系列 {} 与部署配置中的版本 {} 不一致").format(db_module_id, package.version, db_version)
        )
    permitted_os = None if layer.binding.follow_package else list(layer.binding.permit_os)
    for role in resource_spec:
        builders.ResourceApplyParamBuilder.patch_package_os_constraint(resource_spec, role, package, permitted_os)


def patch_sqlserver_cluster_os_constraint(info: dict, cluster: Cluster, db_config: dict, system_version=None):
    """扩容 / 添加节点 / 主机替换：沿用源集群版本包，不套模块指定范围。

    源集群没有版本包或介质包未配置 OS 类型时，保持原有申请行为；全是手动选机时跳过。
    """
    resource_spec = info.get("resource_spec", {})
    if not any(spec and "hosts" not in spec for spec in resource_spec.values()):
        return
    db_version = cluster.major_version or db_config.get("db_version")
    package = get_sqlserver_package(db_version)
    if not package or not package.permit_os_type:
        _patch_sqlserver_legacy_os(resource_spec, system_version)
        return
    if db_version and db_config.get("db_version") and db_version != db_config["db_version"]:
        raise TicketResourceApplyException(
            _("集群 {} 的版本 {} 与部署配置中的版本 {} 不一致").format(cluster.id, db_version, db_config["db_version"])
        )
    for role in resource_spec:
        builders.ResourceApplyParamBuilder.patch_package_os_constraint(resource_spec, role, package)


class SQLServerBaseOperateResourceParamBuilder(BaseOperateResourceParamBuilder):
    def format(self):
        # 忽略没有infos的单据
        if "infos" not in self.ticket_data:
            return

        clusters = Cluster.objects.in_bulk(fetch_cluster_ids(self.ticket_data))
        cluster_db_configs = {
            cluster.id: get_module_infos(
                bk_biz_id=cluster.bk_biz_id, db_module_id=cluster.db_module_id, cluster_type=cluster.cluster_type
            )
            for cluster in clusters.values()
        }

        for info in self.ticket_data.get("infos", []):
            cluster = clusters[fetch_cluster_ids(info)[0]]
            db_config = cluster_db_configs[cluster.id]
            info.update(bk_cloud_id=cluster.bk_cloud_id, bk_biz_id=cluster.bk_biz_id)
            patch_sqlserver_cluster_os_constraint(info, cluster, db_config, db_config.get("system_version", ""))

    def post_callback(self):
        super().post_callback()
