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

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.env import BACKUP_DOWNLOAD_USER, BACKUP_DOWNLOAD_USER_PWD
from backend.flow.consts import (
    BIGFILE_JOB_SCP_TIMEOUT,
    DBA_ROOT_USER,
    DEFAULT_JOB_TIMEOUT,
    DnsOpType,
    MediumFileTypeEnum,
    PrivRole,
)
from backend.flow.utils.base.base_dataclass import Instance
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload

"""
定义每个活动节点的私用变量kwargs的dataclass类型
建议每个活动节点都需要定义，这样可以知道每个活动节点需要的私有变量的结构体都可以知道
todo 后续慢慢定义好目前存量的活动节点的私有变量kwargs，调整所有单据入参方式
todo 结合validator来对dataclass对数据校验
"""


@dataclass()
class ExecActuatorBaseKwargs:
    """
    定义执行mysql_db_actuator_executor活动节点的私用变量通用结构体
    """

    bk_cloud_id: int  # 对应的云区域ID
    run_as_system_user: str = None  # 表示执行job的api的操作用户, None 默认是用root用户
    payload_class: str = None  # 可以指定哪个payload类
    get_mysql_payload_func: str = None  # 上下文中MysqlActPayload类的获取参数方法名称。空则传入None
    cluster_type: str = None  # 表示操作的集群类型,如果过程中不需要这个变量，则可以传None
    cluster: dict = field(default_factory=dict)  # 表示单据执行的集群信息，比如集群名称，集群域名等, 后续需要废弃，尽量不要用这个属性，用custom_params属性
    job_timeout: int = DEFAULT_JOB_TIMEOUT  # 执行job单据的超时时间，默认是7200s
    write_op: str = None  # 控制上下文写方式，WriteContextOpType类型，有REWRITE和APPEND模式，如果不填默认是采用REWRITE模式
    component_kwargs: dict = field(default_factory=dict)  # 隐性参数，传入参数时作为额外参数传入，自定义拼接， 逐步代替cluster属性


@dataclass()
class ExecActuatorKwargs(ExecActuatorBaseKwargs):
    """
    针对手输IP的场景
    """

    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型，空则传入None，针对手输ip场景


@dataclass()
class P2PFileBaseKwargs:
    """
    定义服务器之间点对点传输的私用变量结构体
    """

    bk_cloud_id: int  # 对应的云区域ID
    file_list: list  # 需要传送的源文件列表
    source_ip_list: list  # 源文件的机器IP列表
    run_as_system_user: str = None  # 表示执行job的api的操作用户, None 默认是用root用户
    file_type: Optional[MediumFileTypeEnum] = MediumFileTypeEnum.Server.value
    file_target_path: str = None  # 表示下载到目标机器的路径，如果传None,默认则传/data/install
    job_timeout: int = BIGFILE_JOB_SCP_TIMEOUT


@dataclass()
class P2PFileKwargs(P2PFileBaseKwargs):
    """
    针对手输IP的场景
    """

    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型，空则传入None，针对手输ip场景


@dataclass
class P2PFileFromBackupKwargs(P2PFileKwargs):
    backup_id: str = None
    cluster_id: int = None


@dataclass()
class P2PFileKwargsForPool(P2PFileBaseKwargs):
    """
    针对资源池获取IP的场景
    """

    get_trans_data_ip_var: str = None  # 表示在上下文获取ip信息的变量名称。空则传入None, 针对资源池获取ip场景


@dataclass()
class SlaveTransFileKwargs(P2PFileKwargs):
    """
    针对SlaveTransFileComponent活动节点定义结构体
    """

    file_list = None
    source_ip_list = None


@dataclass()
class DownloadMediaBaseKwargs:
    """
    定义在介质中心下发介质的私用变量结构体
    """

    bk_cloud_id: int  # 对应的云区域ID
    file_list: list  # 需要传送的源文件列表
    run_as_system_user: str = None  # 表示执行job的api的操作用户, None 默认是用root用户
    file_type: Optional[MediumFileTypeEnum] = MediumFileTypeEnum.Repo.value
    file_target_path: str = None  # 表示下载到目标机器的路径，如果传None,默认则传/data/install


@dataclass()
class DownloadMediaKwargs(DownloadMediaBaseKwargs):
    """
    针对手输IP的场景
    """

    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型，空则传入None，针对手输ip场景


@dataclass()
class DownloadMediaWithRetryKwargs(DownloadMediaKwargs):
    """
    带重试的传文件
    """

    retry_seconds: int = None


@dataclass()
class DownloadMediaKwargsForPool(DownloadMediaBaseKwargs):
    """
    针对资源池获取IP的场景
    """

    get_trans_data_ip_var: str = None  # 表示在上下文获取ip信息的变量名称。空则传入None, 针对资源池获取ip场景


@dataclass()
class CreateDnsBaseKwargs:
    """
    定义dns活动节点执行添加dns信息的专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    add_domain_name: str  # 如果添加域名时,添加域名名称
    dns_op_exec_port: int  # 如果做添加或者更新域名管理，执行实例的port
    dns_op_type: Optional[DnsOpType] = DnsOpType.CREATE.value


@dataclass()
class CreateDnsKwargs(CreateDnsBaseKwargs):
    """
    针对手输IP的场景
    """

    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型，空则传入None，针对手输ip场景


@dataclass()
class CreateDnsKwargsForPool(CreateDnsBaseKwargs):
    """
    针对资源池获取IP的场景
    """

    get_trans_data_ip_var: str = None  # 表示在上下文获取ip信息的变量名称。空则传入None, 针对资源池获取ip场景


@dataclass()
class RecycleDnsRecordKwargs:
    """
    定义dns活动节点 根据实例，执行删除dns对应记录的专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    dns_op_exec_port: int  # mysql 端口
    exec_ip: Optional[Any]  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型
    dns_op_type: Optional[DnsOpType] = DnsOpType.RECYCLE_RECORD.value


@dataclass()
class ClbKwargs:
    """
    定义clb管理的活动节点专属参数
    """

    clb_op_type: Optional[Any]  # 操作方式
    clb_ip: str = None  # clb ip
    clb_op_exec_port: int = None  # 如果做添加或者更新域名管理，执行实例的port
    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型


@dataclass()
class DeleteClusterDnsKwargs:
    """
    定义dns管理的活动节点专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    delete_cluster_id: int  # 操作的集群，回收集群时需要
    dns_op_type: Optional[DnsOpType] = DnsOpType.CLUSTER_DELETE.value  # 操作的域名方式
    # 是否仅删除从域名
    is_only_delete_slave_domain: bool = False


@dataclass()
class UpdateDnsRecordKwargs:
    """
    定义dns活动节点 根据实例，变更dns对应记录的专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    old_instance: str  # 旧的实例信息，格式 ip#port
    new_instance: str  # 新的实例信息，格式 ip#port
    update_domain_name: str  # 变更的域名
    dns_op_type: Optional[DnsOpType] = DnsOpType.UPDATE.value


@dataclass()
class IpDnsRecordRecycleKwargs:
    """
    定义dns活动节点 根据实例_DNS记录的专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    instance_list: list  # 对应的实例列表信息，格式 ip#port
    domain_name: str  # 域名信息
    dns_op_type: Optional[DnsOpType] = DnsOpType.IP_DNS_RECORD_RECYCLE.value


@dataclass()
class PtTableSyncKwargs:
    """
    定义数据修复的活动节点专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    sync_user: str  # 数据修复时临时账号的名称
    sync_pass: str  # 数据修复时临时账号的密码
    check_sum_table: str  # 校验结果的表名称
    is_routine_checksum: bool = False  # 是否是例行校验而触发的数据修复单据，默认不是，不是代表通过单据校验而触发修复


@dataclass()
class DBMetaOPKwargs:
    """
    定义db-meta元数据信息更新的活动节点的专属参数
    """

    # 表示活动节点变更db-meta元数据的方法名称，对应着MySQLDBMeta类，

    db_meta_class_func: str
    cluster: dict = field(default_factory=dict)  # 表示单据执行的集群信息，比如集群名称，集群域名等
    is_update_trans_data: bool = False  # 表示是否把流程中上下文trans_data合并到cluster信息，默认不合并
    component_kwargs: dict = field(default_factory=dict)  # 额外参数传入，对应每个场景应用，自定义拼接， 逐步代替cluster属性


@dataclass()
class InstanceUserCloneKwargs:
    """
    定义实例之间用户权限克隆的活动节点的专属参数
    """

    # 表示克隆的信息，格式样例：[{"source": "1.1.1.1", "target": "2.2.2.2"}..]
    clone_data: list = field(default_factory=list)  # 克隆数据


@dataclass()
class AddSwitchUserKwargs:
    """
    定义添加mysql的主从切换流程中添加临时账号的专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    user: str = None  # 添加的临时账号的名称
    psw: str = None  # 添加的临时账号的加密后的密码
    hosts: list = field(default_factory=list)  # 账号授权的host列表
    address: str = None  # 授权的实例，格式是ip:port


@dataclass()
class IfTimingAfterNowKwargs:
    """
    检查定时时间是否晚于当前时间
    """

    force_check_timing: bool = False


@dataclass()
class UploadFile:
    """
    定义上传文件的参数
    """

    path: str = None  # 文件路径
    content: str = None  # 文件内容


@dataclass()
class AddTempUserKwargs:
    """
    定义添加用户的参数
    """

    bk_cloud_id: int  # 操作的云区域
    hosts: list = field(default_factory=list)
    user: str = None
    psw: str = None
    address: str = None  # 授权的实例
    dbname: str = None  # 授权db，示例:db1，db%
    dml_ddl_priv: str = None
    global_priv: str = None  # global权限授权：grant xxx on *.* to user@host identified by 'xxx';


@dataclass()
class DropUserKwargs:
    """
    定义删除用户的参数
    """

    bk_cloud_id: int  # 操作的云区域
    host: str = None
    user: str = None
    address: str = None  # 授权的实例


@dataclass()
class ClearMachineKwargs:
    """
    MySQLClearMachineComponent 专属活动节点的私用变量
    """

    bk_cloud_id: int  # 对应的云区域ID
    exec_ip: Optional[Any]  # 执行ip信息，单个传字符串；多个传列表
    run_as_system_user: str = DBA_ROOT_USER
    get_mysql_payload_func: str = MysqlActPayload.get_clear_machine_crontab.__name__


@dataclass()
class RollBackTransFileKwargs(P2PFileKwargs):
    """
    RollBackTransFileComponent 专属活动节点的私用变量
    """

    cluster: dict = field(default_factory=dict)


@dataclass()
class BKCloudIdKwargs:
    """
    制定bk_cloud_id 专属变量的dataclass
    """

    bk_cloud_id: int  # 对应的云区域ID


@dataclass()
class AddSpiderSystemUserKwargs:
    """
    针对部署spider(tenDB cluster)集群场景，添加内置账号的专属私有变量
    """

    ctl_master_ip: str  # 中控集群的master ip
    user: str  # 内置账号名称
    passwd: str  # 内置账号密码
    is_append_deploy: bool = False  # 是否是追加部署
    drop_user_before_grant: bool = False  # 授权前先删除已有同名账号


@dataclass()
class DelServiceInstKwargs:
    """
    删除集群内服务实例的专属私有变量
    """

    cluster_id: int  # 对应的cluster_id
    del_instance_list: list  # 删除对应的实例信息


@dataclass()
class DelServiceInstByDomainKwargs:
    """
    删除集群内服务实例的专属私有变量
    """

    domain: str  # 对应的cluster的域名
    del_instance_list: list  # 删除对应的实例信息


@dataclass()
class DownloadBackupFileKwargs:
    """
    定义下载mysql备份文件的变量结构体
    """

    bk_cloud_id: int
    task_ids: list
    dest_ip: str
    dest_dir: str
    reason: str
    login_user: str = BACKUP_DOWNLOAD_USER
    cluster: dict = None
    login_passwd: str = BACKUP_DOWNLOAD_USER_PWD


@dataclass()
class ExecuteRdsKwargs:
    """
    定义MySQL执行rds语句
    """

    bk_cloud_id: int
    instance_ip: str
    instance_port: int
    sqls: list = field(default_factory=list)


@dataclass()
class ExecuteRdsCompareKwargs(ExecuteRdsKwargs):
    """
    定义MySQL参数对比
    """

    dst_instance_ip: str = ""
    dst_instance_port: int = 0


@dataclass
class CheckProcesslistKwargs(ExecuteRdsKwargs):
    """
    定义检查MySQL客户端链接
    """

    only_show_processlist: bool = False


@dataclass()
class CheckSlaveStatusKwargs(ExecuteRdsKwargs):
    master_ip: str = ""
    master_port: int = 0
    slave_delay_threshold: int = 360
    # >=0表示检查文件延迟,延迟文件个数 <0表示不检查
    check_file_delay: int = 0
    rounds: int = 1


@dataclass()
class MysqlCheckSumKwargs:
    uid: int
    bk_biz_id: int
    created_by: str
    checksum_info: dict = None
    dts_master_addr: str = None
    dts_task_name: str = None
    dts_source_name_list: list[str] = None
    # 默认 False：关联节点 PENDING，inner 结束后由 DeliveryFlow 跑成成功，与主从迁移一致。
    # 显式 True 会在 inner 仍 RUNNING 时插入 SUCCEEDED DELIVERY，劫持 current_flow()。
    related_ticket_done: bool = False


@dataclass()
class CrondMonitorKwargs:
    """
    定义MySQL屏蔽和启用crond监控
    """

    bk_cloud_id: int
    exec_ips: list
    #  默认是操作监控屏蔽与解屏蔽
    name: str = "mysql-monitor"
    port: int = 0
    minutes: int = 1440
    enable: bool = False
    rewrite: bool = True


@dataclass
class MySQLCheckVariableConsistencyKwargs:
    """
    定义检测变量一致性的私有变量结构体
    """

    bk_cloud_id: int
    reference_instance: str  # 格式: ip:port
    compare_instance: str  # 格式: ip:port
    variable_names: list


@dataclass
class CheckClientConnKwargs:
    """
    定义检测客户端连接的私有变量结构体
    @attributes bk_cloud_id：云区域id
    @attributes check_instances: 检测实例
    @attributes is_filter_sleep: 是否过滤sleep状态的线程， 默认否
    @attributes is_proxy: 检测实例是否都是mysql-proxy，默认否
    @attributes long_process_time: 超过多少秒的活跃连接视为长连接，默认-1表示不按时间过滤
    @attributes filter_hosts: 需要过滤的主机列表，默认空列表
    """

    bk_cloud_id: int
    check_instances: list
    is_filter_sleep: bool = False
    is_proxy: bool = False
    long_process_time: int = -1
    filter_hosts: list = field(default_factory=list)


@dataclass
class DynamicCheckClientConnKwargs:
    """
    定义动态检测客户端连接的私有变量结构体
    运行期根据集群ID+角色动态获取待检测实例列表
    @attributes bk_cloud_id：云区域id
    @attributes cluster_id：集群id
    @attributes check_role: 待检测的实例角色，CheckClientConnRole.value
    @attributes is_filter_sleep: 是否过滤sleep状态的线程， 默认否
    @attributes long_process_time: 超过多少秒的活跃连接视为长连接，默认-1表示不按时间过滤
    @attributes filter_hosts: 需要过滤的主机列表，默认空列表
    """

    bk_cloud_id: int
    cluster_id: int
    check_role: str
    is_filter_sleep: bool = False
    long_process_time: int = -1
    filter_hosts: list = field(default_factory=list)


@dataclass
class CheckLongInnoDbTrxKwargs:
    """
    定义检测 InnoDB 长未提交事务的私有变量结构体
    @attributes bk_cloud_id：云区域 id
    @attributes check_instances: 检测实例列表，元素为 ip:port
    @attributes min_trx_age_seconds: 事务开始时间早于当前多少秒则视为长事务（正整数）
    """

    bk_cloud_id: int
    check_instances: list
    min_trx_age_seconds: int = 300


@dataclass
class VerifyChecksumKwargs:
    """
    定义检测checksum结果的私有变量结构体
    """

    bk_cloud_id: int
    checksum_instance_tuples: list
    skip_if_no_records: bool = False


@dataclass
class CheckSlavesDelayKwargs:
    """
    定义检测check slave delay结果的私有变量结构体
    """

    bk_cloud_id: int
    slave_addr_tuples: list
    allow_delay_sec: int = 30


@dataclass
class RandomizeAdminPasswordKwargs:
    """
    定义ADMIN随机化的私有变量结构体
    """

    bk_cloud_id: int
    cluster_type: str
    instances: list


@dataclass
class YumInstallPerlKwargs:
    """
    定义yum安装perl环境的私有变量结构体
    """

    bk_cloud_id: int
    exec_ip: list


@dataclass()
class IpKwargs:
    """
    制定ip 专属变量的dataclass
    """

    ip: str


@dataclass
class MysqlSyncMasterKwargs:
    """
    定义mysql_sync_master活动节点的私有变量结构体
    @attributes bk_biz_id: 业务ID
    @attributes bk_cloud_id: 云区域ID
    @attributes priv_role: 授权角色
    @attributes master: 同步数据源实例
    @attributes slaves: 同步数据目标实例列表
    @attributes is_gtid: 是否开启GTID模式，默认不开启
    @attributes is_add_any: 是否对同步账号开启%授权，默认不开启
    @attributes is_master_add_priv: 是否对master添加同步账号，默认添加，只有is_add_any=True时参数才生效
    """

    bk_biz_id: int
    bk_cloud_id: int
    priv_role: PrivRole
    master: Instance
    slaves: List[Instance]
    is_gtid: bool = False
    is_add_any: bool = False
    is_master_add_priv: bool = True


@dataclass
class CloneRuleKwargs:
    """
    定义权限克隆的私有变量结构体
    @attributes uid: 单据ID,
    @attributes bk_biz_id: 业务ID,
    @attributes operator: 操作者,
    @attributes clone_type: 克隆类型client/instance,
    @attributes clone_cluster_type: 克隆集群类型,
    @attributes clone_data: 克隆详情数据
    @attributes inst_machine_type_map: ip:port与机器信息的字典(适用于实例克隆)
    """

    uid: str
    bk_biz_id: int
    operator: str
    clone_type: str
    clone_cluster_type: str
    clone_data: dict
    inst_machine_type_map: dict


@dataclass
class AuthorizeKwargs:
    """
    定义授权的私有变量结构体
    @attributes root_id: 流程ID,
    @attributes uid: 单据ID,
    @attributes bk_biz_id: 业务ID,
    @attributes operator: 操作者,
    @attributes db_type: 组件类型
    @attributes authorize_data: 授权数据
    @attributes user_db_rules_map: 用户名与db的规则字典
    """

    root_id: str
    uid: str
    bk_biz_id: int
    db_type: str
    operator: str
    authorize_data: list
    user_db_rules_map: dict


@dataclass
class SetBackendInProxyKwargs:
    """
    定义set_backend_in_proxy活动节点的私有变量结构体
    """

    proxys: List[str]
    bk_cloud_id: int
    backend_host: str
    backend_port: int


@dataclass
class CloneProxyUsersKwargs:
    """
    定义clone_proxy_users_in_cluster活动节点的私有变量结构体
    """

    cluster_id: int
    target_proxy_host: str


@dataclass
class CloneProxyClientInBackendKwargs:
    """
    定义clone_proxy_client_in_backend活动节点的私有变量结构体
    """

    cluster_id: int
    target_proxy_host: str
    origin_proxy_host: str


@dataclass
class DropProxyUsersInBackendKwargs:
    """
    定义drop_proxy_users_in_backend活动节点的私有变量结构体
    """

    cluster_id: int
    origin_proxy_host: str


@dataclass
class ResetSlaveViaDRSKwargs:
    address: str
    bk_cloud_id: int


@dataclass
class InitiativeDownloadFileKwargs:
    """
    定义initiative_download_file活动节点的私有变量结构体
    """

    bk_cloud_id: int  # 对应的云区域ID
    file_url: str
    md5sum: str
    exec_ip: Optional[Any] = None  # 表示执行的ip，多个ip传入list类型，当个ip传入str类型，空则传入None，针对手输ip场景


@dataclass
class UpgradeKeyWordCheckKwargs:
    """
    定义upgrade_key_word_check活动节点的私有变量结构体
    用于Spider版本升级前的关键字冲突检查
    """

    cluster_id: int  # 集群ID
    from_version_map: Dict[str, List[str]]  # 源版本到地址的映射，如 {"5.5.24-tspider-1.15-log": ["192.168.1.100:25000"]}
    to_version: str  # 目标版本
    check_types: Optional[List[str]] = None  # 检查类型列表，如["table_check", "column_check"]
    schemas: Optional[List[str]] = None  # 要检查的数据库列表
    fail_on_conflict: bool = True  # 发现冲突时是否失败
