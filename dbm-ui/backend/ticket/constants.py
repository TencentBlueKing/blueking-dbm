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
import os
from typing import Any, Optional

from blue_krill.data_types.enum import EnumField, IntStructuredEnum, StrStructuredEnum
from django.utils.translation import gettext_lazy as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.exceptions import ClusterExclusiveOperateException
from backend.flow.consts import StateType
from backend.ticket.exceptions import TicketBaseException
from config import BASE_DIR


class InstanceType(StrStructuredEnum):
    STORAGE = EnumField("storage", _("storage"))
    PROXY = EnumField("proxy", _("proxy"))


class TodoType(StrStructuredEnum):
    """
    待办类型
    """

    ITSM = EnumField("ITSM", _("主流程-单据审批"))
    APPROVE = EnumField("APPROVE", _("主流程-人工确认"))
    CONFIRM_MODIFY = EnumField("CONFIRM_MODIFY", _("主流程-待确认修改"))
    INNER_FAILED = EnumField("INNER_FAILED", _("主流程-失败后待确认"))
    INNER_APPROVE = EnumField("INNER_APPROVE", _("流程待继续-人工确认"))
    RESOURCE_REPLENISH = EnumField("RESOURCE_REPLENISH", _("资源池补货"))
    RESOURCE_HCM_REPLENISH = EnumField("RESOURCE_HCM_REPLENISH", _("海磊-主机资源补货"))
    TIMER = EnumField("TIMER", _("定时"))
    CLUSTER_DISABLE = EnumField("CLUSTER_DISABLE", _("集群禁用"))
    RECYCLE_HOST = EnumField("RECYCLE_HOST", _("待回收主机"))
    FAULT_HOST = EnumField("FAULT_HOST", _("故障池主机"))


class CountType(StrStructuredEnum):
    """
    单据计数类型
    """

    MY_APPROVE = EnumField("MY_APPROVE", _("我的申请"))
    APPROVE = EnumField("APPROVE", _("待我审批"))
    TODO = EnumField("TODO", _("待我确认执行"))
    INNER_TODO = EnumField("INNER_TODO", _("待我继续"))
    RESOURCE_REPLENISH = EnumField("RESOURCE_REPLENISH", _("待我补货"))
    CONFIRM_PENDING = EnumField("CONFIRM_PENDING", _("待我确认修改"))
    FAILED = EnumField("FAILED", _("失败待处理"))
    DONE = EnumField("DONE", _("我的已办"))
    SELF_MANAGE = EnumField("SELF_MANAGE", _("我负责的业务"))
    TIMER = EnumField("TIMER", _("定时"))


class TodoStatus(StrStructuredEnum):
    """
    待办状态枚举
    TODO -> (RUNNING，可选) -> DONE_SUCCESS
                        | -> DONE_FAILED
    """

    TODO = EnumField("TODO", _("待处理"))
    DONE_SUCCESS = EnumField("DONE_SUCCESS", _("已处理"))
    DONE_FAILED = EnumField("DONE_FAILED", _("已终止"))


class ResourceApplyErrCode(IntStructuredEnum):
    """
    资源申请错误码
    """

    RESOURCE_LAKE = EnumField(60001, _("资源不足"))
    RESOURCE_LOCK_FAIL = EnumField(60002, _("获取资源所失败"))
    RESOURCE_PARAMS_INVALID = EnumField(60003, _("参数合法性校验失败"))
    RESOURCE_MACHINE_FAIL = EnumField(60004, _("锁定返回机器失败"))
    RESOURCE_DELETE_FAIL = EnumField(60005, _("资源删除失败"))


TODO_DONE_STATUS = [TodoStatus.DONE_SUCCESS, TodoStatus.DONE_FAILED]
TODO_RUNNING_STATUS = [TodoStatus.TODO]
CLUSTER_TAG_WILDCARD_VALUE = "任意值"


class TicketStatus(StrStructuredEnum):
    """单据状态枚举"""

    PENDING = EnumField("PENDING", _("等待中"))
    APPROVE = EnumField("APPROVE", _("待审批"))
    CONFIRM_PENDING = EnumField("CONFIRM_PENDING", _("待确认修改"))
    RESOURCE_REPLENISH = EnumField("RESOURCE_REPLENISH", _("待补货"))
    TODO = EnumField("TODO", _("待执行"))
    TIMER = EnumField("TIMER", _("定时中"))
    RUNNING = EnumField("RUNNING", _("执行中"))
    SUCCEEDED = EnumField("SUCCEEDED", _("已完成"))
    FAILED = EnumField("FAILED", _("已失败"))
    REVOKED = EnumField("REVOKED", _("已撤销"))
    TERMINATED = EnumField("TERMINATED", _("已终止"))
    # 仅展示，不参与状态流转，不落地db
    INNER_TODO = EnumField("INNER_TODO", _("待继续"))


# 单据[正在进行]的状态合集
# MySQL 自愈引用了这个
# 如果有改动需要确认是否会影响自愈调度
TICKET_RUNNING_STATUS_SET = [
    TicketStatus.APPROVE,
    TicketStatus.CONFIRM_PENDING,
    TicketStatus.TODO,
    TicketStatus.RESOURCE_REPLENISH,
    TicketStatus.RUNNING,
    TicketStatus.TIMER,
    # 注意失败也认为正在进行中
    TicketStatus.FAILED,
]
# 单据[包含TODO]的状态合集
TICKET_TODO_STATUS_SET = [
    TicketStatus.APPROVE,
    TicketStatus.CONFIRM_PENDING,
    TicketStatus.TODO,
    TicketStatus.RESOURCE_REPLENISH,
    TicketStatus.FAILED,
    TicketStatus.RUNNING,
    TicketStatus.TIMER,
]
# 单据[终止]的状态合集
TICKET_FINISHED_STATUS_SET = [TicketStatus.SUCCEEDED, TicketStatus.REVOKED, TicketStatus.TERMINATED]


class TicketFlowStatus(StrStructuredEnum):
    """单据流程状态枚举类"""

    PENDING = EnumField("PENDING", _("等待中"))
    RUNNING = EnumField("RUNNING", _("执行中"))
    SUCCEEDED = EnumField("SUCCEEDED", _("成功"))
    TERMINATED = EnumField("TERMINATED", _("终止"))
    FAILED = EnumField("FAILED", _("失败"))
    REVOKED = EnumField("REVOKED", _("撤销"))
    SKIPPED = EnumField("SKIPPED", _("跳过"))


# 流程成功状态
FLOW_FINISHED_STATUS = [TicketFlowStatus.SKIPPED, TicketFlowStatus.SUCCEEDED]
# 流程未执行状态
FLOW_NOT_EXECUTE_STATUS = [TicketFlowStatus.SKIPPED, TicketFlowStatus.PENDING]
# 任务树和流程状态映射
BAMBOO_STATE__TICKET_STATE_MAP = {
    StateType.FINISHED.value: TicketFlowStatus.SUCCEEDED.value,
    StateType.FAILED.value: TicketFlowStatus.FAILED.value,
    # bamboo engine流程的撤销对应单据flow的终止
    StateType.REVOKED.value: TicketFlowStatus.TERMINATED.value,
    StateType.RUNNING.value: TicketFlowStatus.RUNNING.value,
    # bamboo engine流程的创建/准备对应单据flow的运行
    StateType.CREATED.value: TicketFlowStatus.RUNNING.value,
    StateType.READY.value: TicketFlowStatus.RUNNING.value,
}
# 任务流程与todo的状态映射
INNER_FLOW_TODO_STATUS_MAP = {
    TicketFlowStatus.TERMINATED: TodoStatus.DONE_FAILED,
    TicketFlowStatus.FAILED: TodoStatus.TODO,
    TicketFlowStatus.SUCCEEDED: TodoStatus.DONE_SUCCESS,
    TicketFlowStatus.RUNNING: TodoStatus.DONE_SUCCESS,
}

EXCLUSIVE_TICKET_EXCEL_PATH = os.path.join(BASE_DIR, "backend/ticket/exclusive_ticket.xlsx")


class TicketEnumField(EnumField):
    """ticket专属枚举类，目前用于自动注册iam"""

    def __iam__init__(self, subgroup: str, register_iam: bool):
        """iam所需的初始化字段"""
        self.subgroup = subgroup or _("工具箱")
        self.register_iam = register_iam

    def __init__(self, real_value: Any, label: Optional[str] = None, subgroup: str = None, register_iam: bool = False):
        super().__init__(real_value, label, is_reserved=False)
        self.__iam__init__(subgroup, register_iam)


# 社区版开放的组件类型，其它组件（如 tendbcluster/mongodb/sqlserver/cloud 等）均不开放
COMMUNITY_SUPPORTED_DB_TYPES = (DBType.MySQL.value, DBType.Redis.value, DBType.Kafka.value, DBType.Es.value)
# 社区版不开放的功能单据关键字：CLB(负载均衡)、DTS(数据传输)、Polaris(名字服务)等依赖外部云服务的能力
COMMUNITY_UNSUPPORTED_TICKET_KEYWORDS = ("CLB", "DTS", "POLARIS")
# 社区版仍需开放的公共基础设施单据：资源池导入、主机回收等，单据中心筛选和提单都依赖它们
COMMUNITY_SUPPORTED_COMMON_TICKETS = (
    "RESOURCE_IMPORT",
    "RECYCLE_OLD_HOST",
    "RECYCLE_APPLY_HOST",
    "ADMIN_PASSWORD_MODIFY",
    "OS_DISK_BENCHMARK",
)


class TicketType(StrStructuredEnum):
    @classmethod
    def get_choice_value(cls, label: str) -> str:
        """Get the value of field member by label"""

        members = cls.get_field_members()
        for field in members.values():
            if label in field.label:
                return field.real_value

        return label

    @classmethod
    def get_ticket_type_by_db(cls, db_type):
        """找到相关type的单据"""
        db_type = db_type.upper()
        # 通过value.upper()_来匹配数据库类型前缀,避免ES出现杂项
        ticket_types = [t for t in cls.get_values() if t.upper().startswith(f"{db_type.upper()}_")]
        return ticket_types

    @classmethod
    def get_db_type_by_ticket(cls, ticket_type, raise_exception=False):
        """根据单据类型找到组件类型"""
        db_type = ticket_type.upper().split("_")[0].lower()
        if db_type == DBType.TBinlogDumper.lower():
            return DBType.MySQL.value
        if db_type in DBType.get_values():
            return db_type
        else:
            if not raise_exception:
                return ""
            raise TicketBaseException(_("无法找到{}关联的组件类型").format(ticket_type))

    @classmethod
    def is_community_supported(cls, ticket_type: str) -> bool:
        """社区版是否开放该单据：支持 mysql/redis/kafka/es 及资源池等公共单据，并屏蔽 CLB、DTS 等功能单据"""
        if ticket_type in COMMUNITY_SUPPORTED_COMMON_TICKETS:
            return True
        if cls.get_db_type_by_ticket(ticket_type) not in COMMUNITY_SUPPORTED_DB_TYPES:
            return False
        return not any(keyword in ticket_type.upper() for keyword in COMMUNITY_UNSUPPORTED_TICKET_KEYWORDS)

    @classmethod
    def get_cluster_type_by_ticket(cls, ticket_type):
        """根据单据类型找到集群类型"""
        # 延迟导入避免循环依赖
        from backend.ticket.builders import BuilderFactory

        builder = BuilderFactory.get_builder_cls(ticket_type)
        if not builder.cluster_types:
            raise TicketBaseException(_("无法找到{}关联的集群类型").format(ticket_type))
        return builder.cluster_types

    @classmethod
    def get_approve_mode_by_ticket(cls, ticket_type):
        if ticket_type in [cls.MYSQL_ACCOUNT_RULE_CHANGE, cls.TENDBCLUSTER_ACCOUNT_RULE_CHANGE]:
            return ItsmApproveMode.CounterSign.value
        return ItsmApproveMode.OrSign.value

    # fmt: off
    # MYSQL
    MYSQL_SINGLE_APPLY = TicketEnumField("MYSQL_SINGLE_APPLY", _("MySQL 单节点部署"))
    MYSQL_ADD_SLAVE = TicketEnumField("MYSQL_ADD_SLAVE", _("MySQL 添加从库"), _("集群维护"))
    MYSQL_RESTORE_SLAVE = TicketEnumField("MYSQL_RESTORE_SLAVE", _("MySQL Slave重建"), _("集群维护"))
    MYSQL_RESTORE_LOCAL_SLAVE = TicketEnumField("MYSQL_RESTORE_LOCAL_SLAVE", _("MySQL Slave原地重建"), _("集群维护"))
    MYSQL_MIGRATE_CLUSTER = TicketEnumField("MYSQL_MIGRATE_CLUSTER", _("MySQL 主从迁移"), _("集群维护"))
    MYSQL_MIGRATE_SINGLE = TicketEnumField("MYSQL_MIGRATE_SINGLE", _("MySQL 单节点迁移"), _("集群维护"))
    MYSQL_MASTER_SLAVE_SWITCH = TicketEnumField("MYSQL_MASTER_SLAVE_SWITCH", _("MySQL 主从互换"), _("集群维护"))
    MYSQL_MASTER_FAIL_OVER = TicketEnumField("MYSQL_MASTER_FAIL_OVER", _("MySQL 主库主机故障切换"), _("集群维护"))
    MYSQL_INSTANCE_FAIL_OVER = TicketEnumField("MYSQL_INSTANCE_FAIL_OVER", _("MySQL 主库实例故障切换"), _("集群维护"))
    MYSQL_HA_APPLY = TicketEnumField("MYSQL_HA_APPLY", _("MySQL 高可用部署"))
    MYSQL_HA_APPLY_QUICK_MINOR_PASS = TicketEnumField("MYSQL_HA_APPLY_QUICK_MINOR_PASS", _("MySQL 高可用部署小额绿通"), register_iam=True)  # noqa
    MYSQL_IMPORT_SQLFILE = TicketEnumField("MYSQL_IMPORT_SQLFILE", _("MySQL 变更SQL执行"), _("SQL 任务"), register_iam=True)
    MYSQL_FORCE_IMPORT_SQLFILE = TicketEnumField("MYSQL_FORCE_IMPORT_SQLFILE", _("MySQL 强制变更SQL执行"), _("SQL 任务"))  # noqa
    MYSQL_DELETE_CLEAR_DB = TicketEnumField("MYSQL_DELETE_CLEAR_DB", _("MySQL 删除清档备份库"), _("数据处理"))
    MYSQL_SEMANTIC_CHECK = TicketEnumField("MYSQL_SEMANTIC_CHECK", _("MySQL 模拟执行"))
    MYSQL_PROXY_ADD = TicketEnumField("MYSQL_PROXY_ADD", _("MySQL 添加Proxy"), _("集群维护"))
    MYSQL_PROXY_SWITCH = TicketEnumField("MYSQL_PROXY_SWITCH", _("MySQL 替换Proxy"), _("集群维护"))
    MYSQL_PROXY_REBUILD = TicketEnumField("MYSQL_PROXY_REBUILD", _("MySQL Proxy原地重建"), _("集群维护"))
    MYSQL_PROXY_CONF_CHANGE = TicketEnumField("MYSQL_PROXY_CONF_CHANGE", _("MySQL Proxy升降配"), _("集群维护"))
    MYSQL_PROXY_MIGRATE = TicketEnumField("MYSQL_PROXY_MIGRATE", _("MySQL 按集群Proxy迁移"), _("集群维护"))
    MYSQL_PROXY_MIGRATE_INS = TicketEnumField("MYSQL_PROXY_MIGRATE_INS", _("MySQL 按实例Proxy迁移"), _("集群维护"))  # noqa
    MYSQL_PROXY_REDUCE = TicketEnumField("MYSQL_PROXY_REDUCE", _("MySQL 减少Proxy"), _("集群维护"))
    MYSQL_SINGLE_DESTROY = TicketEnumField("MYSQL_SINGLE_DESTROY", _("MySQL 单节点删除"))
    MYSQL_SINGLE_ENABLE = TicketEnumField("MYSQL_SINGLE_ENABLE", _("MySQL 单节点启用"))
    MYSQL_SINGLE_DISABLE = TicketEnumField("MYSQL_SINGLE_DISABLE", _("MySQL 单节点禁用"))
    MYSQL_HA_DESTROY = TicketEnumField("MYSQL_HA_DESTROY", _("MySQL 高可用删除"))
    MYSQL_HA_DISABLE = TicketEnumField("MYSQL_HA_DISABLE", _("MySQL 高可用禁用"))
    MYSQL_HA_ENABLE = TicketEnumField("MYSQL_HA_ENABLE", _("MySQL 高可用启用"))
    MYSQL_AUTHORIZE_RULES = TicketEnumField("MYSQL_AUTHORIZE_RULES", _("MySQL 集群授权"), _("权限管理"))
    MYSQL_EXCEL_AUTHORIZE_RULES = TicketEnumField("MYSQL_EXCEL_AUTHORIZE_RULES", _("MySQL EXCEL授权"), _("权限管理"))  # noqa
    MYSQL_CLIENT_CLONE_RULES = TicketEnumField("MYSQL_CLIENT_CLONE_RULES", _("MySQL 客户端权限克隆"))
    MYSQL_INSTANCE_CLONE_RULES = TicketEnumField("MYSQL_INSTANCE_CLONE_RULES", _("MySQL DB实例权限克隆"), _("权限管理"))   # noqa
    # deprecated
    MYSQL_HA_RENAME_DATABASE = TicketEnumField("MYSQL_HA_RENAME_DATABASE", _("MySQL 高可用DB重命名"), _("集群维护"))
    MYSQL_HA_TRUNCATE_DATA = TicketEnumField("MYSQL_HA_TRUNCATE_DATA", _("MySQL 高可用清档"), _("数据处理"))
    MYSQL_HA_DB_TABLE_BACKUP = TicketEnumField("MYSQL_HA_DB_TABLE_BACKUP", _("MySQL 库表备份"), _("备份"), register_iam=True)
    MYSQL_DTS_CHECKSUM = TicketEnumField("MYSQL_DTS_CHECKSUM", _("MySQL DTS 数据校验"), _("数据处理"))
    SYNC_TO_SPIDER_CHECKSUM = TicketEnumField("SYNC_TO_SPIDER_CHECKSUM", _("同步到 spider 的数据校验"), _("数据处理"))
    MYSQL_DTS_PRECHECK = TicketEnumField("MYSQL_DTS_PRECHECK", _("MySQL DTS 迁移预检查"), _("数据处理"))
    MYSQL_CHECKSUM = TicketEnumField("MYSQL_CHECKSUM", _("MySQL 数据校验修复"), _("数据处理"))
    MYSQL_CHECKSUM_CRON = TicketEnumField("MYSQL_CHECKSUM_CRON", _("MySQL 数据校验定时任务"))
    MYSQL_PARTITION = TicketEnumField("MYSQL_PARTITION", _("MySQL 分区"), _("分区管理"))
    MYSQL_PARTITION_CRON = TicketEnumField("MYSQL_PARTITION_CRON", _("MySQL 分区定时任务"))
    MYSQL_PARTITION_V2 = TicketEnumField("MYSQL_PARTITION_V2", _("MySQL 分区v2"), _("分区管理v2"))
    MYSQL_DATA_REPAIR = TicketEnumField("MYSQL_DATA_REPAIR", _("MySQL 数据修复"))
    MYSQL_FLASHBACK = TicketEnumField("MYSQL_FLASHBACK", _("MySQL 闪回"), _("数据恢复"), register_iam=True)
    MYSQL_ROLLBACK_CLUSTER = TicketEnumField("MYSQL_ROLLBACK_CLUSTER", _("MySQL 定点构造"), _("回档"))
    MYSQL_ROLLBACK = TicketEnumField("MYSQL_ROLLBACK", _("MySQL 原地构造回档"), _("回档"))
    MYSQL_ROLLBACK_NEW_HOST = TicketEnumField("MYSQL_ROLLBACK_NEW_HOST", _("MySQL 新机构造回档"), _("回档"))
    MYSQL_ROLLBACK_SWITCH = TicketEnumField("MYSQL_ROLLBACK_SWITCH", _("MySQL 构造回档切换"), _("回档"))
    MYSQL_FIXPOINT_NEW_CLUSTER = TicketEnumField("MYSQL_FIXPOINT_NEW_CLUSTER", _("MySQL 数据构造到新集群"), _("构造"))
    MYSQL_FIXPOINT_EXIST_CLUSTER = TicketEnumField("MYSQL_FIXPOINT_EXIST_CLUSTER", _("MySQL 数据构造到已有集群"), _("构造"))
    MYSQL_HA_FULL_BACKUP = TicketEnumField("MYSQL_HA_FULL_BACKUP", _("MySQL 全库备份"), _("备份"), register_iam=True)
    MYSQL_SINGLE_TRUNCATE_DATA = TicketEnumField("MYSQL_SINGLE_TRUNCATE_DATA", _("MySQL 单节点清档"), _("数据处理"))
    MYSQL_DTS_CLUSTER_APPLY = TicketEnumField("MYSQL_DTS_CLUSTER_APPLY", _("MySQL DTS 集群部署"))
    MYSQL_DTS_CLUSTER_DESTROY = TicketEnumField("MYSQL_DTS_CLUSTER_DESTROY", _("MySQL DTS 集群销毁"))
    MYSQL_DTS_CLUSTER_REINSTALL = TicketEnumField("MYSQL_DTS_CLUSTER_REINSTALL", _("MySQL DTS 集群重装"))
    MYSQL_DTS_DATA_MIGRATE = TicketEnumField("MYSQL_DTS_DATA_MIGRATE", _("MySQL DTS 同名迁移"), _("数据处理"))
    MYSQL_DTS_DATA_MIGRATE_HETERO = TicketEnumField(
        "MYSQL_DTS_DATA_MIGRATE_HETERO", _("MySQL DTS 异构迁移"), _("数据处理")
    )
    MYSQL_DTS_DATA_MIGRATE_RENAME = TicketEnumField("MYSQL_DTS_DATA_MIGRATE_RENAME", _("MySQL DTS 库改名迁移"), _("数据处理"))
    TENDBCLUSTER_DTS_DATA_MIGRATE = TicketEnumField(
        "TENDBCLUSTER_DTS_DATA_MIGRATE", _("TenDB Cluster DTS 同名迁移"), _("数据处理")
    )
    TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME = TicketEnumField(
        "TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME", _("TenDB Cluster DTS 库改名迁移"), _("数据处理")
    )
    MYSQL_SINGLE_RENAME_DATABASE = TicketEnumField("MYSQL_SINGLE_RENAME_DATABASE", _("MySQL 单节点DB重命名"), _("集群维护"))  # noqa
    MYSQL_OPEN_AREA = TicketEnumField("MYSQL_OPEN_AREA", _("MySQL 开区"), _("克隆开区"))
    MYSQL_DATA_MIGRATE = TicketEnumField("MYSQL_DATA_MIGRATE", _("MySQL DB数据克隆"), _("克隆与开区"), register_iam=True)
    MYSQL_DUMP_DATA = TicketEnumField("MYSQL_DUMP_DATA", _("MySQL 数据导出"), _("数据处理"), register_iam=True)
    MYSQL_LOCAL_UPGRADE = TicketEnumField("MYSQL_LOCAL_UPGRADE", _("MySQL 原地升级"), _("版本升级"))
    MYSQL_MIGRATE_UPGRADE = TicketEnumField("MYSQL_MIGRATE_UPGRADE", _("MySQL 迁移升级"), _("版本升级"))
    MYSQL_SLAVE_MIGRATE_UPGRADE = TicketEnumField("MYSQL_SLAVE_MIGRATE_UPGRADE", _("MySQL Slave 迁移升级"), _("版本升级"))
    MYSQL_RO_SLAVE_UNINSTALL = TicketEnumField("MYSQL_RO_SLAVE_UNINSTALL", _("MySQL非standby slave下架"), _("集群维护")) # noqa
    MYSQL_PROXY_UPGRADE = TicketEnumField("MYSQL_PROXY_UPGRADE", _("MySQL Proxy升级"), _("版本升级"))
    MYSQL_HA_TRANSFER_TO_OTHER_BIZ = TicketEnumField("MYSQL_HA_TRANSFER_TO_OTHER_BIZ", _("MySQL集群迁移至其他业务"))  # noqa
    MYSQL_PUSH_PERIPHERAL_CONFIG = TicketEnumField("MYSQL_PUSH_PERIPHERAL_CONFIG", _("推送周边配置"))
    MYSQL_ACCOUNT_RULE_CHANGE = TicketEnumField("MYSQL_ACCOUNT_RULE_CHANGE", _("MySQL 授权规则变更"))
    MYSQL_RENAME_DATABASE = TicketEnumField("MYSQL_RENAME_DATABASE", _("MySQL DB重命名"), register_iam=True)

    MYSQL_CLONE_CLUSTER = TicketEnumField("MYSQL_CLONE_CLUSTER", _("MySQL 集群克隆"), _("集群维护"))

    # mysql autofix
    MYSQL_DBHA_AF_TODO_REGISTER = TicketEnumField("MYSQL_DBHA_AF_TODO_REGISTER", _("MySQL DBHA 故障自愈任务注册")) # noqa
    MYSQL_DBHA_AF_PROXY_REPLACE = TicketEnumField("MYSQL_DBHA_AF_PROXY_REPLACE", _("MySQL PROXY DBHA 自愈替换")) # noqa
    MYSQL_DBHA_AF_SPIDER_REPLACE = TicketEnumField("MYSQL_DBHA_AF_SPIDER_REPLACE", _("MySQL SPIDER DBHA 自愈替换")) # noqa
    MYSQL_DBHA_AF_BACKEND_REPLACE = TicketEnumField("MYSQL_DBHA_AF_BACKEND_REPLACE", _("MySQL BACKEND DBHA 自愈替换")) # noqa
    MYSQL_DBHA_AF_REMOTE_REPLACE = TicketEnumField("MYSQL_DBHA_AF_REMOTE_REPLACE", _("MySQL REMOTE DBHA 自愈替换")) # noqa
    MYSQL_DBHA_AF_REPAIR_REPLICATE = TicketEnumField("MYSQL_DBHA_AF_REPAIR_REPLICATE", _("MySQL SLAVE 同步自愈修复")) # noqa

    # mysql backup recover task
    MYSQL_ROLLBACK_EXERCISE = TicketEnumField("MYSQL_ROLLBACK_EXERCISE", _("MySQL 备份恢复演练"))

    # mysql clb
    MYSQL_CLUSTER_STANDARDIZE = TicketEnumField("MYSQL_CLUSTER_STANDARDIZE", _("MySQL 集群标准化"))
    MYSQL_ADD_CLB = TicketEnumField("MYSQL_ADD_CLB", _("MySQL 接入 CLB"))
    MYSQL_CLB_BIND_DOMAIN = TicketEnumField("MYSQL_CLB_BIND_DOMAIN", _("MySQL 主域名指向 CLB"))
    MYSQL_CLB_UNBIND_DOMAIN = TicketEnumField("MYSQL_CLB_UNBIND_DOMAIN", _("MySQL 主域名解绑 CLB"))

    # mysql proxy rescue
    MYSQL_PROXY_RESCUE = TicketEnumField("MYSQL_PROXY_RESCUE", _("MySQL Proxy灾难重建"), _("集群维护"))
    MYSQL_FAILOVER_DRILL = TicketEnumField("MYSQL_FAILOVER_DRILL", _("Mysql容灾演练"))

    # SPIDER(TenDB Cluster)
    TENDBCLUSTER_OPEN_AREA = TicketEnumField("TENDBCLUSTER_OPEN_AREA", _("TenDB Cluster 开区"), _("克隆开区"))  # noqa
    # TENDBCLUSTER_DTS_CHECKSUM = TicketEnumField("TENDBCLUSTER_DTS_CHECKSUM", _("TenDB Cluster DTS 数据校验"), _("数据处理"), register_iam=True) # noqa
    TENDBCLUSTER_CHECKSUM = TicketEnumField("TENDBCLUSTER_CHECKSUM", _("TenDB Cluster 数据校验修复"), _("数据处理"))
    TENDBCLUSTER_CHECKSUM_CRON = TicketEnumField("TENDBCLUSTER_CHECKSUM_CRON", _("TenDB Cluster 数据校验定时任务"))
    TENDBCLUSTER_DATA_REPAIR = TicketEnumField("TENDBCLUSTER_DATA_REPAIR", _("TenDB Cluster 数据修复"))  # noqa
    TENDBCLUSTER_PARTITION = TicketEnumField("TENDBCLUSTER_PARTITION", _("TenDB Cluster 分区管理"), _("分区管理"))
    TENDBCLUSTER_PARTITION_V2 = TicketEnumField("TENDBCLUSTER_PARTITION_V2", _("TenDB Cluster 分区管理v2"),
                                                _("分区管理v2"), register_iam=True)
    TENDBCLUSTER_PARTITION_CRON = TicketEnumField("TENDBCLUSTER_PARTITION_CRON", _("TenDB Cluster 分区定时任务"))  # noqa
    TENDBCLUSTER_DB_TABLE_BACKUP = TicketEnumField("TENDBCLUSTER_DB_TABLE_BACKUP", _("TenDB Cluster 库表备份"),
                                                   _("备份"), register_iam=True)
    TENDBCLUSTER_RENAME_DATABASE = TicketEnumField("TENDBCLUSTER_RENAME_DATABASE", _("TenDB Cluster 数据库重命名"),
                                                   _("SQL 任务"), register_iam=True)  # noqa
    TENDBCLUSTER_TRUNCATE_DATABASE = TicketEnumField("TENDBCLUSTER_TRUNCATE_DATABASE", _("TenDB Cluster 清档"),
                                                     _("数据处理"), register_iam=True)
    TENDBCLUSTER_MASTER_FAIL_OVER = TicketEnumField("TENDBCLUSTER_MASTER_FAIL_OVER",
                                                    _("TenDB Cluster 主库主机故障切换"), _("集群维护"))  # noqa
    TENDBCLUSTER_INSTANCE_FAIL_OVER = TicketEnumField("TENDBCLUSTER_INSTANCE_FAIL_OVER",
                                                      _("TenDB Cluster 主库实例故障切换"), _("集群维护"))  # noqa
    TENDBCLUSTER_MASTER_SLAVE_SWITCH = TicketEnumField("TENDBCLUSTER_MASTER_SLAVE_SWITCH", _("TenDB Cluster 主从互切"),
                                                       _("集群维护"))  # noqa
    TENDBCLUSTER_LOCAL_UPGRADE = TicketEnumField("TENDBCLUSTER_LOCAL_UPGRADE", _("TenDB Cluster Spider本地升级"),
                                                 _("集群维护"))  # noqa
    TENDBCLUSTER_SPIDER_UPGRADE = TicketEnumField("TENDBCLUSTER_SPIDER_UPGRADE", _("TenDB Cluster Spider迁移升级"),
                                                  _("集群维护"))  # noqa
    TENDBCLUSTER_IMPORT_SQLFILE = TicketEnumField("TENDBCLUSTER_IMPORT_SQLFILE", _("TenDB Cluster 变更SQL执行"),
                                                  _("SQL 任务"), register_iam=True)  # noqa
    TENDBCLUSTER_MIGRATE_UPGRADE = TicketEnumField("TENDBCLUSTER_MIGRATE_UPGRADE", _("TenDB Cluster 存储层迁移升级"),
                                                   _("集群维护"))  # noqa
    TENDBCLUSTER_REMOTE_UPGRADE = TicketEnumField("TENDBCLUSTER_REMOTE_UPGRADE", _("TenDB Cluster 存储层本地升级"),
                                                  _("集群维护"))  # noqa
    TENDBCLUSTER_FORCE_IMPORT_SQLFILE = TicketEnumField("TENDBCLUSTER_FORCE_IMPORT_SQLFILE",
                                                        _("TenDB Cluster 强制变更SQL执行"), _("SQL 任务"))  # noqa
    TENDBCLUSTER_DELETE_CLEAR_DB = TicketEnumField("TENDBCLUSTER_DELETE_CLEAR_DB", _("TenDB Cluster 删除清档备份库"),
                                                   _("数据处理"))  # noqa
    TENDBCLUSTER_SEMANTIC_CHECK = TicketEnumField("TENDBCLUSTER_SEMANTIC_CHECK", _("TenDB Cluster 模拟执行"))  # noqa
    TENDBCLUSTER_SCHEMA_CHECK = TicketEnumField("TENDBCLUSTER_SCHEMA_CHECK", _("TenDB Cluster 表结构校验"),
                                                _("表结构校验"))  # noqa
    TENDBCLUSTER_SCHEMA_REPAIR = TicketEnumField("TENDBCLUSTER_SCHEMA_REPAIR", _("TenDB Cluster 表结构修复"),
                                                 _("表结构修复"))  # noqa
    TENDBCLUSTER_SPIDER_ADD_NODES = TicketEnumField("TENDBCLUSTER_SPIDER_ADD_NODES", _("TenDB Cluster 扩容接入层"),
                                                    _("集群维护"))  # noqa
    TENDBCLUSTER_SPIDER_REDUCE_NODES = TicketEnumField("TENDBCLUSTER_SPIDER_REDUCE_NODES",
                                                       _("TenDB Cluster 缩容接入层"), _("集群维护"))  # noqa
    TENDBCLUSTER_SPIDER_REBUILD = TicketEnumField("TENDBCLUSTER_SPIDER_REBUILD",
                                                  _("TenDBCluster 接入层原地重建"), _("集群维护"))  # noqa
    TENDBCLUSTER_SPIDER_MNT_APPLY = TicketEnumField("TENDBCLUSTER_SPIDER_MNT_APPLY", _("TenDB Cluster 添加运维节点"),
                                                    _("运维 Spider 管理"))  # noqa
    TENDBCLUSTER_SPIDER_MNT_DESTROY = TicketEnumField("TENDBCLUSTER_SPIDER_MNT_DESTROY",
                                                      _("TenDB Cluster 下架运维节点"), _("运维 Spider 管理"))  # noqa
    TENDBCLUSTER_SPIDER_SLAVE_APPLY = TicketEnumField("TENDBCLUSTER_SPIDER_SLAVE_APPLY",
                                                      _("TenDB Cluster 部署只读接入层"), _("访问入口"))  # noqa
    TENDBCLUSTER_SPIDER_SLAVE_DESTROY = TicketEnumField("TENDBCLUSTER_SPIDER_SLAVE_DESTROY",
                                                        _("TenDB Cluster 只读接入层下架"), _("访问入口"))  # noqa
    TENDBCLUSTER_SPIDER_SWITCH_NODES = TicketEnumField("TENDBCLUSTER_SPIDER_SWITCH_NODES",
                                                       _("TenDB Cluster 替换接入层"), _("运维 Spider 管理"))  # noqa
    TENDBCLUSTER_SPIDER_LAYER_DR = TicketEnumField("TENDBCLUSTER_SPIDER_LAYER_DR",
                                                   _("TenDB Cluster 接入层灾难重建"), _("运维 Spider 管理"))  # noqa
    TENDBCLUSTER_SPIDER_CONF_UP_DOWN = TicketEnumField("TENDBCLUSTER_SPIDER_CONF_UP_DOWN",
                                                       _("TenDB Cluster 接入层升降配"), _("运维 Spider 管理"))  # noqa
    TENDBCLUSTER_RESTORE_SLAVE = TicketEnumField("TENDBCLUSTER_RESTORE_SLAVE", _("TenDB Cluster Slave重建"),
                                                 _("集群维护"))  # noqa
    TENDBCLUSTER_RESTORE_LOCAL_SLAVE = TicketEnumField("TENDBCLUSTER_RESTORE_LOCAL_SLAVE",
                                                       _("TenDB Cluster Slave原地重建"), _("集群维护"))  # noqa
    TENDBCLUSTER_MIGRATE_CLUSTER = TicketEnumField("TENDBCLUSTER_MIGRATE_CLUSTER", _("TenDB Cluster 主从迁移"),
                                                   _("集群维护"))  # noqa
    TENDBCLUSTER_APPLY = TicketEnumField("TENDBCLUSTER_APPLY", _("TenDB Cluster 集群部署"), register_iam=True)
    TENDBCLUSTER_ENABLE = TicketEnumField("TENDBCLUSTER_ENABLE", _("TenDB Cluster 集群启用"))
    TENDBCLUSTER_DISABLE = TicketEnumField("TENDBCLUSTER_DISABLE", _("TenDB Cluster 集群禁用"))
    TENDBCLUSTER_DESTROY = TicketEnumField("TENDBCLUSTER_DESTROY", _("TenDB Cluster 集群销毁"), _("集群管理"))
    TENDBCLUSTER_TEMPORARY_DESTROY = TicketEnumField("TENDBCLUSTER_TEMPORARY_DESTROY", _("TenDB Cluster 临时集群销毁"),
                                                     _("集群管理"))  # noqa
    TENDBCLUSTER_NODE_REBALANCE = TicketEnumField("TENDBCLUSTER_NODE_REBALANCE", _("TenDB Cluster 集群容量变更"),
                                                  _("集群维护"))  # noqa
    TENDBCLUSTER_FULL_BACKUP = TicketEnumField("TENDBCLUSTER_FULL_BACKUP", _("TenDB Cluster 全库备份"), _("备份"))
    TENDBCLUSTER_ROLLBACK_CLUSTER = TicketEnumField("TENDBCLUSTER_ROLLBACK_CLUSTER", _("TenDB Cluster 定点构造"),
                                                    _("回档"))  # noqa
    TENDBCLUSTER_ROLLBACK = TicketEnumField("TENDBCLUSTER_ROLLBACK", _("TENDBCLUSTER 原地构造回档"), _("回档"))
    TENDBCLUSTER_ROLLBACK_NEW_HOST = TicketEnumField("TENDBCLUSTER_ROLLBACK_NEW_HOST", _("TENDBCLUSTER 新机构造回档"), _("回档")) # noqa
    TENDBCLUSTER_ROLLBACK_SWITCH = TicketEnumField("TENDBCLUSTER_ROLLBACK_SWITCH", _("TENDBCLUSTER 构造回档切换"), _("回档")) # noqa
    TENDBCLUSTER_FIXPOINT_NEW = TicketEnumField("TENDBCLUSTER_FIXPOINT_NEW", _("TENDBCLUSTER 数据构造到新集群"),
                                                _("构造"))
    TENDBCLUSTER_FIXPOINT_EXIST = TicketEnumField("TENDBCLUSTER_FIXPOINT_EXIST", _("TENDBCLUSTER 数据构造到已有集群"),
                                                  _("构造"))
    TENDBCLUSTER_FLASHBACK = TicketEnumField("TENDBCLUSTER_FLASHBACK", _("TenDB Cluster 闪回"), _("回档"), register_iam=True)
    TENDBCLUSTER_CLIENT_CLONE_RULES = TicketEnumField("TENDBCLUSTER_CLIENT_CLONE_RULES",
                                                      _("TenDB Cluster 客户端权限克隆"), _("权限管理"))  # noqa
    TENDBCLUSTER_INSTANCE_CLONE_RULES = TicketEnumField("TENDBCLUSTER_INSTANCE_CLONE_RULES",
                                                        _("TenDB Cluster DB实例权限克隆"), _("权限管理"))  # noqa
    TENDBCLUSTER_AUTHORIZE_RULES = TicketEnumField("TENDBCLUSTER_AUTHORIZE_RULES", _("TenDB Cluster 授权"),
                                                   _("权限管理"))
    TENDBCLUSTER_EXCEL_AUTHORIZE_RULES = TicketEnumField("TENDBCLUSTER_EXCEL_AUTHORIZE_RULES",
                                                         _("TenDB Cluster EXCEL授权"), _("权限管理"))  # noqa
    TENDBCLUSTER_CLUSTER_STANDARDIZE = TicketEnumField("TENDBCLUSTER_CLUSTER_STANDARDIZE",
                                                       _("TenDB Cluster 集群标准化"))  # noqa
    TENDBCLUSTER_APPEND_DEPLOY_CTL = TicketEnumField("TENDBCLUSTER_APPEND_DEPLOY_CTL", _("TenDB Cluster 追加部署中控"))  # noqa
    TENDBCLUSTER_DATA_MIGRATE = TicketEnumField("TENDBCLUSTER_DATA_MIGRATE", _("TenDB Cluster DB克隆"), _("数据处理"), register_iam=True)  # noqa
    TENDBCLUSTER_DUMP_DATA = TicketEnumField("TENDBCLUSTER_DUMP_DATA", _("TenDB Cluster 数据导出"), _("数据处理"), register_iam=True)
    TENDBCLUSTER_ACCOUNT_RULE_CHANGE = TicketEnumField("TENDBCLUSTER_ACCOUNT_RULE_CHANGE",
                                                       _("TenDB Cluster 授权规则变更"))  # noqa
    TENDBCLUSTER_ADD_CLB = TicketEnumField("TENDBCLUSTER_ADD_CLB", _("TenDB Cluster 接入 CLB"))
    TENDBCLUSTER_CLB_BIND_DOMAIN = TicketEnumField("TENDBCLUSTER_CLB_BIND_DOMAIN",
                                                   _("TenDB Cluster 主域名指向 CLB"))  # noqa
    TENDBCLUSTER_CLB_UNBIND_DOMAIN = TicketEnumField("TENDBCLUSTER_CLB_UNBIND_DOMAIN",
                                                     _("TenDB Cluster 主域名解绑 CLB"))  # noqa
    TENDBCLUSTER_TDBCTL_UPGRADE = TicketEnumField("TENDBCLUSTER_TDBCTL_UPGRADE", _("TenDB Cluster TDBCTL 升级"),
                                                  _("集群维护"))  # noqa
    # Tbinlogdumper
    TBINLOGDUMPER_INSTALL = TicketEnumField("TBINLOGDUMPER_INSTALL", _("TBINLOGDUMPER 上架"))
    TBINLOGDUMPER_REDUCE_NODES = TicketEnumField("TBINLOGDUMPER_REDUCE_NODES", _("TBINLOGDUMPER 下架"))  # noqa
    TBINLOGDUMPER_SWITCH_NODES = TicketEnumField("TBINLOGDUMPER_SWITCH_NODES", _("TBINLOGDUMPER 切换"))  # noqa
    TBINLOGDUMPER_DISABLE_NODES = TicketEnumField("TBINLOGDUMPER_DISABLE_NODES", _("TBINLOGDUMPER 禁用"))  # noqa
    TBINLOGDUMPER_ENABLE_NODES = TicketEnumField("TBINLOGDUMPER_ENABLE_NODES", _("TBINLOGDUMPER 启用"))  # noqa

    # SQLServer
    SQLSERVER_SINGLE_APPLY = TicketEnumField("SQLSERVER_SINGLE_APPLY", _("SQLServer 单节点部署"))
    SQLSERVER_HA_APPLY = TicketEnumField("SQLSERVER_HA_APPLY", _("SQLServer 高可用部署"))
    SQLSERVER_IMPORT_SQLFILE = TicketEnumField("SQLSERVER_IMPORT_SQLFILE", _("SQLServer SQL导入执行"), _("变更SQL执行")) # noqa
    SQLSERVER_BACKUP_DBS = TicketEnumField("SQLSERVER_BACKUP_DBS", _("SQLServer 库表备份"), _("备份"), register_iam=True)
    SQLSERVER_CLEAR_DBS = TicketEnumField("SQLSERVER_CLEAR_DBS", _("SQLServer 清档"), _("数据处理"), register_iam=True)
    SQLSERVER_DESTROY = TicketEnumField("SQLSERVER_DESTROY", _("SQLServer 集群卸载"), _("集群管理"), register_iam=True)
    SQLSERVER_DISABLE = TicketEnumField("SQLSERVER_DISABLE", _("SQLServer 集群禁用"))
    SQLSERVER_ENABLE = TicketEnumField("SQLSERVER_ENABLE", _("SQLServer 集群启用"))
    SQLSERVER_DBRENAME = TicketEnumField("SQLSERVER_DBRENAME", _("SQLServer DB重命名"), _("集群维护"), register_iam=True)
    SQLSERVER_MASTER_SLAVE_SWITCH = TicketEnumField("SQLSERVER_MASTER_SLAVE_SWITCH", _("SQLServer 主从互切"),
                                                    _("集群维护"))  # noqa
    SQLSERVER_CLUSTER_MIGRATE = TicketEnumField("SQLSERVER_CLUSTER_MIGRATE", _("SQLServer 集群迁移"),
                                                _("集群维护"))  # noqa
    SQLSERVER_HOST_MIGRATE = TicketEnumField("SQLSERVER_HOST_MIGRATE", _("SQLServer 整机迁移"), _("集群维护"))  # noqa
    SQLSERVER_MASTER_FAIL_OVER = TicketEnumField("SQLSERVER_MASTER_FAIL_OVER", _("SQLServer 主库故障切换"),
                                                 _("集群维护"))
    SQLSERVER_RESTORE_LOCAL_SLAVE = TicketEnumField("SQLSERVER_RESTORE_LOCAL_SLAVE", _("SQLServer 原地重建"), _("集群维护"))  # noqa
    SQLSERVER_RESTORE_SLAVE = TicketEnumField("SQLSERVER_RESTORE_SLAVE", _("SQLServer 新机重建"), _("集群维护"))
    SQLSERVER_ADD_SLAVE = TicketEnumField("SQLSERVER_ADD_SLAVE", _("SQLServer 添加从库"), _("集群维护"))
    SQLSERVER_RESET = TicketEnumField("SQLSERVER_RESET", _("SQLServer 集群重置"), _("集群维护"))
    SQLSERVER_FULL_MIGRATE = TicketEnumField("SQLSERVER_FULL_MIGRATE", _("SQLServer 全备迁移"), _("数据处理"))
    SQLSERVER_INCR_MIGRATE = TicketEnumField("SQLSERVER_INCR_MIGRATE", _("SQLServer 增量迁移"), _("数据处理"))
    SQLSERVER_ROLLBACK = TicketEnumField("SQLSERVER_ROLLBACK", _("SQLServer 定点构造"), _("数据处理"), register_iam=True)
    SQLSERVER_ROLLBACK_LOCAL = TicketEnumField("SQLSERVER_ROLLBACK_LOCAL", _("SQLServer 原地回档"), _("数据处理"))
    SQLSERVER_AUTHORIZE_RULES = TicketEnumField("SQLSERVER_AUTHORIZE_RULES", _("SQLServer 集群授权"), _("权限管理"))
    SQLSERVER_EXCEL_AUTHORIZE_RULES = TicketEnumField("SQLSERVER_EXCEL_AUTHORIZE_RULES", _("SQLServer EXCEL授权"),
                                                      _("权限管理"))  # noqa
    SQLSERVER_BUILD_DB_SYNC = TicketEnumField("SQLSERVER_BUILD_DB_SYNC", _("SQLServer DB建立同步"))
    SQLSERVER_MODIFY_STATUS = TicketEnumField("SQLSERVER_MODIFY_STATUS", _("SQLServer 修改故障实例状态"))
    SQLSERVER_DATA_EXPORT = TicketEnumField("SQLSERVER_DATA_EXPORT", _("SQLServer 数据导出"), _("数据处理"), register_iam=True)

    # REDIS
    REDIS_PLUGIN_CREATE_CLB = TicketEnumField("REDIS_PLUGIN_CREATE_CLB", _("Redis 创建CLB"), _("集群管理"))
    REDIS_PLUGIN_DELETE_CLB = TicketEnumField("REDIS_PLUGIN_DELETE_CLB", _("Redis 删除CLB"), _("集群管理"))
    REDIS_PLUGIN_DNS_BIND_CLB = TicketEnumField("REDIS_PLUGIN_DNS_BIND_CLB", _("Redis 域名绑定CLB"), _("集群管理"))
    REDIS_PLUGIN_DNS_UNBIND_CLB = TicketEnumField("REDIS_PLUGIN_DNS_UNBIND_CLB", _("Redis 域名解绑CLB"), _("集群管理")) # noqa
    REDIS_PLUGIN_CREATE_POLARIS = TicketEnumField("REDIS_PLUGIN_CREATE_POLARIS", _("Redis 创建Polaris"), _("集群管理")) # noqa
    REDIS_PLUGIN_DELETE_POLARIS = TicketEnumField("REDIS_PLUGIN_DELETE_POLARIS", _("Redis 删除Polaris"), _("集群管理")) # noqa
    REDIS_SINGLE_APPLY = TicketEnumField("REDIS_SINGLE_APPLY", _("Redis 单节点部署"))
    REDIS_INS_APPLY = TicketEnumField("REDIS_INS_APPLY", _("Redis 主从节点部署"))
    REDIS_CLUSTER_APPLY = TicketEnumField("REDIS_CLUSTER_APPLY", _("Redis 集群部署"), _("集群管理"), register_iam=True)
    REDIS_KEYS_EXTRACT = TicketEnumField("REDIS_KEYS_EXTRACT", _("Redis 提取 Key"), _("集群管理"), register_iam=True)
    REDIS_KEYS_DELETE = TicketEnumField("REDIS_KEYS_DELETE", _("Redis 删除 key"), _("集群管理"), register_iam=True)
    REDIS_BACKUP_AUTO = TicketEnumField("REDIS_BACKUP_AUTO", _("Redis 自动提交备份单据"))
    REDIS_BACKUP = TicketEnumField("REDIS_BACKUP", _("Redis 集群备份"), _("集群管理"))
    REDIS_PROXY_OPEN = TicketEnumField("REDIS_PROXY_OPEN", _("Redis 集群启用"))
    REDIS_PROXY_CLOSE = TicketEnumField("REDIS_PROXY_CLOSE", _("Redis 集群禁用"))
    REDIS_INSTANCE_OPEN = TicketEnumField("REDIS_INSTANCE_OPEN", _("Redis 主从启用"))
    REDIS_INSTANCE_CLOSE = TicketEnumField("REDIS_INSTANCE_CLOSE", _("Redis 主从禁用"))
    REDIS_DESTROY = TicketEnumField("REDIS_DESTROY", _("Redis 集群删除"), _("集群管理"), register_iam=True)
    REDIS_INSTANCE_DESTROY = TicketEnumField("REDIS_INSTANCE_DESTROY", _("Redis 主从集群删除"), _("集群管理"), register_iam=True) # noqa
    REDIS_PURGE = TicketEnumField("REDIS_PURGE", _("Redis 集群清档"), _("集群管理"))
    REDIS_PROXY_KICKOFF = TicketEnumField("REDIS_PROXY_KICKOFF", _("Redis 集群Proxy剔除"), _("集群管理"))
    REDIS_PROXY_FIX = TicketEnumField("REDIS_PROXY_FIX", _("Redis 集群Proxy恢复"), _("集群管理"))

    REDIS_CHANGE_BIZ = TicketEnumField("REDIS_CHANGE_BIZ", _("Redis 集群业务变更"), _("集群维护"))
    REDIS_SCALE_UPDOWN = TicketEnumField("REDIS_SCALE_UPDOWN", _("Redis 集群容量变更"), _("集群维护"))
    REDIS_CLUSTER_CUTOFF = TicketEnumField("REDIS_CLUSTER_CUTOFF", _("Redis 整机替换"), _("集群维护"))
    REDIS_CLUSTER_AUTOFIX = TicketEnumField("REDIS_CLUSTER_AUTOFIX", _("Redis 故障自愈"), _("集群维护"))
    REDIS_CLUSTER_INSTANCE_SHUTDOWN = TicketEnumField("REDIS_CLUSTER_INSTANCE_SHUTDOWN", _("Redis 故障自愈-实例下架"),
                                                      _("集群维护"))  # noqa
    REDIS_MASTER_SLAVE_SWITCH = TicketEnumField("REDIS_MASTER_SLAVE_SWITCH", _("Redis 主从切换"), _("集群维护"))
    REDIS_PROXY_SCALE_UP = TicketEnumField("REDIS_PROXY_SCALE_UP", _("Redis Proxy扩容"), _("集群维护"))
    REDIS_PROXY_SCALE_DOWN = TicketEnumField("REDIS_PROXY_SCALE_DOWN", _("Redis Proxy缩容"), _("集群维护"))
    REDIS_ADD_DTS_SERVER = TicketEnumField("REDIS_ADD_DTS_SERVER", _("Redis 新增DTS SERVER"))
    REDIS_REMOVE_DTS_SERVER = TicketEnumField("REDIS_REMOVE_DTS_SERVER", _("Redis 删除DTS SERVER"))
    REDIS_DATA_STRUCTURE = TicketEnumField("REDIS_DATA_STRUCTURE", _("Redis 集群数据构造"), _("数据构造"))
    REDIS_DATA_STRUCTURE_TASK_DELETE = TicketEnumField("REDIS_DATA_STRUCTURE_TASK_DELETE", _("Redis 数据构造记录删除"),
                                                       _("数据构造"), register_iam=True)  # noqa
    REDIS_ROLLBACK = TicketEnumField("REDIS_ROLLBACK", _("Redis 备份恢复"), _("数据构造"), register_iam=True)
    REDIS_CLUSTER_SHARD_NUM_UPDATE = TicketEnumField("REDIS_CLUSTER_SHARD_NUM_UPDATE", _("Redis 集群分片数变更"),
                                                     _("集群维护"))
    REDIS_CLUSTER_TYPE_UPDATE = TicketEnumField("REDIS_CLUSTER_TYPE_UPDATE", _("Redis 集群类型变更"), _("集群维护"))
    REDIS_CLUSTER_DATA_COPY = TicketEnumField("REDIS_CLUSTER_DATA_COPY", _("Redis 集群数据复制"), _("数据传输"))
    REDIS_CLUSTER_ROLLBACK_DATA_COPY = TicketEnumField("REDIS_CLUSTER_ROLLBACK_DATA_COPY", _("Redis 构造实例数据回写"),
                                                       _("数据构造"))  # noqa
    REDIS_DATACOPY_CHECK_REPAIR = TicketEnumField("REDIS_DATACOPY_CHECK_REPAIR", _("Redis 数据校验与修复"))
    REDIS_SHARD_ADD = TicketEnumField("REDIS_SHARD_ADD", _("Redis 增加分片数"), _("集群维护"))
    REDIS_SHARD_REDUCE = TicketEnumField("REDIS_SHARD_REDUCE", _("Redis 减少分片数"), _("集群维护"))
    REDIS_CLUSTER_ADD_SLAVE = TicketEnumField("REDIS_CLUSTER_ADD_SLAVE", _("Redis 重建从库"), _("集群维护"))
    REDIS_DTS_ONLINE_SWITCH = TicketEnumField("REDIS_DTS_ONLINE_SWITCH", _("Redis DTS在线切换"))
    REDIS_TENDIS_META_MITRATE = TicketEnumField("REDIS_TENDIS_META_MITRATE", _("Redis 数据迁移"))
    REDIS_SLOTS_MIGRATE = TicketEnumField("REDIS_SLOTS_MIGRATE", _("Redis slots 迁移"))
    REDIS_VERSION_UPDATE_ONLINE = TicketEnumField("REDIS_VERSION_UPDATE_ONLINE", _("Redis 集群版本升级"))  # noqa
    REDIS_CLUSTER_REINSTALL_DBMON = TicketEnumField("REDIS_CLUSTER_REINSTALL_DBMON", _("REDIS 集群标准化"))  # noqa
    REDIS_PREDIXY_CONFIG_SERVERS_REWRITE = TicketEnumField("REDIS_PREDIXY_CONFIG_SERVERS_REWRITE", _("predixy配置重写"))  # noqa
    REDIS_CLUSTER_PROXYS_UPGRADE = TicketEnumField("REDIS_CLUSTER_PROXYS_UPGRADE", _("Redis 集群proxys版本升级"))  # noqa
    REDIS_DIRTY_MACHINE_CLEAR = TicketEnumField("REDIS_DIRTY_MACHINE_CLEAR", _("Redis脏机清理"))
    REDIS_CLUSTER_STORAGES_CLI_CONNS_KILL = TicketEnumField("REDIS_CLUSTER_STORAGES_CLI_CONNS_KILL",
                                                            _("Redis 集群存储层cli连接kill"))  # noqa
    REDIS_CLUSTER_RENAME_DOMAIN = TicketEnumField("REDIS_CLUSTER_RENAME_DOMAIN", _("Redis集群域名重命名"),
                                                  _("集群维护"))
    REDIS_CLUSTER_MAXMEMORY_SET = TicketEnumField("REDIS_CLUSTER_MAXMEMORY_SET", _("Redis 集群设置maxmemory"))  # noqa
    REDIS_CLUSTER_LOAD_MODULES = TicketEnumField("REDIS_CLUSTER_LOAD_MODULES", _("Redis 集群安装modules"))  # noqa
    REDIS_TENDISPLUS_LIGHTNING_DATA = TicketEnumField("REDIS_TENDISPLUS_LIGHTNING_DATA", _("Tendisplus闪电导入数据"),
                                                      _("集群维护"))  # noqa
    REDIS_CLUSTER_INS_MIGRATE = TicketEnumField("REDIS_CLUSTER_INS_MIGRATE", _("Redis 集群指定实例迁移"), _("集群管理"))
    REDIS_SINGLE_INS_MIGRATE = TicketEnumField("REDIS_SINGLE_INS_MIGRATE", _("Redis 主从指定实例迁移"), _("集群管理"))
    REDIS_HOT_KEY_ANALYSIS = TicketEnumField("REDIS_HOT_KEY_ANALYSIS", _("Redis 热key分析"), _("集群管理"), register_iam=True)
    REDIS_KEYSTAT = TicketEnumField("REDIS_KEYSTAT", _("Redis 内存分析"), _("集群管理"), register_iam=True)
    # deprecated: 角色检查已并入 REDIS_CONF_CHECK, 保留枚举以兼容历史流程记录
    REDIS_ROLE_CHECK = TicketEnumField("REDIS_ROLE_CHECK", _("Redis 角色检查"))
    REDIS_CONF_CHECK = TicketEnumField("REDIS_CONF_CHECK", _("Redis 配置检查"))
    REDIS_ENTRY_CHECK = TicketEnumField("REDIS_ENTRY_CHECK", _("Redis 入口一致性检查"))
    REDIS_FAILOVER_DRILL = TicketEnumField("REDIS_FAILOVER_DRILL", _("Redis 容灾演练"))
    REDIS_ROLLBACK_EXERCISE = TicketEnumField("REDIS_ROLLBACK_EXERCISE", _("Redis 回档演练"))
    REDIS_PROXY_FAST_RECOVER = TicketEnumField("REDIS_PROXY_FAST_RECOVER", _("Redis Proxy剔除和修复"), _("集群维护"))

    # 大数据
    KAFKA_APPLY = TicketEnumField("KAFKA_APPLY", _("Kafka 集群部署"))
    KAFKA_SCALE_UP = TicketEnumField("KAFKA_SCALE_UP", _("Kafka 集群扩容"), _("集群管理"))
    KAFKA_SHRINK = TicketEnumField("KAFKA_SHRINK", _("Kafka 集群缩容"), _("集群管理"))
    KAFKA_REBOOT = TicketEnumField("KAFKA_REBOOT", _("Kafka 实例重启"), _("集群管理"))
    KAFKA_REPLACE = TicketEnumField("KAFKA_REPLACE", _("Kafka 集群替换"), _("集群管理"))
    KAFKA_ENABLE = TicketEnumField("KAFKA_ENABLE", _("Kafka 集群启用"))
    KAFKA_DISABLE = TicketEnumField("KAFKA_DISABLE", _("Kafka 集群禁用"))
    KAFKA_DESTROY = TicketEnumField("KAFKA_DESTROY", _("Kafka 集群删除"), _("集群管理"))
    KAFKA_REBALANCE = TicketEnumField("KAFKA_REBALANCE", _("Kafka Topic 均衡"), _("集群管理"))

    HDFS_APPLY = TicketEnumField("HDFS_APPLY", _("HDFS 集群部署"))
    HDFS_SCALE_UP = TicketEnumField("HDFS_SCALE_UP", _("HDFS 集群扩容"), _("集群管理"))
    HDFS_SHRINK = TicketEnumField("HDFS_SHRINK", _("HDFS 集群缩容"), _("集群管理"))
    HDFS_REBOOT = TicketEnumField("HDFS_REBOOT", _("HDFS 实例重启"), _("集群管理"))
    HDFS_REPLACE = TicketEnumField("HDFS_REPLACE", _("HDFS 集群替换"), _("集群管理"))
    HDFS_ENABLE = TicketEnumField("HDFS_ENABLE", _("HDFS 集群启用"))
    HDFS_DISABLE = TicketEnumField("HDFS_DISABLE", _("HDFS 集群禁用"))
    HDFS_DESTROY = TicketEnumField("HDFS_DESTROY", _("HDFS 集群删除"), _("集群管理"))

    ES_APPLY = TicketEnumField("ES_APPLY", _("ES 集群部署"))
    ES_SCALE_UP = TicketEnumField("ES_SCALE_UP", _("ES 集群扩容"), _("集群管理"))
    ES_SHRINK = TicketEnumField("ES_SHRINK", _("ES 集群缩容"), _("集群管理"))
    ES_REBOOT = TicketEnumField("ES_REBOOT", _("ES 实例重启"), _("集群管理"))
    ES_REPLACE = TicketEnumField("ES_REPLACE", _("ES 集群替换"), _("集群管理"))
    ES_ENABLE = TicketEnumField("ES_ENABLE", _("ES 集群启用"))
    ES_DISABLE = TicketEnumField("ES_DISABLE", _("ES 集群禁用"))
    ES_DESTROY = TicketEnumField("ES_DESTROY", _("ES 集群删除"), _("集群管理"))
    ES_CREATE_CLB = TicketEnumField("ES_CREATE_CLB", _("ES 创建CLB"), _("集群管理"))
    ES_DELETE_CLB = TicketEnumField("ES_DELETE_CLB", _("ES 删除CLB"), _("集群管理"))
    ES_DNS_BIND_CLB = TicketEnumField("ES_DNS_BIND_CLB", _("ES 域名绑定CLB"), _("集群管理"))
    ES_DNS_UNBIND_CLB = TicketEnumField("ES_DNS_UNBIND_CLB", _("ES 域名解绑CLB"), _("集群管理"))
    ES_CREATE_POLARIS = TicketEnumField("ES_CREATE_POLARIS", _("ES 创建Polaris"), _("集群管理"))
    ES_DELETE_POLARIS = TicketEnumField("ES_DELETE_POLARIS", _("ES 删除Polaris"), _("集群管理"))

    PULSAR_APPLY = TicketEnumField("PULSAR_APPLY", _("Pulsar 集群部署"))
    PULSAR_SCALE_UP = TicketEnumField("PULSAR_SCALE_UP", _("Pulsar 集群扩容"), _("集群管理"))
    PULSAR_SHRINK = TicketEnumField("PULSAR_SHRINK", _("Pulsar 集群缩容"), _("集群管理"))
    PULSAR_REBOOT = TicketEnumField("PULSAR_REBOOT", _("Pulsar 实例重启"), _("集群管理"))
    PULSAR_REPLACE = TicketEnumField("PULSAR_REPLACE", _("Pulsar 集群替换"), _("集群管理"))
    PULSAR_ENABLE = TicketEnumField("PULSAR_ENABLE", _("Pulsar 集群启用"))
    PULSAR_DISABLE = TicketEnumField("PULSAR_DISABLE", _("Pulsar 集群禁用"))
    PULSAR_DESTROY = TicketEnumField("PULSAR_DESTROY", _("Pulsar 集群删除"), _("集群管理"))

    # TODO: 暂时屏蔽对influxdb的鉴权
    INFLUXDB_APPLY = TicketEnumField("INFLUXDB_APPLY", _("InfluxDB 实例部署"), _("实例管理"))
    INFLUXDB_REBOOT = TicketEnumField("INFLUXDB_REBOOT", _("InfluxDB 实例重启"), _("实例管理"))
    INFLUXDB_ENABLE = TicketEnumField("INFLUXDB_ENABLE", _("InfluxDB 实例启用"))
    INFLUXDB_DISABLE = TicketEnumField("INFLUXDB_DISABLE", _("InfluxDB 实例禁用"))
    INFLUXDB_DESTROY = TicketEnumField("INFLUXDB_DESTROY", _("InfluxDB 实例删除"), _("实例管理"))
    INFLUXDB_REPLACE = TicketEnumField("INFLUXDB_REPLACE", _("InfluxDB 实例替换"), _("实例管理"))

    DORIS_APPLY = TicketEnumField("DORIS_APPLY", _("Doris 集群部署"))
    DORIS_SCALE_UP = TicketEnumField("DORIS_SCALE_UP", _("Doris 集群扩容"), _("集群管理"))
    DORIS_SHRINK = TicketEnumField("DORIS_SHRINK", _("Doris 集群缩容"), _("集群管理"))
    DORIS_REBOOT = TicketEnumField("DORIS_REBOOT", _("Doris 实例重启"), _("集群管理"))
    DORIS_REPLACE = TicketEnumField("DORIS_REPLACE", _("Doris 集群替换"), _("集群管理"))
    DORIS_ENABLE = TicketEnumField("DORIS_ENABLE", _("Doris 集群启用"))
    DORIS_DISABLE = TicketEnumField("DORIS_DISABLE", _("Doris 集群禁用"))
    DORIS_DESTROY = TicketEnumField("DORIS_DESTROY", _("Doris 集群删除"), _("集群管理"))
    DORIS_UPGRADE = TicketEnumField("DORIS_UPGRADE", _("Doris 集群升级"), _("集群管理"))

    # Riak
    RIAK_CLUSTER_APPLY = TicketEnumField("RIAK_CLUSTER_APPLY", _("Riak 集群部署"))
    RIAK_CLUSTER_SCALE_OUT = TicketEnumField("RIAK_CLUSTER_SCALE_OUT", _("Riak 集群扩容"), _("集群管理"))
    RIAK_CLUSTER_SCALE_IN = TicketEnumField("RIAK_CLUSTER_SCALE_IN", _("Riak 集群缩容"), _("集群管理"))
    RIAK_CLUSTER_DESTROY = TicketEnumField("RIAK_CLUSTER_DESTROY", _("Riak 集群销毁"), _("集群管理"), register_iam=True)
    RIAK_CLUSTER_ENABLE = TicketEnumField("RIAK_CLUSTER_ENABLE", _("Riak 集群启用"))
    RIAK_CLUSTER_DISABLE = TicketEnumField("RIAK_CLUSTER_DISABLE", _("Riak 集群禁用"))
    RIAK_CLUSTER_REBOOT = TicketEnumField("RIAK_CLUSTER_REBOOT", _("Riak 集群节点重启"), _("集群管理"))
    RIAK_CLUSTER_MIGRATE = TicketEnumField("RIAK_CLUSTER_MIGRATE", _("Riak 集群迁移"), _("集群管理"))

    # MONGODB
    MONGODB_REPLICASET_APPLY = TicketEnumField("MONGODB_REPLICASET_APPLY", _("MongoDB 副本集集群部署"))  # noqa
    MONGODB_SHARD_APPLY = TicketEnumField("MONGODB_SHARD_APPLY", _("MongoDB 分片集群部署"), _("集群管理"))  # noqa
    MONGODB_PLUGIN_CREATE_CLB = TicketEnumField("MONGODB_PLUGIN_CREATE_CLB", _("MongoDB 创建CLB"), _("集群管理"))
    MONGODB_PLUGIN_DELETE_CLB = TicketEnumField("MONGODB_PLUGIN_DELETE_CLB", _("MongoDB 删除CLB"), _("集群管理"))
    MONGODB_EXEC_SCRIPT_APPLY = TicketEnumField("MONGODB_EXEC_SCRIPT_APPLY", _("MongoDB 变更脚本执行"), _("脚本任务"))
    MONGODB_REMOVE_NS = TicketEnumField("MONGODB_REMOVE_NS", _("MongoDB 清档"), _("数据处理"))
    MONGODB_FULL_BACKUP = TicketEnumField("MONGODB_FULL_BACKUP", _("MongoDB 全库备份"), _("备份"), register_iam=True)
    MONGODB_BACKUP = TicketEnumField("MONGODB_BACKUP", _("MongoDB 库表备份"), _("备份"), register_iam=True)
    MONGODB_DATA_EXPORT = TicketEnumField("MONGODB_DATA_EXPORT", _("MongoDB 数据导出"), _("数据处理"))
    MONGODB_DATA_MIGRATE = TicketEnumField("MONGODB_DATA_MIGRATE", _("MongoDB 数据迁移"), _("数据处理"))
    MONGODB_DTS = TicketEnumField("MONGODB_DTS", _("MongoDB DTS 同步"), _("数据处理"))
    MONGODB_DTS_CLEANUP = TicketEnumField("MONGODB_DTS_CLEANUP", _("MongoDB DTS 清理"), _("数据处理"))
    MONGODB_ADD_MONGOS = TicketEnumField("MONGODB_ADD_MONGOS", _("MongoDB 扩容接入层"), _("集群维护"))

    MONGODB_REDUCE_MONGOS = TicketEnumField("MONGODB_REDUCE_MONGOS", _("MongoDB 缩容接入层"), _("集群维护"))
    MONGODB_ADD_SHARD = TicketEnumField("MONGODB_ADD_SHARD", _("MongoDB 分片集群增加分片"), _("集群维护"))
    MONGODB_REDUCE_SHARD = TicketEnumField("MONGODB_REDUCE_SHARD", _("MongoDB 分片集群减少分片"), _("集群维护"))
    MONGODB_SHARD_ADD_SHARD_NODES = TicketEnumField("MONGODB_SHARD_ADD_SHARD_NODES",
                                                    _("MongoDB 扩容分片集群shard节点数"), _("集群维护"))  # noqa
    MONGODB_REPLICA_ADD_SHARD_NODES = TicketEnumField("MONGODB_REPLICA_ADD_SHARD_NODES",
                                                      _("MongoDB 扩容副本集集群shard节点数"), _("集群维护"))  # noqa
    MONGODB_SHARD_CUTOFF = TicketEnumField("MONGODB_SHARD_CUTOFF", _("MongoDB 分片集群整机替换"), _("集群维护"))
    MONGODB_REPLICASET_CUTOFF = TicketEnumField("MONGODB_REPLICASET_CUTOFF", _("MongoDB 副本集整机替换"), _("集群维护"))
    MONGODB_ADD_SHARD_NODES = TicketEnumField("MONGODB_ADD_SHARD_NODES", _("MongoDB 扩容shard节点数"), _("集群维护"))
    MONGODB_REPLICASET_MIGRATE = TicketEnumField("MONGODB_REPLICASET_MIGRATE", _("MongoDB 副本集集群迁移"), _("回档"))
    MONGODB_SHARD_MIGRATE = TicketEnumField("MONGODB_SHARD_MIGRATE", _("MongoDB 分片集群迁移"), _("回档"))
    MONGODB_REDUCE_SHARD_NODES = TicketEnumField("MONGODB_REDUCE_SHARD_NODES", _("MongoDB 缩容shard节点数"),
                                                 _("集群维护"))  # noqa
    MONGODB_SCALE_UPDOWN = TicketEnumField("MONGODB_SCALE_UPDOWN", _("MongoDB 集群容量变更"), _("集群维护"))
    MONGODB_ENABLE = TicketEnumField("MONGODB_ENABLE", _("MongoDB 集群启用"))
    MONGODB_INSTANCE_RELOAD = TicketEnumField("MONGODB_INSTANCE_RELOAD", _("MongoDB 实例重启"), _("集群维护"))
    MONGODB_DISABLE = TicketEnumField("MONGODB_DISABLE", _("MongoDB 集群禁用"))
    MONGODB_DESTROY = TicketEnumField("MONGODB_DESTROY", _("MongoDB 集群删除"), _("集群管理"), register_iam=True)
    MONGODB_CUTOFF = TicketEnumField("MONGODB_CUTOFF", _("MongoDB 整机替换"), _("集群维护"))
    MONGODB_AUTHORIZE_RULES = TicketEnumField("MONGODB_AUTHORIZE_RULES", _("MongoDB 授权"), _("权限管理"))
    MONGODB_EXCEL_AUTHORIZE_RULES = TicketEnumField("MONGODB_EXCEL_AUTHORIZE_RULES", _("MongoDB Excel授权"),
                                                    _("权限管理"))  # noqa
    MONGODB_IMPORT = TicketEnumField("MONGODB_IMPORT", _("MongoDB 数据导入"), _("集群维护"))
    MONGODB_RESTORE = TicketEnumField("MONGODB_RESTORE", _("MongoDB 定点回档"), _("集群维护"))
    MONGODB_PITR_RESTORE = TicketEnumField("MONGODB_PITR_RESTORE", _("MongoDB Pitr回档"), _("集群维护"))
    MONGODB_TEMPORARY_DESTROY = TicketEnumField("MONGODB_TEMPORARY_DESTROY", _("MongoDB 临时集群销毁"), _("集群维护"), register_iam=True)
    MONGODB_INSTALL_DBMON = TicketEnumField("MONGODB_INSTALL_DBMON", _("MongoDB 安装DBMon"), _("集群维护"))
    MONGODB_AUTOFIX = TicketEnumField("MONGODB_AUTOFIX", _("MongoDB 故障自愈"), _("集群维护"))
    MONGODB_AUTOFIX_PRE = TicketEnumField("MONGODB_AUTOFIX_PRE", _("MongoDB 故障自愈确认"), _("集群维护"))
    MONGODB_INSTANCE_DEINSTALL = TicketEnumField("MONGODB_INSTANCE_DEINSTALL", _("MongoDB 实例下架"), _("集群维护"))
    MONGODB_DEFERRED_DEINSTALL = TicketEnumField(
        "MONGODB_DEFERRED_DEINSTALL", _("MongoDB 延迟下架"), _("集群维护")
    )
    MONGODB_INSTANCE_FIX_STATUS = TicketEnumField("MONGODB_INSTANCE_FIX_STATUS", _("MongoDB 节点状态修复"),
                                                  _("集群维护"))
    # 自愈 PRE(process_bad) 跟单；不挂工具箱入口（与 MONGODB_INSTANCE_RELOAD 分离）
    MONGODB_INSTANCE_ENSURE_START = TicketEnumField(
        "MONGODB_INSTANCE_ENSURE_START", _("MongoDB 进程拉起"), _("集群维护")
    )
    # 自愈 PRE(auth_error / gse_inconclusive) 显式跟单，便于人工跟踪；不挂工具箱
    MONGODB_AUTOFIX_MANUAL = TicketEnumField("MONGODB_AUTOFIX_MANUAL", _("MongoDB 自愈人工处理"), _("集群维护"))
    MONGODB_CLUSTER_STANDARDIZE = TicketEnumField("MONGODB_CLUSTER_STANDARDIZE", _("MongoDB 集群标准化"))
    MONGODB_UPGRADE_VERSION = TicketEnumField("MONGODB_UPGRADE_VERSION", _("MongoDB 版本升级"))
    MONGODB_CHANGE_BIZ = TicketEnumField("MONGODB_CHANGE_BIZ", _("MongoDB 集群业务变更"), _("集群维护"))

    # 云区域组件
    CLOUD_SERVICE_APPLY = EnumField("CLOUD_SERVICE_APPLY", _("云区域服务部署"))
    CLOUD_NGINX_APPLY = EnumField("CLOUD_NGINX_APPLY", _("云区域Nginx 服务部署"))
    CLOUD_NGINX_RELOAD = EnumField("CLOUD_NGINX_RELOAD", _("云区域nginx 服务重装"))
    CLOUD_NGINX_REPLACE = EnumField("CLOUD_NGINX_REPLACE", _("云区域nginx 服务替换"))
    CLOUD_DNS_APPLY = EnumField("CLOUD_DNS_APPLY", _("云区域dns 服务部署"))
    CLOUD_DNS_ADD = EnumField("CLOUD_DNS_ADD", _("云区域dns 服务添加"))
    CLOUD_DNS_REDUCE = EnumField("CLOUD_DNS_REDUCE", _("云区域dns 服务裁撤"))
    CLOUD_DNS_REPLACE = EnumField("CLOUD_DNS_REPLACE", _("云区域dns 服务替换"))
    CLOUD_DNS_RELOAD = EnumField("CLOUD_DNS_RELOAD", _("云区域dns 服务重装"))
    CLOUD_DBHA_APPLY = EnumField("CLOUD_DBHA_APPLY", _("云区域dbha 服务部署"))
    CLOUD_DBHA_RELOAD = EnumField("CLOUD_DBHA_RELOAD", _("云区域dbha 服务重装"))
    CLOUD_DBHA_REPLACE = EnumField("CLOUD_DBHA_REPLACE", _("云区域dbha 服务替换"))
    CLOUD_DBHA_ADD = EnumField("CLOUD_DBHA_ADD", _("云区域dbha 服务新增"))
    CLOUD_DBHA_REDUCE = EnumField("CLOUD_DBHA_REDUCE", _("云区域dbha 服务删除"))
    CLOUD_DRS_APPLY = EnumField("CLOUD_DRS_APPLY", _("云区域drs 服务部署"))
    CLOUD_DRS_RELOAD = EnumField("CLOUD_DRS_RELOAD", _("云区域drs 服务重启"))
    CLOUD_DRS_ADD = EnumField("CLOUD_DRS_ADD", _("云区域drs 服务新增"))
    CLOUD_DRS_REDUCE = EnumField("CLOUD_DRS_REDUCE", _("云区域drs 服务删除"))
    CLOUD_DRS_REPLACE = EnumField("CLOUD_DRS_REPLACE", _("云区域drs 服务替换"))
    CLOUD_REDIS_DTS_SERVER_APPLY = EnumField("CLOUD_REDIS_DTS_SERVER_APPLY", _("云区域redis_dts 服务部署"))
    CLOUD_REDIS_DTS_SERVER_ADD = EnumField("CLOUD_REDIS_DTS_SERVER_ADD", _("云区域redis_dts 服务新增"))
    CLOUD_REDIS_DTS_SERVER_REDUCE = EnumField("CLOUD_REDIS_DTS_SERVER_REDUCE", _("云区域redis_dts 服务删除"))

    # SURREALDB
    K8S_SURREALDB_HA_APPLY = TicketEnumField("K8S_SURREALDB_HA_APPLY", _("SurrealDB 集群部署"))
    K8S_SURREALDB_SINGLE_APPLY = TicketEnumField("K8S_SURREALDB_SINGLE_APPLY", _("SurrealDB 单节点部署"))
    K8S_SURREALDB_ENABLE = TicketEnumField("K8S_SURREALDB_ENABLE", _("SurrealDB 集群启动"))
    K8S_SURREALDB_DISABLE = TicketEnumField("K8S_SURREALDB_DISABLE", _("SurrealDB 集群停止"))
    K8S_SURREALDB_DELETE = TicketEnumField("K8S_SURREALDB_DELETE", _("SurrealDB 集群卸载"))
    K8S_SURREALDB_RESTART = TicketEnumField("K8S_SURREALDB_RESTART", _("SurrealDB 集群重启"))

    # QDRANT
    K8S_QDRANT_HA_APPLY = TicketEnumField("K8S_QDRANT_HA_APPLY", _("Qdrant 集群部署"))
    K8S_QDRANT_ENABLE = TicketEnumField("K8S_QDRANT_ENABLE", _("Qdrant 集群启动"))
    K8S_QDRANT_DISABLE = TicketEnumField("K8S_QDRANT_DISABLE", _("Qdrant 集群禁用"))
    K8S_QDRANT_DELETE = TicketEnumField("K8S_QDRANT_DELETE", _("Qdrant 集群卸载"))
    K8S_QDRANT_RESTART = TicketEnumField("K8S_QDRANT_RESTART", _("Qdrant 集群重启"))

    # VICTORIAMETRICS K8s
    K8S_VICTORIAMETRICS_CLUSTER_APPLY = TicketEnumField(
        "K8S_VICTORIAMETRICS_CLUSTER_APPLY", _("VictoriaMetrics 标准集群部署")
    )
    K8S_VICTORIAMETRICS_SELECT_APPLY = TicketEnumField(
        "K8S_VICTORIAMETRICS_SELECT_APPLY", _("VictoriaMetrics 查询集群部署")
    )
    K8S_VICTORIAMETRICS_ENABLE = TicketEnumField("K8S_VICTORIAMETRICS_ENABLE", _("VictoriaMetrics 集群启动"))
    K8S_VICTORIAMETRICS_DISABLE = TicketEnumField("K8S_VICTORIAMETRICS_DISABLE", _("VictoriaMetrics 集群停止"))
    K8S_VICTORIAMETRICS_DELETE = TicketEnumField("K8S_VICTORIAMETRICS_DELETE", _("VictoriaMetrics 集群卸载"))
    K8S_VICTORIAMETRICS_DESTROY = TicketEnumField("K8S_VICTORIAMETRICS_DESTROY", _("VictoriaMetrics 集群删除"))
    K8S_VICTORIAMETRICS_RESTART = TicketEnumField("K8S_VICTORIAMETRICS_RESTART", _("VictoriaMetrics 集群重启"))
    K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE = TicketEnumField(
        "K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE",
        _("VictoriaMetrics 修改存储来源集群"),
        subgroup=_("集群管理"),
        register_iam=False,
    )
    K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT = TicketEnumField(
        "K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT", _("VictoriaMetrics vmstorage 水平扩容"), register_iam=False
    )

    # 资源池
    RESOURCE_IMPORT = EnumField("RESOURCE_IMPORT", _("主机导入资源池"))
    ADMIN_PASSWORD_MODIFY = EnumField("ADMIN_PASSWORD_MODIFY", _("临时密码修改"))
    RECYCLE_APPLY_HOST = EnumField("RECYCLE_APPLY_HOST", _("已申领主机退回"))
    RECYCLE_OLD_HOST = EnumField("RECYCLE_OLD_HOST", _("已下架主机处理"))
    RESOURCE_HCM_REPLENISH = EnumField("RESOURCE_HCM_REPLENISH", _("海磊-主机资源补货"))
    OS_DISK_BENCHMARK = EnumField("OS_DISK_BENCHMARK", _("磁盘性能基线压测"))
    # fmt: on

    # VM
    VM_APPLY = TicketEnumField("VM_APPLY", _("VM 集群部署"))
    VM_SCALE_UP = TicketEnumField("VM_SCALE_UP", _("VM 集群扩容"), _("集群管理"), register_iam=True)
    VM_SHRINK = TicketEnumField("VM_SHRINK", _("VM 集群缩容"), _("集群管理"), register_iam=True)
    VM_REBOOT = TicketEnumField("VM_REBOOT", _("VM 实例重启"), _("集群管理"), register_iam=True)
    VM_REPLACE = TicketEnumField("VM_REPLACE", _("VM 集群替换"), _("集群管理"), register_iam=True)
    VM_ENABLE = TicketEnumField("VM_ENABLE", _("VM 集群启用"))
    VM_DISABLE = TicketEnumField("VM_DISABLE", _("VM 集群禁用"))
    VM_DESTROY = TicketEnumField("VM_DESTROY", _("VM 集群删除"), _("集群管理"), register_iam=True)

    # ORACLE
    ORACLE_EXEC_SCRIPT_APPLY = TicketEnumField("ORACLE_EXEC_SCRIPT_APPLY", _("ORACLE 变更SQL执行"), _("脚本任务"))
    ORACLE_ADD_SLAVE = TicketEnumField("ORACLE_ADD_SLAVE", _("ORACLE 添加从库"), _("集群管理"))
    ORACLE_REPLACE_HOST = TicketEnumField("ORACLE_REPLACE_HOST", _("ORACLE 整机替换"), _("集群管理"))
    ORACLE_MASTER_FAIL_OVER = TicketEnumField("ORACLE_MASTER_FAIL_OVER", _("ORACLE 主库故障切换"), _("集群管理"))

    # 测试
    FAKE_TICKET = TicketEnumField("FAKE_TICKET", _("测试专用单据"))

    # 注册MCP callee计划
    REGISTER_MCP_CALLEE_PLAN = TicketEnumField("REGISTER_MCP_CALLEE_PLAN", _("注册 MCP 执行计划"))


class FlowType(StrStructuredEnum):
    """流程类型枚举"""

    # 蓝鲸ITSM流程服务
    BK_ITSM = EnumField("BK_ITSM", _("单据审批"))
    # 内建执行流程
    INNER_FLOW = EnumField("INNER_FLOW", _("生产部署"))
    # 内建快速执行流程 TODO: 暂未使用
    QUICK_INNER_FLOW = EnumField("QUICK_INNER_FLOW", _("快速执行"))
    # 内建结果忽略执行流程 TODO: 暂未使用
    IGNORE_RESULT_INNER_FLOW = EnumField("IGNORE_RESULT_INNER_FLOW", _("结果忽略执行"))
    # 暂停节点
    PAUSE = EnumField("PAUSE", _("人工确认"))
    # 确认修改节点，审批人代为修改后由提单人确认
    CONFIRM_MODIFY = EnumField("CONFIRM_MODIFY", _("修改内容确认"))
    # 交付节点，仅作为流程结束的标志
    DELIVERY = EnumField("DELIVERY", _("交付"))
    # 描述节点，描述触发创建该单据的任务信息
    DESCRIBE_TASK = EnumField("DESCRIBE_TASK", _("描述任务信息"))
    # 定时节点，用于定时触发单据流程的下一个节点
    TIMER = EnumField("TIMER", _("定时"))
    # 资源申请节点，用于根据资源规格申请对应机器
    RESOURCE_APPLY = EnumField("RESOURCE_APPLY", _("资源申请"))
    # 资源交付节点，用于机器部署成功后通过资源池服务. TODO: 已废弃，保留仅因为历史单据展示
    RESOURCE_DELIVERY = EnumField("RESOURCE_DELIVERY", _("资源交付"))
    RESOURCE_BATCH_DELIVERY = EnumField("RESOURCE_BATCH_DELIVERY", _("资源批量交付"))
    # 资源批量申请节点
    RESOURCE_BATCH_APPLY = EnumField("RESOURCE_BATCH_APPLY", _("资源批量申请"))
    # 主机回收
    HOST_RECYCLE = EnumField("HOST_RECYCLE", _("主机回收"))
    # 海磊资源池补货申请
    RESOURCE_HCM_REPLENISH = EnumField("RESOURCE_HCM_REPLENISH", _("海磊-主机资源补货"))


class ReplenishTypeEnum(StrStructuredEnum):
    FULL = EnumField("full", _("全量补货"))
    INCREMENT = EnumField("increment", _("部分补货"))


# 任务流程类型合集
FLOW_TASK_TYPES = [
    FlowType.INNER_FLOW,
    FlowType.HOST_RECYCLE,
    FlowType.RESOURCE_HCM_REPLENISH,
]


class FlowContext(StrStructuredEnum):
    """流程上下文枚举"""

    ACK = EnumField("ack", _("当前流程是否确认执行"))
    EXPIRE_TIME = EnumField("expire_time", _("超时时间"))
    EXPIRE_TIME_HOURS = EnumField("expire_time_hours", _("超时小时数"))
    REMARK = EnumField("remark", _("流程备注"))
    MODIFY_SUMMARY = EnumField("modify_summary", _("改单说明摘要"))
    NEXT_FLOW = EnumField("next_flow", _("下一流程ID"))
    BUILD_TASK_ID = EnumField("build_task_id", _("异步编排任务ID"))


class FlowTypeConfig(StrStructuredEnum):
    """可配置的流程类型枚举。注：请流程触发顺序，倒序定义配置项"""

    # 是否支持人工确认
    NEED_MANUAL_CONFIRM = EnumField("need_manual_confirm", _("人工确认"))
    # 是否支持审批
    NEED_ITSM = EnumField("need_itsm", _("单据审批"))
    # 单据过期配置
    EXPIRE_CONFIG = EnumField("expire_config", _("单据过期配置"))


class FlowCallbackType(StrStructuredEnum):
    """flow钩子工作类型"""

    PRE_CALLBACK = EnumField("pre", _("前置动作"))
    POST_CALLBACK = EnumField("post", _("后继动作"))


class FlowRetryType(StrStructuredEnum):
    """inner flow的重试类型(目前用于互斥执行)"""

    AUTO_RETRY = EnumField("auto_retry", _("自动重试"))
    MANUAL_RETRY = EnumField("manual_retry", _("手动重试"))


class FlowErrCode(IntStructuredEnum):
    """flow的错误代码"""

    GENERAL_ERROR = EnumField(0, _("通用错误代码"))
    AUTO_EXCLUSIVE_ERROR = EnumField(1, _("自动互斥重试错误代码"))
    MANUAL_EXCLUSIVE_ERROR = EnumField(2, _("手动互斥重试错误代码"))
    SYSTEM_TERMINATED_ERROR = EnumField(3, _("系统终止错误代码"))
    HCM_APPLY_LACK_RESOURCE_ERROR = EnumField(4, _("海磊申请资源不足错误代码"))

    @classmethod
    def get_err_code(cls, err: Exception, retry_type: str) -> "FlowErrCode":
        # 不是互斥错误，统一认为是其他通用错误
        if not isinstance(err, ClusterExclusiveOperateException):
            return cls.GENERAL_ERROR
        elif retry_type == FlowRetryType.MANUAL_RETRY:
            return cls.MANUAL_EXCLUSIVE_ERROR
        elif retry_type == FlowRetryType.AUTO_RETRY:
            return cls.AUTO_EXCLUSIVE_ERROR


class SwitchConfirmType(StrStructuredEnum):
    """
    切换方式类型
    """

    USER_CONFIRM = EnumField("user_confirm", _("需要人工确认"))
    NO_CONFIRM = EnumField("no_confirm", _("无需确认"))


class LoadConfirmType(StrStructuredEnum):
    """
    加载Module类型
    """

    REDIS_BLOOM = EnumField("redisbloom", _("redisbloom"))
    REDIS_CELL = EnumField("rediscell", _("rediscell"))
    FO4_LOCK = EnumField("fo4_lock", _("fo4_lock"))
    FO4_MATCHMAKER = EnumField("fo4_matchmaker", _("fo4_matchmaker"))
    FO4_UTIL = EnumField("fo4_util", _("fo4_util"))
    JLSY_B2 = EnumField("jlsy-b2", _("jlsy-b2"))
    REDIS_JSON = EnumField("redisjson", _("redisjson"))
    REDIS_SEARCH = EnumField("redisearch", _("redisearch"))


class SyncDisconnectSettingType(StrStructuredEnum):
    """
    同步断开设置
    """

    AUTO_DISCONNECT = EnumField("auto_disconnect_after_replication", _("数据复制完成后自动断开同步关系"))
    KEEP_SYNC = EnumField("keep_sync_with_reminder", _("数据复制完成后保持同步关系，定时发送断开同步提醒"))


class DataCheckRepairSettingType(StrStructuredEnum):
    """
    数据校验与修复设置
    """

    DATA_CHECK_AND_REPAIR = EnumField("data_check_and_repair", _("数据校验并修复"))
    DATA_CHECK_ONLY = EnumField("data_check_only", _("仅进行数据校验，不进行修复"))
    NO_CHECK_NO_REPAIR = EnumField("no_check_no_repair", _("不校验不修复"))


class RemindFrequencyType(StrStructuredEnum):
    """
    提醒频率
    """

    ONCE_DAILY = EnumField("once_daily", _("一天一次"))
    ONCE_WEEKLY = EnumField("once_weekly", _("一周一次"))


class CheckRepairFrequencyType(StrStructuredEnum):
    """
    校验修复频率
    """

    ONCE_AFTER_REPLICATION = EnumField("once_after_replication", _("一次"))
    ONCE_EVERY_THREE_DAYS = EnumField("once_every_three_days", _("三天一次"))
    ONCE_WEEKLY = EnumField("once_weekly", _("一周一次"))


class WriteModeType(StrStructuredEnum):
    """
    写入方式
    """

    DELETE_WRITE = EnumField("delete_and_write_to_redis", _("删除同名key再写入"))
    APPEND_WRITE = EnumField("keep_and_append_to_redis", _("保留同名key追加写入"))
    FLUSH_WRITE = EnumField("flushall_and_write_to_redis", _("清空集群后写入"))


class TriggerChecksumType(StrStructuredEnum):
    """
    触发数据校验的类型
    """

    NOW = EnumField("now", _("立刻触发"))
    TIMER = EnumField("timer", _("定时触发"))


class TicketInfoActionType(StrStructuredEnum):
    """Itsm get_ticket_info单据类型"""

    TRANSITION = EnumField("TRANSITION", _("审批"))
    CLAIM = EnumField("CLAIM", _("认领"))
    DISTRIBUTE = EnumField("DISTRIBUTE", _("分派"))
    AUTOMATIC = EnumField("AUTOMATIC", _("自动处理"))


class OperateNodeActionType(StrStructuredEnum):
    """Itsm operate_node单据类型"""

    TRANSITION = EnumField("TRANSITION", _("审批"))
    CLAIM = EnumField("CLAIM", _("认领"))
    DISTRIBUTE = EnumField("DISTRIBUTE", _("派单"))
    DELIVER = EnumField("DELIVER", _("转单"))
    TERMINATE = EnumField("TERMINATE", _("终止节点和单据"))
    WITHDRAW = EnumField("WITHDRAW", _("撤销单据"))


class TicketModifyType(StrStructuredEnum):
    """单据改单模式"""

    ON_BEHALF = EnumField("ON_BEHALF", _("代为修改"))
    RE_EDIT = EnumField("RE_EDIT", _("重新编辑"))
    ADJUST_APPLY = EnumField("ADJUST_APPLY", _("调整申请"))


class ItsmApproveMode(IntStructuredEnum):
    OrSign = EnumField(0, _("或签模式"))
    CounterSign = EnumField(1, _("会签模式"))


class ItsmShowTable(IntStructuredEnum):
    HIDE = EnumField(0, _("不展示表格"))
    SHOW = EnumField(1, _("展示表格"))


class TicketExpireType(StrStructuredEnum):
    """单据过期类型"""

    PAUSE = EnumField("pause", _("待确认"))
    ITSM = EnumField("itsm_expire", _("审批过期"))  # 待审批
    INNER_FLOW = EnumField("inner_flow_expire", _("执行过期"))  # 已失败
    FLOW_TODO = EnumField("flow_todo_expire", _("单据流程todo过期"))  # 待继续
    TIMER = EnumField("timer", _("定时中"))
    RESOURCE_REPLENISH = EnumField("resource_replenish", _("待补货"))
    CONFIRM_MODIFY = EnumField("confirm_modify", _("待确认修改"))


# 超时配置项展示名称，与单据状态名称保持一致。
TICKET_EXPIRE_TYPE_DISPLAY = {
    TicketExpireType.PAUSE: _("待执行"),
    TicketExpireType.ITSM: _("待审批"),
    TicketExpireType.CONFIRM_MODIFY: _("待确认修改"),
    TicketExpireType.RESOURCE_REPLENISH: _("待补货"),
    TicketExpireType.INNER_FLOW: _("已失败"),
    TicketExpireType.FLOW_TODO: _("待继续"),
    TicketExpireType.TIMER: _("定时中"),
}


# 【单据超时保护配置】
TICKET_EXPIRE_DEFAULT_CONFIG = {
    TicketExpireType.ITSM: -1,
    TicketExpireType.PAUSE: -1,
    TicketExpireType.TIMER: -1,
    TicketExpireType.FLOW_TODO: -1,
    TicketExpireType.INNER_FLOW: -1,
    TicketExpireType.RESOURCE_REPLENISH: -1,
    TicketExpireType.CONFIRM_MODIFY: -1,
}

FLOW_TYPE__EXPIRE_TYPE_CONFIG = {
    FlowType.BK_ITSM: TicketExpireType.ITSM,
    FlowType.INNER_FLOW: TicketExpireType.INNER_FLOW,
    FlowType.PAUSE: TicketExpireType.PAUSE,
    FlowType.RESOURCE_APPLY: TicketExpireType.RESOURCE_REPLENISH,
    FlowType.RESOURCE_BATCH_APPLY: TicketExpireType.RESOURCE_REPLENISH,
    FlowType.CONFIRM_MODIFY: TicketExpireType.CONFIRM_MODIFY,
}

# 根据流程类型来映射单据状态
RUNNING_FLOW__TICKET_STATUS = {
    FlowType.BK_ITSM: TicketStatus.APPROVE,
    FlowType.RESOURCE_APPLY: TicketStatus.RESOURCE_REPLENISH,
    FlowType.RESOURCE_BATCH_APPLY: TicketStatus.RESOURCE_REPLENISH,
    FlowType.PAUSE: TicketStatus.TODO,
    FlowType.INNER_FLOW: TicketStatus.RUNNING,
    FlowType.TIMER: TicketStatus.TIMER,
    FlowType.CONFIRM_MODIFY: TicketStatus.CONFIRM_PENDING,
}

# 特殊审批单据，并非用DBA管理审批，而是覆写审批人员
SPECIAL_APPROVE_TICKETS = [
    TicketType.MYSQL_ACCOUNT_RULE_CHANGE,
    TicketType.TENDBCLUSTER_ACCOUNT_RULE_CHANGE,
    TicketType.MYSQL_DUMP_DATA,
    TicketType.TENDBCLUSTER_DUMP_DATA,
]

# 部署类单据，用于部署集群完成之后创建仪表盘
CLUSTER_APPLY_TICKET_TO_CLUSTER_TYPE = {
    TicketType.DORIS_APPLY: ClusterType.Doris,
    TicketType.ES_APPLY: ClusterType.Es,
    TicketType.HDFS_APPLY: ClusterType.Hdfs,
    TicketType.INFLUXDB_APPLY: ClusterType.Influxdb,
    TicketType.KAFKA_APPLY: ClusterType.Kafka,
    TicketType.MONGODB_REPLICASET_APPLY: ClusterType.MongoReplicaSet,
    TicketType.MONGODB_SHARD_APPLY: ClusterType.MongoShardedCluster,
    TicketType.MYSQL_HA_APPLY: ClusterType.TenDBHA,
    TicketType.MYSQL_HA_APPLY_QUICK_MINOR_PASS: ClusterType.TenDBHA,
    TicketType.MYSQL_SINGLE_APPLY: ClusterType.TenDBSingle,
    TicketType.PULSAR_APPLY: ClusterType.Pulsar,
    TicketType.REDIS_CLUSTER_APPLY: [
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.TendisPredixyTendisplusCluster,
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TwemproxyTendisSSDInstance,
        ClusterType.TendisPredixyTendisplusInstance,
    ],
    TicketType.REDIS_INS_APPLY: ClusterType.TendisRedisInstance,
    TicketType.RIAK_CLUSTER_APPLY: ClusterType.Riak,
    TicketType.SQLSERVER_HA_APPLY: ClusterType.SqlserverHA,
    TicketType.SQLSERVER_SINGLE_APPLY: ClusterType.SqlserverSingle,
    TicketType.TBINLOGDUMPER_INSTALL: ClusterType.TBinlogDumper,
    TicketType.TENDBCLUSTER_APPLY: ClusterType.TenDBCluster,
    TicketType.MYSQL_DTS_CLUSTER_APPLY: ClusterType.MySQLDTS,
}

CROSS_BIZ_TICKET_TYPES = [TicketType.REDIS_CLUSTER_DATA_COPY]
