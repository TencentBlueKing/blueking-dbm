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
from dataclasses import asdict

from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import ClusterEntryRole, ClusterType, InstanceStatus, TenDBClusterSpiderRole
from backend.db_meta.models import Cluster, ProxyInstance
from backend.flow.consts import (
    AUTH_ADDRESS_DIVIDER,
    LONG_JOB_TIMEOUT,
    TDBCTL_USER,
    CheckClientConnRole,
    DnsOpType,
    PrivRole,
)
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.entrys_manager import BuildEntrysManageSubflow
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mysql.clone_grants_from_file import mysql_clone_grants_from_file_subflow
from backend.flow.engine.bamboo.scene.mysql.common.common_sub_flow import check_sub_flow, init_machine_sub_flow
from backend.flow.engine.bamboo.scene.spider.clone_grants_from_file import spider_clone_grants_from_file_subflow
from backend.flow.engine.bamboo.scene.spider.common.exceptions import AddSpiderNodeFailedException
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.delete_cc_service_instance import DelCCServiceInstComponent
from backend.flow.plugins.components.collections.common.disable_alarm_shield import DisableAlarmShieldComponent
from backend.flow.plugins.components.collections.mysql.clear_machine import SpiderRemoteClearMachineComponent
from backend.flow.plugins.components.collections.mysql.dns_manage import MySQLDnsManageComponent
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.mysql_os_init import GetOsSysParamComponent
from backend.flow.plugins.components.collections.mysql.sync_master import SyncMasterComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.plugins.components.collections.spider.add_spider_routing_by_via_dbactor import (
    AddSpiderRoutingByViaDbactorComponent,
)
from backend.flow.plugins.components.collections.spider.add_spider_system_user import AddSpiderSystemUserComponent
from backend.flow.plugins.components.collections.spider.check_tdbctl_secondary_health import (
    CheckTDBCTlSecondaryHealthComponent,
)
from backend.flow.plugins.components.collections.spider.ctl_switch_to_slave import CtlSwitchToSlaveComponent
from backend.flow.plugins.components.collections.spider.drop_spider_ronting import DropSpiderRoutingComponent
from backend.flow.plugins.components.collections.spider.install_spider_with_copy_config import (
    InstallSpiderWithCopyConfigComponent,
)
from backend.flow.plugins.components.collections.spider.remote_migrate_cut_over import RemoteMigrateCutOverComponent
from backend.flow.plugins.components.collections.spider.spider_db_meta import SpiderDBMetaComponent
from backend.flow.plugins.components.collections.spider.sync_ctl_master import SyncCtlMasterComponent
from backend.flow.utils.base.base_dataclass import Instance
from backend.flow.utils.mysql.common.mysql_cluster_info import get_mysql_init_os_timezone_kwargs
from backend.flow.utils.mysql.mysql_act_dataclass import (
    CreateDnsKwargs,
    DBMetaOPKwargs,
    DelServiceInstKwargs,
    DownloadMediaKwargs,
    ExecActuatorKwargs,
    MysqlSyncMasterKwargs,
)
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.spider.get_spider_incr import get_spider_master_incr
from backend.flow.utils.spider.spider_act_dataclass import (
    AddSpiderRoutingKwargs,
    AddSpiderRoutingSubFlowParam,
    CtlSwitchToSlaveKwargs,
    DropSpiderRoutingKwargs,
    SpiderSyncCtlMasterKwargs,
)
from backend.flow.utils.spider.spider_bk_config import get_spider_version_and_charset
from backend.flow.utils.spider.spider_db_meta import SpiderDBMeta

"""
定义一些TenDB cluster流程上可能会用到的子流程，以便于减少代码的重复率
"""


def add_spider_routing_sub_flow(
    root_id: str,
    parent_global_data: dict,
    param: AddSpiderRoutingSubFlowParam,
):
    """
    封装"对已有 TenDB Cluster 添加 spider 节点路由"的公共子流程, 包含三步:
      1) 添加 spider 内置账号 (走 dbm-ui 中央 DBPrivManagerApi, 无法下沉);
      2) 下发 dbactuator 到中控 primary 节点;
      3) 在中控 primary 本机执行 spiderctl add-spider-routing 子命令完成
         create node + flush routing (子命令内部用 tdbctl get primary 的 IS_THIS_SERVER 做 PreCheck)。

    @param root_id: 上层流程的 root_id
    @param parent_global_data: 上层流程的全局只读上下文
    @param param: 见 AddSpiderRoutingSubFlowParam 字段说明
    """
    cluster = param.cluster
    role_value = (
        param.add_spider_role.value
        if isinstance(param.add_spider_role, TenDBClusterSpiderRole)
        else str(param.add_spider_role)
    )

    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    # 1) 添加 spider 内置账号 (中央 DBPriv 授权, 必须在 dbm-ui 进程中执行)
    # 传入 role_value(str) 而非 param.add_spider_role(可能为 str 或 枚举成员), 与
    # AddSpiderRoutingKwargs 下游消费方（asdict 后落 kwargs）语义保持一致, 避免
    # 出现"枚举 vs 字符串"混入 kwargs 造成序列化歧义。
    sub_pipeline.add_act(
        act_name=_("添加spider内置账号"),
        act_component_code=AddSpiderSystemUserComponent.code,
        kwargs=asdict(
            AddSpiderRoutingKwargs(
                cluster_id=cluster.id,
                add_spiders=param.add_spiders,
                add_spider_role=role_value,
                user=param.spider_user,
                passwd=param.spider_pass,
            )
        ),
    )

    # 计算中控 primary 信息, 作为后续 actor 的 exec_ip
    ctl_primary_addr = cluster.tendbcluster_ctl_primary_address()
    ctl_primary_ip, ctl_primary_port = ctl_primary_addr.split(IP_PORT_DIVIDER)

    # 2) 下发 db-actuator 到所有的tdb-ctl节点
    # 自愈场景下(param.is_autofix=True): error_ignorable=True, 仅对该 act 生效——
    # 兜底"存量 spider_master 中存在故障机器"的场景, 允许对故障机器下发介质失败继续推进;
    # 非自愈场景下: error_ignorable=False, 保持严格行为。
    sub_pipeline.add_act(
        act_name=_("下发db-actuator介质[云区域ID:{}]".format(cluster.bk_cloud_id)),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(
            DownloadMediaKwargs(
                bk_cloud_id=cluster.bk_cloud_id,
                exec_ip=[
                    s.machine.ip
                    for s in cluster.proxyinstance_set.filter(
                        tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER
                    )
                ],
                file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
            )
        ),
        error_ignorable=bool(param.is_autofix),
    )

    # 3) 在中控 primary 本机执行 spiderctl add-spider-routing
    spider_inst = cluster.proxyinstance_set.first()
    sub_pipeline.add_act(
        act_name=_("添加对应spider节点路由关系"),
        act_component_code=AddSpiderRoutingByViaDbactorComponent.code,
        kwargs=asdict(
            ExecActuatorKwargs(
                cluster_type=ClusterType.TenDBCluster,
                bk_cloud_id=cluster.bk_cloud_id,
                exec_ip=ctl_primary_ip,
                component_kwargs={
                    "cluster_id": cluster.id,
                    "ctl_primary_port": int(ctl_primary_port),
                    "add_port": spider_inst.port,
                    "add_spiders": param.add_spiders,
                    "add_spider_role": role_value,
                    "spider_pwd": param.spider_pass,
                },
                get_mysql_payload_func=MysqlActPayload.get_add_spider_routing_payload.__name__,
                job_timeout=LONG_JOB_TIMEOUT,
            )
        ),
    )
    if role_value == TenDBClusterSpiderRole.SPIDER_MASTER.value:
        # 如果添加的spider_master, 则增加对应节点spider_ctl节点的路由信息
        sub_pipeline.add_act(
            act_name=_("添加对应spider_ctl节点路由关系"),
            act_component_code=AddSpiderRoutingByViaDbactorComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    cluster_type=ClusterType.TenDBCluster,
                    bk_cloud_id=cluster.bk_cloud_id,
                    exec_ip=ctl_primary_ip,
                    component_kwargs={
                        "cluster_id": cluster.id,
                        "ctl_primary_port": int(ctl_primary_port),
                        "add_port": spider_inst.admin_port,
                        "add_spiders": param.add_spiders,
                        "add_spider_role": TenDBClusterSpiderRole.SPIDER_CTL.value,
                        "spider_pwd": param.spider_pass,
                    },
                    get_mysql_payload_func=MysqlActPayload.get_add_spider_routing_payload.__name__,
                    job_timeout=LONG_JOB_TIMEOUT,
                )
            ),
        )

    return sub_pipeline.build_sub_process(sub_name=_("集群[{}]添加spider节点路由[{}]".format(cluster.name, role_value)))


def add_spider_slaves_sub_flow(
    uid: str,
    cluster: Cluster,
    add_spider_slaves: list,
    root_id: str,
    parent_global_data: dict,
    is_clone_user: bool = True,
    slave_domain: str = None,
    global_pkg_id: int = 0,
    new_db_module_id: int = 0,
    is_rebuild: bool = False,
    cold_disaster_recover: bool = False,
    is_autofix: bool = False,
):
    """
    定义对原有的TenDB cluster集群添加spider slave节点的公共子流程
    提供部分需要单据使用：比如添加从集群、扩容接入层等功能
    @param cluster: 待操作的集群
    @param slave_domain: 带添加spider slave节点所要关联的域名, 这里参数只针对只读集群的部署
    @param add_spider_slaves: 待添加的slave机器列表信息
    @param root_id: flow流程的root_id
    @param parent_global_data: 本次子流程的对应上层流程的全局只读上下文
    @param uid: 单据id
    @param is_clone_user 是否克隆权限, 区分一些单据场景。
    @param global_pkg_id 全局安装包的package ID，非必需参数，如果传入代表这批机器都以这个介质包来安装
    @param new_db_module_id 如果是做升级部署，需要传新的DB模块ID，默认为0，表示不升级部署
    @param is_rebuild: 是否是重建场景，默认是False，代表非重建场景，如果是True，代表是重建场景
    @param cold_disaster_recover: 接入层全毁冷启动；需 parent_global_data 含 spider_port；强制 is_clone_user=False；
                                  跳过 add_spider_routing_sub_flow（内置账号与路由由上层 slave 路由段统一登记）；
                                  跳过 BuildEntrysManageSubflow / slave_domain（DNS 由上层处理）
    @param is_autofix: 是否自动修复场景，默认是False，代表非自动修复场景，如果是True，代表是自动修复场景
    """
    tdbctl_pass = get_random_string(length=10)

    if cold_disaster_recover:
        # 冷恢复：旧 spider_slave 全毁，集群无 RUNNING 同角色实例可参考；
        # 端口从 parent_global_data 取（由上层从单据解析），强制不克隆权限
        tmp_spider = None
        spider_port = int(parent_global_data["spider_port"])
        is_clone_user = False
        is_clone_sys_config = False
    else:
        # 获取到集群对应的spider端口，作为这次的安装
        # 获取模板spider作为模板spider节点，从spider_slave列表中获取
        # 部署只读集群的场景，可以用is_clone_user参数控制不做克隆
        spiders = cluster.proxyinstance_set.filter(
            status=InstanceStatus.RUNNING, tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE
        )
        if spiders:
            tmp_spider = spiders.exclude(machine__ip__in=[s["ip"] for s in add_spider_slaves])[0]
            spider_port = tmp_spider.port
            is_clone_sys_config = True
        else:
            # 如果集群没有running同角色spider实例，会存在克隆权限的风险，这里先不退出，给tmp_spider属性设置None，到下层判断是否要做权限克隆
            # spider_port 属性拿spider master角色，如果是第一次部署slave集群，则默认spider master端口和spider slave 是一致的
            tmp_spider = None
            is_clone_sys_config = False
            spider_port = cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER
            )[0].port

    parent_global_data["spider_ports"] = [spider_port]
    # 获取版本和字符集信息
    parent_global_data["db_module_id"] = new_db_module_id if new_db_module_id else cluster.db_module_id
    parent_global_data["spider_charset"], parent_global_data["spider_version"] = get_spider_version_and_charset(
        bk_biz_id=cluster.bk_biz_id, db_module_id=parent_global_data["db_module_id"]
    )
    # spider slave 不安装备份程序，只解压
    parent_global_data["untar_only"] = True

    # 声明子流程
    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    # 拼接执行原子任务活动节点需要的通用的私有参数结构体, 减少代码重复率，但引用时注意内部参数值传递的问题
    exec_act_kwargs = ExecActuatorKwargs(
        cluster_type=ClusterType.TenDBCluster,
        bk_cloud_id=cluster.bk_cloud_id,
    )

    # 机器系统初始化
    exec_ips = [ip_info["ip"] for ip_info in add_spider_slaves]
    bk_host_ids = [ip_info["bk_host_id"] for ip_info in add_spider_slaves]

    # 收集集群中同角色源spider节点的系统参数
    # 跳过场景：全销毁冷备恢复(is_clone_sys_config=False)、首次加入无同源节点(tmp_spider=None)、重建场景(is_rebuild=True)
    if is_clone_sys_config and (tmp_spider is not None) and (not is_rebuild):
        sub_pipeline.add_act(
            act_name=_("获取同源节点[{}]的核心操作系统参数".format(tmp_spider.machine.ip)),
            act_component_code=GetOsSysParamComponent.code,
            kwargs=asdict(ExecActuatorKwargs(bk_cloud_id=cluster.bk_cloud_id, exec_ip=tmp_spider.machine.ip)),
        )

    # 初始新机器
    # 如果是重建场景，不需要再做初始化
    if not is_rebuild:
        sub_pipeline.add_sub_pipeline(
            sub_flow=init_machine_sub_flow(
                uid=uid,
                root_id=root_id,
                bk_cloud_id=int(cluster.bk_cloud_id),
                sys_init_ips=exec_ips,
                init_check_ips=exec_ips,
                yum_install_perl_ips=exec_ips,
                bk_host_ids=bk_host_ids,
                init_os_tz_kwargs=get_mysql_init_os_timezone_kwargs(cluster=cluster, exec_ip=exec_ips),
            )
        )

    # 阶段1 下发spider安装介质包
    if global_pkg_id:
        # 针对全局统一版本指定的场景，比如整体版本升级、扩容spider单据
        sub_pipeline.add_act(
            act_name=_("下发spider安装介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster.bk_cloud_id,
                    exec_ip=[ip_info["ip"] for ip_info in add_spider_slaves],
                    file_list=GetFileList(db_type=DBType.MySQL).spider_upgrade_package(pkg_id=global_pkg_id),
                )
            ),
        )
    else:
        # 如果没有传global_pkg_id参数，说明每个待加入的节点都携带自己安装的版本ID(pkg_id), 比如替换spider场景
        # todo 后面可能考虑做聚合优化，减少发起的job数量
        acts_list = []
        for spider in add_spider_slaves:
            acts_list.append(
                {
                    "act_name": _("下发spider安装介质[{}]".format(spider["ip"])),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(
                        DownloadMediaKwargs(
                            bk_cloud_id=cluster.bk_cloud_id,
                            exec_ip=[spider["ip"]],
                            file_list=GetFileList(db_type=DBType.MySQL).spider_upgrade_package(
                                pkg_id=spider["pkg_id"]
                            ),
                        )
                    ),
                }
            )
        sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段3 安装spider-slave实例，目前spider-slave机器属于单机单实例部署方式，专属一套集群
    acts_list = []
    for spider in add_spider_slaves:
        exec_act_kwargs.exec_ip = spider["ip"]
        exec_act_kwargs.cluster = {
            "cluster_id": cluster.id,
            "immutable_domain": cluster.immute_domain,
            "auto_incr_value": 1,  # spider slave 对这个值不敏感，所有统一设计为1
            "pkg_id": global_pkg_id if global_pkg_id else spider["pkg_id"],
            "install_spider_role": TenDBClusterSpiderRole.SPIDER_SLAVE.value,
        }
        acts_list.append(
            {
                "act_name": _("安装Spider_slave实例"),
                "act_component_code": InstallSpiderWithCopyConfigComponent.code,
                "kwargs": asdict(exec_act_kwargs),
            }
        )
    sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段5 添加 spider 内置账号 + 路由 (封装为公共子流程, 见 add_spider_routing_sub_flow)
    # 冷恢复场景：内置账号与路由由上层 slave 路由段统一登记（spiderctl add-spider-routing），此处跳过
    if not cold_disaster_recover:
        sub_pipeline.add_sub_pipeline(
            sub_flow=add_spider_routing_sub_flow(
                root_id=root_id,
                parent_global_data=parent_global_data,
                param=AddSpiderRoutingSubFlowParam(
                    cluster=cluster,
                    add_spiders=add_spider_slaves,
                    add_spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE,
                    spider_pass=tdbctl_pass,
                    is_autofix=is_autofix,
                ),
            )
        )

    if is_clone_user:
        # 阶段6 集群的业务账号信息克隆到新的spider实例上, 因为目前spider中控实例无法有克隆权限的操作，只能在这里做
        # 如果是slave集群部署，则不需要克隆权限， 应该is_clone_user=False
        # 如果上层获取的tmp_spider为空，则这里报异常，因为无法做权限克隆，扩容后会丢失权限
        if not tmp_spider:
            raise AddSpiderNodeFailedException(
                message=_(
                    "[{}]构建流程失败，集群找不到相应角色[{}]的且running状态的spider实例作为权限克隆的来源，请检查集群".format(
                        cluster.immute_domain, TenDBClusterSpiderRole.SPIDER_SLAVE
                    )
                )
            )

        sub_pipeline.add_sub_pipeline(
            spider_clone_grants_from_file_subflow(
                root_id=root_id,
                data=copy.deepcopy(parent_global_data),
                bk_cloud_id=cluster.bk_cloud_id,
                bk_biz_id=cluster.bk_biz_id,
                source_address=tmp_spider.ip_port,
                dest_addresses=[
                    f"{spider['ip']}{AUTH_ADDRESS_DIVIDER}{tmp_spider.port}" for spider in add_spider_slaves
                ],
            )
        )

    # 阶段7 添加从域名
    # 冷恢复场景：从域名摘除/重建由上层统一处理（Pre-Stage 摘除旧 IP；Stage 3 之后由元数据维护新映射），此处跳过
    if not cold_disaster_recover:
        if slave_domain:
            # 这里针对spider_slave集群部署的场景，从域名是传进来的
            sub_pipeline.add_act(
                act_name=_("添加集群域名"),
                act_component_code=MySQLDnsManageComponent.code,
                kwargs=asdict(
                    CreateDnsKwargs(
                        bk_cloud_id=cluster.bk_cloud_id,
                        add_domain_name=slave_domain,
                        dns_op_exec_port=spider_port,
                        exec_ip=[ip_info["ip"] for ip_info in add_spider_slaves],
                    )
                ),
            )
        else:
            # 这里是针对扩容spider slave场景，所有的访问映射关系通过元数据获取
            entry_sub_process = BuildEntrysManageSubflow(
                root_id=root_id,
                ticket_data=parent_global_data,
                op_type=DnsOpType.CREATE,
                param={
                    "cluster_id": cluster.id,
                    "port": spider_port,
                    "add_ips": [ip_info["ip"] for ip_info in add_spider_slaves],
                    "entry_role": [ClusterEntryRole.SLAVE_ENTRY.value],
                },
            )
            sub_pipeline.add_sub_pipeline(sub_flow=entry_sub_process)

    return sub_pipeline.build_sub_process(sub_name=_("集群[{}]添加spider slave节点".format(cluster.name)))


def add_spider_masters_sub_flow(
    cluster: Cluster,
    add_spider_masters: list,
    root_id: str,
    uid: str,
    parent_global_data: dict,
    is_add_spider_mnt: bool,
    global_pkg_id: int = 0,
    new_db_module_id: int = 0,
    is_rebuild: bool = False,
    cold_disaster_recover: bool = False,
    is_autofix: bool = False,
):
    """
    定义对原有的TenDB cluster集群添加spider master节点的公共子流程
    与添加spider slave不同的是：添加spider master实例的同时需要安装中控实例，且spider计算合适的自增列初始值
    提供部分需要单据使用：比如扩容接入层等功能
    @param cluster: 待关联的集群
    @param add_spider_masters: 待添加的slave机器列表信息
    @param root_id: flow流程的root_id
    @param parent_global_data: 本次子流程的对应上层流程的全局只读上下文
    @param is_add_spider_mnt: 表示这次添加spider 运维节点，如果是则True，不是则False
    @param uid: 单据uid
    @param global_pkg_id 全局安装包的package ID，非必需参数，如果传入代表这批机器都以这个介质包来安装
    @param new_db_module_id 如果是做升级部署，需要传新的DB模块ID，默认为0，表示不升级部署
    @param is_rebuild: 是否是重建场景，默认是False，代表非重建场景，如果是True，代表是重建场景
    @param cold_disaster_recover: 接入层全毁冷启动；需 parent_global_data 含 spider_port/ctl_port；跳过路由与权限克隆
    @param is_autofix: 是否自动修复场景，默认是False，代表不自动修复，如果是True，代表自动修复
    """
    tag = "mnt"
    tdbctl_pass = get_random_string(length=10)
    parent_global_data["tdbctl_pass"] = tdbctl_pass
    parent_global_data["tdbctl_user"] = TDBCTL_USER

    # 获取到集群对应的spider端口，作为这次的安装
    if cold_disaster_recover:
        parent_global_data["spider_ports"] = [int(parent_global_data["spider_port"])]
        parent_global_data["ctl_port"] = int(parent_global_data["ctl_port"])
    else:
        parent_global_data["spider_ports"] = [cluster.proxyinstance_set.first().port]
        parent_global_data["ctl_port"] = cluster.proxyinstance_set.first().admin_port

    # 获取版本和字符集信息
    parent_global_data["db_module_id"] = new_db_module_id if new_db_module_id else cluster.db_module_id
    parent_global_data["spider_charset"], parent_global_data["spider_version"] = get_spider_version_and_charset(
        bk_biz_id=cluster.bk_biz_id, db_module_id=parent_global_data["db_module_id"]
    )
    parent_global_data["ctl_charset"] = parent_global_data["spider_charset"]

    # 不过角色后续处理的行为不一样
    if is_add_spider_mnt:
        role = TenDBClusterSpiderRole.SPIDER_MNT.value
    else:
        role = TenDBClusterSpiderRole.SPIDER_MASTER.value

    # 这里获取集群内running状态的spider节点作为这次克隆权限的依据
    # 同时作为克隆系统参数的依据
    spiders = cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING, tendbclusterspiderext__spider_role=role)
    if cold_disaster_recover:
        is_clone_user = False
        is_clone_sys_config = False
        tmp_spider = None
    elif not spiders and role == TenDBClusterSpiderRole.SPIDER_MNT.value:
        # 如果添加节点的角色是spider_mnt, 但是集群没有相应的角色，作为第一次添加，不做权限克隆
        is_clone_user = False
        is_clone_sys_config = False
        tmp_spider = None
    elif spiders:
        # 正常获取第一个节点做模板, 过滤掉待加入节点信息，这里spider重建的话，如果不过滤就有问题
        is_clone_user = True
        is_clone_sys_config = True
        tmp_spider = spiders.exclude(machine__ip__in=[s["ip"] for s in add_spider_masters])[0]
    else:
        # 如果扩容角色是master，且spiders没有running状态的节点，则扩容时无法做权限克隆，故异常，表示构建流程失败
        raise AddSpiderNodeFailedException(
            message=_(
                "[{}]构建流程失败，集群找不到相应角色[{}]的且running状态的spider实例作为权限克隆的来源，请检查集群".format(cluster.immute_domain, role)
            )
        )

    # 声明子流程
    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    # 拼接执行原子任务活动节点需要的通用的私有参数结构体, 减少代码重复率，但引用时注意内部参数值传递的问题
    exec_act_kwargs = ExecActuatorKwargs(
        cluster_type=ClusterType.TenDBCluster,
        bk_cloud_id=cluster.bk_cloud_id,
    )
    # 机器系统初始化

    # 收集集群中同角色源spider节点的系统参数
    # 跳过场景：全销毁冷备恢复(is_clone_sys_config=False)、首次加入无同源节点(tmp_spider=None)、重建场景(is_rebuild=True)
    if is_clone_sys_config and (tmp_spider is not None) and (not is_rebuild):
        sub_pipeline.add_act(
            act_name=_("获取同源节点[{}]的核心操作系统参数".format(tmp_spider.machine.ip)),
            act_component_code=GetOsSysParamComponent.code,
            kwargs=asdict(ExecActuatorKwargs(bk_cloud_id=cluster.bk_cloud_id, exec_ip=tmp_spider.machine.ip)),
        )

    exec_ips = [ip_info["ip"] for ip_info in add_spider_masters]
    bk_host_ids = [ip_info["bk_host_id"] for ip_info in add_spider_masters]
    # 初始新机器
    # 如果是重建场景，不需要再做初始化
    if not is_rebuild:
        sub_pipeline.add_sub_pipeline(
            sub_flow=init_machine_sub_flow(
                uid=uid,
                root_id=root_id,
                bk_cloud_id=int(cluster.bk_cloud_id),
                sys_init_ips=exec_ips,
                init_check_ips=exec_ips,
                yum_install_perl_ips=exec_ips,
                bk_host_ids=bk_host_ids,
                init_os_tz_kwargs=get_mysql_init_os_timezone_kwargs(cluster=cluster, exec_ip=exec_ips),
            )
        )
    # 阶段1 下发spider安装介质包
    if global_pkg_id:
        # 针对全局统一版本指定的场景，比如整体版本升级、扩容spider单据
        sub_pipeline.add_act(
            act_name=_("下发spider安装介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster.bk_cloud_id,
                    exec_ip=[ip_info["ip"] for ip_info in add_spider_masters],
                    file_list=GetFileList(db_type=DBType.MySQL).spider_upgrade_package(pkg_id=global_pkg_id),
                )
            ),
        )
    else:
        # 如果没有传global_pkg_id参数，说明每个待加入的节点都携带自己安装的版本ID(pkg_id), 比如替换spider场景
        acts_list = []
        for spider in add_spider_masters:
            acts_list.append(
                {
                    "act_name": _("下发spider安装介质[{}]".format(spider["ip"])),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(
                        DownloadMediaKwargs(
                            bk_cloud_id=cluster.bk_cloud_id,
                            exec_ip=[spider["ip"]],
                            file_list=GetFileList(db_type=DBType.MySQL).spider_upgrade_package(
                                pkg_id=spider["pkg_id"]
                            ),
                        )
                    ),
                }
            )
        sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段4 安装spider-master实例，目前spider-master机器属于单机单实例部署方式，专属一套集群
    acts_list = []
    for spider in get_spider_master_incr(
        cluster=cluster,
        add_spiders=add_spider_masters,
        cold_disaster_recover=cold_disaster_recover,
        new_db_module_id=new_db_module_id,
    ):
        exec_act_kwargs.exec_ip = spider["ip"]
        exec_act_kwargs.cluster = {
            "cluster_id": cluster.id,
            "immutable_domain": cluster.immute_domain,
            "auto_incr_value": spider["incr_number"],
            "pkg_id": global_pkg_id if global_pkg_id else spider["pkg_id"],
            "install_spider_role": role,
        }
        acts_list.append(
            {
                "act_name": _("安装Spider实例"),
                "act_component_code": InstallSpiderWithCopyConfigComponent.code,
                "kwargs": asdict(exec_act_kwargs),
            }
        )
    sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 判断添加的角色来是否安装中控实例，spider-mnt不需要安装
    if not is_add_spider_mnt:
        acts_list = []
        for ctl_ip in add_spider_masters:
            exec_act_kwargs.exec_ip = ctl_ip["ip"]
            exec_act_kwargs.cluster = {"immutable_domain": cluster.immute_domain}
            exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.get_install_spider_ctl_payload.__name__
            acts_list.append(
                {
                    "act_name": _("安装Spider集群中控实例"),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(exec_act_kwargs),
                }
            )
        sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段6 添加 spider 内置账号 + 路由 (封装为公共子流程, 见 add_spider_routing_sub_flow)
    # mysql.servers 兜底读出共享密码, 与 Python 旧版 _read_ctl_pass 等价。
    # 冷启动灾难恢复时延后到独立阶段，此处跳过
    if not cold_disaster_recover:
        sub_pipeline.add_sub_pipeline(
            sub_flow=add_spider_routing_sub_flow(
                root_id=root_id,
                parent_global_data=parent_global_data,
                param=AddSpiderRoutingSubFlowParam(
                    cluster=cluster,
                    add_spiders=add_spider_masters,
                    add_spider_role=role,
                    spider_pass=tdbctl_pass,
                    is_autofix=is_autofix,
                ),
            )
        )

    if is_clone_user:
        if not tmp_spider:
            raise AddSpiderNodeFailedException(
                message=_(
                    "[{}]构建流程失败，集群找不到相应角色[{}]的且running状态的spider实例作为权限克隆的来源，请检查集群".format(
                        cluster.immute_domain, TenDBClusterSpiderRole.SPIDER_MASTER
                    )
                )
            )

        sub_pipeline.add_sub_pipeline(
            spider_clone_grants_from_file_subflow(
                root_id=root_id,
                data=copy.deepcopy(parent_global_data),
                bk_cloud_id=cluster.bk_cloud_id,
                bk_biz_id=cluster.bk_biz_id,
                source_address=tmp_spider.ip_port,
                dest_addresses=[
                    f"{spider['ip']}{AUTH_ADDRESS_DIVIDER}{tmp_spider.port}" for spider in add_spider_masters
                ],
            )
        )

    if not is_add_spider_mnt:
        # 阶段8 待添加中控实例建立主从数据同步关系
        ctl_master_port_str = str(int(parent_global_data["ctl_port"]))
        if cold_disaster_recover:
            if len(add_spider_masters) > 1:
                first_ctl = add_spider_masters[0]
                rest_ctls = add_spider_masters[1:]
                sub_pipeline.add_act(
                    act_name=_("构建spider中控集群同步"),
                    act_component_code=SyncMasterComponent.code,
                    kwargs=asdict(
                        MysqlSyncMasterKwargs(
                            bk_biz_id=cluster.bk_biz_id,
                            bk_cloud_id=cluster.bk_cloud_id,
                            priv_role=PrivRole.TDBCTL,
                            master=Instance(host=first_ctl["ip"], port=ctl_master_port_str),
                            slaves=[Instance(host=s["ip"], port=ctl_master_port_str) for s in rest_ctls],
                            is_gtid=True,
                            is_add_any=True,
                            # 冷启动的主中控是新装实例，没有 repl。is_add_any 时只有打开此项才会给主中控授权。
                            is_master_add_priv=True,
                        )
                    ),
                )
        else:
            ctl_master = cluster.tendbcluster_ctl_primary_address()
            ctl_master_ip = ctl_master.split(IP_PORT_DIVIDER)[0]
            ctl_master_port = ctl_master.split(IP_PORT_DIVIDER)[1]
            sub_pipeline.add_act(
                act_name=_("构建spider中控集群同步"),
                act_component_code=SyncCtlMasterComponent.code,
                kwargs=asdict(
                    SpiderSyncCtlMasterKwargs(
                        cluster_id=cluster.id,
                        bk_biz_id=cluster.bk_biz_id,
                        bk_cloud_id=cluster.bk_cloud_id,
                        priv_role=PrivRole.TDBCTL,
                        master=Instance(host=ctl_master_ip, port=ctl_master_port),
                        slaves=[Instance(host=s["ip"], port=ctl_master_port) for s in add_spider_masters],
                        is_gtid=True,
                        is_add_any=True,
                        is_master_add_priv=False,
                    )
                ),
            )

        # 冷恢复场景：主域名绑定延后到路由/表结构/权限恢复全部完成后，由上层 DR 流程统一绑回
        # （见 spider_layer_disaster_recover_flow._build_master_routing_segment），避免域名指向不可用的 Spider
        if not cold_disaster_recover:
            entrysub_process = BuildEntrysManageSubflow(
                root_id=root_id,
                ticket_data=parent_global_data,
                op_type=DnsOpType.CREATE,
                param={
                    "cluster_id": cluster.id,
                    "port": tmp_spider.port,
                    "add_ips": [ip_info["ip"] for ip_info in add_spider_masters],
                },
            )
            sub_pipeline.add_sub_pipeline(sub_flow=entrysub_process)
        tag = "master"

    return sub_pipeline.build_sub_process(sub_name=_("集群[{}]添加spider {}节点".format(cluster.name, tag)))


def build_ctl_replication_with_gtid(
    root_id: str,
    parent_global_data: dict,
    bk_cloud_id: int,
    ctl_primary: str,
    ctl_secondary_list: list,
):
    """
    添加新的定义ctl建立基于gtid的主从同步
    """
    extend = {
        "mysql_port": int(ctl_primary.split(":")[1]),
        "master_ip": ctl_primary.split(":")[0],
        "slaves": [ip_info["ip"] for ip_info in ctl_secondary_list],
    }

    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)
    sub_pipeline.add_act(
        act_name=_("新增repl帐户"),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(
            ExecActuatorKwargs(
                bk_cloud_id=bk_cloud_id,
                exec_ip=ctl_primary.split(":")[0],
                get_mysql_payload_func=MysqlActPayload.get_grant_repl_for_ctl_payload.__name__,
                cluster=extend,
            )
        ),
    )
    acts_list = []
    for tdbctl in ctl_secondary_list:
        acts_list.append(
            {
                "act_name": _("建立主从关系"),
                "act_component_code": ExecuteDBActuatorScriptComponent.code,
                "kwargs": asdict(
                    ExecActuatorKwargs(
                        bk_cloud_id=bk_cloud_id,
                        exec_ip=tdbctl["ip"],
                        get_mysql_payload_func=MysqlActPayload.get_change_master_for_gitd_payload.__name__,
                        cluster=extend,
                    )
                ),
            }
        )

    sub_pipeline.add_parallel_acts(acts_list=acts_list)
    return sub_pipeline.build_sub_process(sub_name=_("建立spider-ctl数据同步"))


def reduce_spiders_flow(
    cluster: Cluster,
    reduce_spiders: list,
    root_id: str,
    parent_global_data: dict,
    spider_role: TenDBClusterSpiderRole,
    is_rebuild: bool = False,
    is_disaster_recover: bool = False,
):
    """
    减少spider节点的子流程, 提供给集群缩容接入层或者替换类单据所用
    @param cluster: 待操作的集群
    @param reduce_spiders: 待卸载的spider节点机器信息
    @param root_id: flow流程的root_id
    @param parent_global_data: 本次子流程的对应上层流程的全局只读上下文
    @param spider_role: 本次操作的spider角色
    @param is_rebuild: 是否是重建场景, 默认为False， 如果Ture则代表进入重建场景，不做清理元数据处理
    """

    # ToDo 这里的代码有点重复了, 实际上这个函数就应该直接接收下面 2 个参数
    # 但是因为没有全部修改, 所以先这样冗余一下
    # 这种处理其实隐含了一个前提就是一个ip只能有一个port
    available_spider_addresses = []
    unavailable_spider_addresses = []
    for pi in ProxyInstance.objects.filter(machine__ip__in=[i["ip"] for i in reduce_spiders], cluster=cluster):
        if pi.status == InstanceStatus.UNAVAILABLE:
            unavailable_spider_addresses.append(pi.ip_port)
        else:
            available_spider_addresses.append(pi.ip_port)

    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    # 拼接执行原子任务活动节点需要的通用的私有参数结构体, 减少代码重复率，但引用时注意内部参数值传递的问题
    exec_act_kwargs = ExecActuatorKwargs(
        cluster_type=ClusterType.TenDBCluster,
        bk_cloud_id=cluster.bk_cloud_id,
    )

    # 获取集群对应的spider端口
    spider_port = cluster.proxyinstance_set.first().port
    spider_admin_port = cluster.proxyinstance_set.first().admin_port

    # 先回收集群所有服务实例内容，避免出现误报监控
    del_instance_list = []
    for spider in reduce_spiders:
        del_instance_list.append({"ip": spider["ip"], "port": spider_port})

    sub_pipeline.add_act(
        act_name=_("删除注册CC系统的服务实例"),
        act_component_code=DelCCServiceInstComponent.code,
        kwargs=asdict(
            DelServiceInstKwargs(
                cluster_id=cluster.id,
                del_instance_list=del_instance_list,
            )
        ),
    )

    # 阶段1 清理机器配置，这里不需要做实例级别的配置清理，因为目前平台spider的单机单实例部署，专属一套集群
    # 卸载前先清理，避免出现误告

    # 下发spider安装介质包
    trans_actuator_acts = []
    if available_spider_addresses:
        trans_actuator_acts.append(
            {
                "act_name": _("下发db-actuator介质"),
                "act_component_code": TransFileComponent.code,
                "kwargs": asdict(
                    DownloadMediaKwargs(
                        bk_cloud_id=cluster.bk_cloud_id,
                        exec_ip=[addr.split(":")[0] for addr in available_spider_addresses],
                        file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                    )
                ),
            }
        )
    if unavailable_spider_addresses:
        trans_actuator_acts.append(
            {
                "act_name": _("unavailable 机器 下发db-actuator介质"),
                "act_component_code": TransFileComponent.code,
                "kwargs": asdict(
                    DownloadMediaKwargs(
                        bk_cloud_id=cluster.bk_cloud_id,
                        exec_ip=[addr.split(":")[0] for addr in unavailable_spider_addresses],
                        file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                    )
                ),
                "error_ignorable": True,
            }
        )

    sub_pipeline.add_parallel_acts(acts_list=trans_actuator_acts)

    exec_act_kwargs.exec_ip = [ip_info["ip"] for ip_info in reduce_spiders]  # 这行留着，因为下面可能需要的
    exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.get_clear_machine_crontab.__name__

    clear_machine_acts = []
    if available_spider_addresses:
        exec_act_kwargs.exec_ip = [addr.split(":")[0] for addr in available_spider_addresses]
        clear_machine_acts.append(
            {
                "act_name": _("清理机器周边配置"),
                "act_component_code": SpiderRemoteClearMachineComponent.code,
                "kwargs": asdict(exec_act_kwargs),
            }
        )

    if unavailable_spider_addresses:
        exec_act_kwargs.exec_ip = [addr.split(":")[0] for addr in unavailable_spider_addresses]
        clear_machine_acts.append(
            {
                "act_name": _("清理unavailable机器周边配置"),
                "act_component_code": SpiderRemoteClearMachineComponent.code,
                "kwargs": asdict(exec_act_kwargs),
                "error_ignorable": True,
            }
        )

    sub_pipeline.add_parallel_acts(acts_list=clear_machine_acts)

    # 阶段2 卸载相关db组件
    acts_list = []
    exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.get_uninstall_spider_payload.__name__
    exec_act_kwargs.cluster = {"spider_port": spider_port}
    for addr in available_spider_addresses:
        exec_act_kwargs.exec_ip = addr.split(":")[0]
        acts_list.append(
            {
                "act_name": _("卸载spider实例"),
                "act_component_code": ExecuteDBActuatorScriptComponent.code,
                "kwargs": asdict(exec_act_kwargs),
            }
        )

    for addr in unavailable_spider_addresses:
        exec_act_kwargs.exec_ip = addr.split(":")[0]
        acts_list.append(
            {
                "act_name": _("卸载unavailable spider实例"),
                "act_component_code": ExecuteDBActuatorScriptComponent.code,
                "kwargs": asdict(exec_act_kwargs),
                "error_ignorable": True,
            }
        )

    sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段3 如果这次卸载的是spider-master，需要卸载对应的中控实例
    if spider_role == TenDBClusterSpiderRole.SPIDER_MASTER.value:
        # 回收对应ctl的路由信息，如果涉及到ctl primary，先切换，再回收
        if not is_disaster_recover:
            reduce_ctls = cluster.proxyinstance_set.filter(
                machine__ip__in=[ip_info["ip"] for ip_info in reduce_spiders]
            )
            sub_pipeline.add_sub_pipeline(
                sub_flow=reduce_ctls_routing(
                    root_id=root_id,
                    parent_global_data=parent_global_data,
                    cluster=cluster,
                    reduce_ctls=list(reduce_ctls),
                )
            )

        # 卸载ctl的进程
        acts_list = []
        exec_act_kwargs.get_mysql_payload_func = MysqlActPayload.get_uninstall_spider_ctl_payload.__name__
        exec_act_kwargs.cluster = {"spider_ctl_port": spider_admin_port}
        for addr in available_spider_addresses:
            exec_act_kwargs.exec_ip = addr.split(":")[0]
            acts_list.append(
                {
                    "act_name": _("卸载中控实例"),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(exec_act_kwargs),
                }
            )

        for addr in unavailable_spider_addresses:
            exec_act_kwargs.exec_ip = addr.split(":")[0]
            acts_list.append(
                {
                    "act_name": _("卸载unavailable中控实例"),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(exec_act_kwargs),
                    "error_ignorable": True,
                }
            )

        sub_pipeline.add_parallel_acts(acts_list=acts_list)

    # 阶段4 清空相关集群元信息；相关的cmdb注册信息
    # 如果是重建场景，is_rebuild=True, 则不需要做删除实例元数据
    if not is_rebuild:
        sub_pipeline.add_act(
            act_name=_("清理db_meta元信息"),
            act_component_code=SpiderDBMetaComponent.code,
            kwargs=asdict(
                DBMetaOPKwargs(
                    db_meta_class_func=SpiderDBMeta.reduce_spider_nodes_apply.__name__,
                )
            ),
        )

    return sub_pipeline.build_sub_process(sub_name=_("下架spider节点"))


def reduce_ctls_routing(root_id: str, parent_global_data: dict, cluster: Cluster, reduce_ctls: list):
    """
    根据回收spider-ctl，构建专属的中控实例路由删除的子流程
    """
    reduce_ctl_primary = None
    reduce_ctl_secondary_list = []

    # 计算每个待回收的ctl的角色，分配下架行为
    for ctl in reduce_ctls:
        if f"{ctl.machine.ip}{IP_PORT_DIVIDER}{ctl.admin_port}" == cluster.tendbcluster_ctl_primary_address():
            # 本次回收事件涉及到ctl主节点回收，则加入这次回收流程
            reduce_ctl_primary = f"{ctl.machine.ip}{IP_PORT_DIVIDER}{ctl.admin_port}"
        else:
            reduce_ctl_secondary_list.append({"ip": ctl.machine.ip})

    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    if reduce_ctl_primary:
        # 选择新节点作为primary，过滤待回收的节点
        sub_pipeline.add_act(
            act_name=_("切换ctl中控集群"),
            act_component_code=CtlSwitchToSlaveComponent.code,
            kwargs=asdict(
                CtlSwitchToSlaveKwargs(
                    cluster_id=cluster.id,
                    reduce_ctl_primary=reduce_ctl_primary,
                    reduce_ctl_secondary_list=reduce_ctl_secondary_list,
                )
            ),
        )

    if reduce_ctl_secondary_list:
        sub_pipeline.add_act(
            act_name=_("回收中控实例路由信息"),
            act_component_code=DropSpiderRoutingComponent.code,
            kwargs=asdict(
                DropSpiderRoutingKwargs(
                    cluster_id=cluster.id,
                    reduce_spiders=reduce_ctl_secondary_list,
                    is_reduce_tdbctl=True,
                )
            ),
        )

    if reduce_ctl_primary:
        # 检测中控同步是否正常
        sub_pipeline.add_act(
            act_name=_("检测中控集群切换后同步是否健康"),
            act_component_code=CheckTDBCTlSecondaryHealthComponent.code,
            kwargs=asdict(CheckTDBCTlSecondaryHealthComponent.kwargs(cluster_id=cluster.id)),
        )

    return sub_pipeline.build_sub_process(sub_name=_("删除中控的路由节点"))


def remote_migrate_switch_sub_flow(
    uid: str,
    root_id: str,
    cluster: Cluster,
    migrate_tuples: list,
    created_by: str,
):
    """
    定义成对迁移的切换子流程
    @param uid: flow流程的uid
    @param root_id: flow流程的root_id
    @param cluster: 关联的cluster对象
    @param migrate_tuples: 成对迁移关联的实例信息，每个元素的结构体如下：
    {
        “old_master”: "ip:port",
        “old_slave”: "ip:port",
        “new_master”: "ip:port",
        “new_slave”: "ip:port
    } ...
    @param created_by: 提单者
    """
    # 获取cluster对应的中控primary
    # ctl_primary = cluster.tendbcluster_ctl_primary_address()

    # 获取所有接入层正在running 状态的spider列表
    spiders = cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING)

    # 默认预检测连接情况、同步延时、checksum校验结果
    parent_global_data = {
        "uid": uid,
        "root_id": root_id,
        "cluster_id": cluster.id,
        "slave_delay_check": True,
        "migrate_tuples": migrate_tuples,
        "tdbctl_pass": get_random_string(length=10),
        "bk_biz_id": cluster.bk_biz_id,
        "created_by": created_by,
    }

    sub_pipeline = SubBuilder(root_id=root_id, data=parent_global_data)

    # 由于获取集群的中控primary改成在flow运行期间获取
    # 那么下发最新版本的db-actuator介质，由只下发中控primary所在机器，改成集群所有spider机器
    # 这样做构造flow时候不需要知道primary是谁，同时避免flow运行期间中控集群发生切换
    # 造成flow的不可逆的影响
    sub_pipeline.add_act(
        act_name=_("下发db-actuator介质"),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(
            DownloadMediaKwargs(
                bk_cloud_id=cluster.bk_cloud_id,
                exec_ip=[s.machine.ip for s in spiders],
                file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
            )
        ),
    )

    # 切换前做预检测
    verify_checksum_tuples = []
    instances = []
    for m in migrate_tuples:
        # old_master-> new_master ; new_master -> new_slave 都需要检测checksum结果
        verify_checksum_tuples.append({"master": m["old_master"], "slave": m["new_master"]})
        # verify_checksum_tuples.append({"master": m["new_master"], "slave": m["new_slave"]})
        instances.append(m["new_master"])
        instances.append(m["new_slave"])

    # 走动态获取spider节点通过，检测节点是否存在链接
    sub_pipeline.add_sub_pipeline(
        sub_flow=check_sub_flow(
            uid=uid,
            root_id=root_id,
            cluster=cluster,
            is_verify_checksum=True,
            is_dynamic_check_client_conn=True,
            check_client_conn_role=CheckClientConnRole.SPIDER,
            verify_checksum_tuples=verify_checksum_tuples,
        )
    )

    clone_sub_pipes = []
    for tuple_info in migrate_tuples:
        clone_sub_pipes.append(
            mysql_clone_grants_from_file_subflow(
                root_id=root_id,
                data=copy.deepcopy(parent_global_data),
                bk_cloud_id=cluster.bk_cloud_id,
                bk_biz_id=cluster.bk_biz_id,
                source_address=f"{tuple_info['old_master']}",
                dest_addresses=[f"{tuple_info['new_master']}"],
            )
        )
        clone_sub_pipes.append(
            mysql_clone_grants_from_file_subflow(
                root_id=root_id,
                data=copy.deepcopy(parent_global_data),
                bk_cloud_id=cluster.bk_cloud_id,
                bk_biz_id=cluster.bk_biz_id,
                source_address=f"{tuple_info['old_slave']}",
                dest_addresses=[f"{tuple_info['new_slave']}"],
            )
        )

    sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=clone_sub_pipes)

    sub_pipeline.add_act(
        act_name=_("切换期间屏蔽新机器告警30分钟"),
        act_component_code=AddAlarmShieldComponent.code,
        kwargs={
            "duration_seconds": 30 * 60,
            "description": cluster.immute_domain,
            "dimensions": [
                {
                    "name": "instance_host",
                    "values": list(set([ins.split(IP_PORT_DIVIDER)[0] for ins in instances])),
                }
            ],
        },
    )
    sub_pipeline.add_act(
        act_name=_("执行成对切换"),
        act_component_code=RemoteMigrateCutOverComponent.code,
        kwargs={},
    )
    sub_pipeline.add_act(
        act_name=DisableAlarmShieldComponent.node_name, act_component_code=DisableAlarmShieldComponent.code, kwargs={}
    )

    return sub_pipeline.build_sub_process(sub_name=_("[{}]成对切换".format(cluster.name)))
