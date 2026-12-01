# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBCluster 路由一致性组合式校验器(独立实现, 与巡检侧 _cluster_routing_check 系列解耦)

模块职责: 为 TenDBCluster 各单据的 flow validator 提供可自由组合的路由一致性校验能力。

校验体系为"三方对账":
- DBMeta 元数据(期望值)
- ctl primary 权威路由表(实际值, mysql.servers)
- 各 spider 节点本地路由表(实际值, mysql.servers)

提供 5 个独立可组合的校验方法, 不同单据的 flow validator 可自由组合拼装自己的校验结果;
每个方法均支持传入 ips 做精准校验(只比对与指定 IP 相关的节点/分片), 不传则全量比对:
- check_spider_nodes_routing:        接入层路由比对(spider 节点 vs 中控 SPIDER/SPIDER_SLAVE 条目)
- check_storage_shard_routing:       存储层分片路由比对(分片 master/slave vs SPT{N}/SPT_SLAVE{N} 条目)
- check_ctl_nodes_routing:           中控路由比对(ctl 地址 vs TDBCTL 条目)
- check_duplicate_endpoint_routing:  路由质量比对(同一实例被多条路由重复指向)
- check_spider_local_routing:        节点本地路由比对(按角色消费子集 vs ctl primary 权威集)
- check_node_routing_for_target_instances: 目标实例在 spider 节点本地路由的合法性排查(ctl primary 定位 + 角色架构两条规则)
- check_routing_nodes_connectivity:  路由节点连通性探活(经 ctl primary 转发执行 select 1)

与上下游的边界:
- 上游为各单据的 flow validator, 通过组合 check_* 方法拼装自己的校验结果
- 下游依赖 DBMeta 元数据查询与 DRS 短连接 RPC(只读查询, 不做任何变更)

明确不检测(已审核拍板):
- Server_name 命名不规范提不出分片序号的记录, 忽略
- Server_name 唯一性, 由 tdbctl 维护, 不检测
- spider 节点之间互比(等价于各自对 ctl primary 比对)
- mnt 节点/ctl slave 节点的本地路由(后续按需扩展)
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from django.utils.translation import gettext_lazy as _

from backend.components import DRSApi
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import ClusterType, InstancePhase, InstanceStatus, TenDBClusterSpiderRole
from backend.db_meta.models import Cluster, ProxyInstance
from backend.flow.engine.bamboo.scene.spider.common.exceptions import NormalSpiderFlowException
from backend.flow.engine.validate.exceptions import TicketDataException

logger: logging.Logger = logging.getLogger("flow")

# mysql.servers 查询 SQL: 所有比对只依赖这四列, 显式指定列避免带出 Password 敏感列
SERVERS_QUERY_SQL: str = "select Server_name, Host, Port, Wrapper from mysql.servers"

# 存储层 Wrapper -> 分片序号前缀的映射: 按 Wrapper 区分前缀, 避免 SPT_SLAVE0 误匹配 SPT 前缀
_SHARD_PREFIX_MAP: Dict[str, str] = {"mysql": "SPT", "mysql_slave": "SPT_SLAVE"}

# 连通性探活的线程池并发数(实测 DRS 多命令请求遇到错误命令会中止后续命令,
# 因此探活按节点独立发 DRS 调用, 用线程池并发控制整体耗时)
_CONNECTIVITY_PROBE_WORKERS: int = 5

# 节点本地路由存在非法条目时的紧急修复提示: 在中控 primary 上执行 flush routing,
# 会把 ctl primary 的权威路由重新下发同步到各 spider 节点(命令不接收 Server_name, 全量下发;
# 用法与 switch_remote_slave_routing / spider_dr_retain_routing / group_judge 的指引一致)
_ILLEGAL_ROUTING_FIX_CMD: str = _("在中控 primary 上执行 tdbctl flush routing(tc_admin=1, 重新下发权威路由到各节点)")


class RoutingCheckType:
    """检测项标签常量类, 用于 RoutingIssue 归类与错误信息拼接。

    职责:
        - 集中定义各校验方法产出的检测项标签, 供 RoutingIssue.check 字段取值
        - 下游可按标签对问题列表做分组 / 过滤 / 定位到具体校验方法

    线程安全: 是(纯常量类, 无可变状态)
    边界:
        - 标签值与各 check_* 方法的语义一一对应, 新增校验方法需同步新增标签
    """

    SPIDER_ROUTING: str = "spider_routing"
    SHARD_ROUTING: str = "shard_routing"
    CTL_ROUTING: str = "ctl_routing"
    DUPLICATE_ENDPOINT: str = "duplicate_endpoint"
    LOCAL_ROUTING: str = "local_routing"
    NODE_TARGET_ROUTING: str = "node_target_routing"
    NODE_CONNECTIVITY: str = "node_connectivity"


@dataclass
class RoutingEntry:
    """mysql.servers 中的一条路由记录(纯数据结构)。

    职责:
        - 承载单条路由的四要素: Server_name / Host / Port / Wrapper
        - endpoint 属性提供 "ip:port" 形式的实例地址, 供比对与报错拼接

    使用方式:
        entry = RoutingEntry(server_name="SPT0", host="1.1.1.1", port=3306, wrapper="mysql")
        entry.endpoint  # -> "1.1.1.1:3306"

    线程安全: 是(无可变共享状态)
    边界:
        - 字段由 _parse_entry 从 DRS 查询行构造, 解析失败由上游抛 NormalSpiderFlowException
    """

    server_name: str
    host: str
    port: int
    wrapper: str

    @property
    def endpoint(self) -> str:
        """拼接 "ip:port" 形式的实例地址。

        :return: "{host}{IP_PORT_DIVIDER}{port}" 字符串
        """
        return f"{self.host}{IP_PORT_DIVIDER}{self.port}"


@dataclass
class RoutingIssue:
    """一条校验发现的问题(纯数据结构)。

    职责:
        - 承载单条校验问题: check(检测项标签, 见 RoutingCheckType) + message(人话描述)
        - __str__ 输出 "[check] message", 便于日志与错误文本拼接

    使用方式:
        issue = RoutingIssue(RoutingCheckType.SPIDER_ROUTING, _("节点缺失"))
        str(issue)  # -> "[spider_routing] 节点缺失"

    线程安全: 是(无可变状态)
    边界:
        - message 已经过 gettext 翻译, 拼接时直接使用, 不再二次 format
    """

    check: str
    message: str

    def __str__(self) -> str:
        """输出 "[check] message" 形式的单行文本。

        :return: 可读的问题描述字符串
        """
        return f"[{self.check}] {self.message}"


def issues_to_error_msg(issues: List[RoutingIssue]) -> str:
    """把问题列表拼接为错误文本, 方便 flow validator 拼装自己的校验结果。

    功能说明 / 怎么做:
        - 逐条调用 RoutingIssue.__str__ 输出 "[check] message", 以 "; " 连接

    :param issues: 校验问题列表, 元素结构见 RoutingIssue
    :return: 拼接后的错误文本; 空列表返回空串

    边界 / 异常:
        - issues 为空 -> 返回空串, 是否视为校验通过由调用方决定
    """
    return "; ".join(str(issue) for issue in issues)


class TenDBClusterRoutingValidator:
    """TenDBCluster 路由一致性组合式校验器。

    职责:
        - 对集群路由做"三方对账": DBMeta 元数据(期望值) / ctl primary 权威路由表(实际值,
          mysql.servers) / 各 spider 节点本地路由表(实际值, mysql.servers)
        - 提供多个独立可组合的校验方法, 不同单据的 flow validator 可自由组合拼装校验结果
        - 每个方法均支持传入 ips 做精准校验(只比对与指定 IP 相关的节点/分片), 不传则全量比对

    使用方式:
        validator = TenDBClusterRoutingValidator(cluster)

        # 组合式: 各单据 validator 按需组合, 拼装自己的校验结果
        issues = validator.check_storage_shard_routing(ips=["2.2.2.2"])   # 只校验指定 ip 相关的分片路由
        issues += validator.check_spider_nodes_routing()

        # 全量入口
        issues = validator.validate_all_routing()

    线程安全: 否(存在 ctl 路由缓存等实例状态, 不要跨线程共享同一实例)

    边界 / 异常(错误语义):
        - 基础设施类错误(获取 primary 失败/DRS 查询失败) -> 抛 NormalSpiderFlowException, 不伪装成比对结果
        - 比对差异 -> 返回 List[RoutingIssue], 空列表表示通过
        - 本地路由比对中单个节点查询失败 -> 记为一条问题并跳过, 不打断其余节点
    """

    def __init__(self, cluster: Cluster) -> None:
        """轻校验并保存集群上下文(不做任何 IO / DRS 调用)。

        :param cluster: 目标集群模型实例, 必须为 TenDBCluster 类型
        :return: 无

        边界 / 异常:
            - cluster 非 TenDBCluster 类型 -> 抛 TicketDataException(无中控节点, 无法校验)
        """
        if cluster.cluster_type != ClusterType.TenDBCluster.value:
            raise TicketDataException(_("{} 类型集群没有中控节点, 无法做路由一致性校验".format(cluster.cluster_type)))
        self.cluster: Cluster = cluster
        self._ctl_primary_address: Optional[str] = None
        self._ctl_routing_cache: Optional[List[RoutingEntry]] = None

    # ==================== 数据获取 ====================

    def fetch_ctl_routing(self, refresh: bool = False) -> List[RoutingEntry]:
        """查询 ctl primary 的权威路由表(结果缓存, 多方法组合只查一次 DRS)。

        功能说明 / 怎么做:
            - 通过集群元数据解析 ctl primary 地址, DRS 短连接执行 SERVERS_QUERY_SQL
            - 首次查询后缓存路由与 ctl primary 地址, 供后续方法与连通性探活复用

        :param refresh: 是否强制重新查询并刷新缓存, 默认 False(命中缓存直接返回)
        :return: ctl primary 的 mysql.servers 全量条目列表, 元素结构见 RoutingEntry

        边界 / 异常:
            - 查询结果为空 -> 抛 NormalSpiderFlowException(路由表疑似异常)
            - DRS 查询失败 -> 由 _query_servers 抛 NormalSpiderFlowException
        """
        if refresh or self._ctl_routing_cache is None:
            address = self.cluster.tendbcluster_ctl_primary_address(v2=True)
            entries = [self._parse_entry(row) for row in self._query_servers(address)]
            if not entries:
                raise NormalSpiderFlowException(_("ctl primary {} 的 mysql.servers 为空, 路由表疑似异常".format(address)))
            # 缓存 ctl primary 地址, 供连通性探活等后续命令下发复用
            self._ctl_primary_address = address
            self._ctl_routing_cache = entries
        return self._ctl_routing_cache

    def _query_servers(self, address: str) -> List[Dict]:
        """在指定节点执行 DRS 查询 mysql.servers。

        :param address: 目标节点地址, "ip:port" 形式
        :return: DRS 返回的 mysql.servers 行列表(dict)

        边界 / 异常:
            - DRS 返回 error_msg -> 抛 NormalSpiderFlowException, 携带节点地址与错误原文
        """
        res = DRSApi.v2_short_rpc(
            {
                "addresses": [address],
                "cmds": [SERVERS_QUERY_SQL],
                "force": False,
                "bk_cloud_id": self.cluster.bk_cloud_id,
                "skip_set_names": True,
            }
        )
        if res[0]["error_msg"]:
            raise NormalSpiderFlowException(_("查询 {} 的 mysql.servers 失败: {}".format(address, res[0]["error_msg"])))
        return res[0]["cmd_results"][0]["table_data"]

    @staticmethod
    def _parse_entry(row: Dict) -> RoutingEntry:
        """把 DRS 查询行解析为 RoutingEntry。

        :param row: mysql.servers 单行记录, 需含 Server_name/Host/Port/Wrapper 四列
        :return: 解析后的路由条目

        边界 / 异常:
            - 列缺失 / 类型不合法 -> 抛 NormalSpiderFlowException, 携带原始行与异常原因
        """
        try:
            return RoutingEntry(
                server_name=str(row["Server_name"]),
                host=str(row["Host"]),
                port=int(row["Port"]),
                wrapper=str(row["Wrapper"]),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise NormalSpiderFlowException(_("解析 mysql.servers 记录失败: {}({})".format(row, e)))

    # ==================== 元数据侧(期望值) ====================

    def _online_spiders(self, roles: List[str]) -> List[ProxyInstance]:
        """获取元数据中 ONLINE 且非 UNAVAILABLE 的指定角色 spider 实例。

        :param roles: spider 角色列表, 取值见 TenDBClusterSpiderRole
        :return: spider 实例列表(ProxyInstance), 空列表表示无符合条件的节点
        """
        return list(
            self.cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role__in=roles,
                phase=InstancePhase.ONLINE.value,
            ).exclude(status=InstanceStatus.UNAVAILABLE.value)
        )

    @staticmethod
    def _endpoint(instance: ProxyInstance) -> str:
        """拼接实例的 "ip:port" 地址。

        :param instance: spider 实例
        :return: "{ip}{IP_PORT_DIVIDER}{port}" 字符串
        """
        return f"{instance.machine.ip}{IP_PORT_DIVIDER}{instance.port}"

    @staticmethod
    def _ip_of(endpoint: str) -> str:
        """从 "ip:port" 地址提取 ip。

        :param endpoint: "ip:port" 形式的实例地址
        :return: ip 部分
        """
        return endpoint.split(IP_PORT_DIVIDER)[0]

    def _metadata_spider_map(self) -> Dict[str, Set[str]]:
        """构造期望的接入层路由映射: wrapper -> {ip:port}。

        功能说明 / 怎么做:
            - spider_master/mnt 记为 SPIDER, spider_slave 记为 SPIDER_SLAVE(与 mysql.servers 条目语义对齐)

        :return: {"SPIDER": {...}, "SPIDER_SLAVE": {...}}, 值为 endpoint 集合
        """
        spider_map: Dict[str, Set[str]] = {"SPIDER": set(), "SPIDER_SLAVE": set()}
        for spider in self._online_spiders(
            [TenDBClusterSpiderRole.SPIDER_MASTER.value, TenDBClusterSpiderRole.SPIDER_MNT.value]
        ):
            spider_map["SPIDER"].add(self._endpoint(spider))
        for spider in self._online_spiders([TenDBClusterSpiderRole.SPIDER_SLAVE.value]):
            spider_map["SPIDER_SLAVE"].add(self._endpoint(spider))
        return spider_map

    def _metadata_shard_map(self) -> Dict[Tuple[int, str], str]:
        """构造期望的存储层路由映射: (shard_id, master/slave) -> ip:port。

        功能说明 / 怎么做:
            - 遍历集群 storageset, ejector 记为 master, receiver 记为 slave

        :return: 分片路由字典, 键为 (shard_id, 角色)
        """
        shard_map: Dict[Tuple[int, str], str] = {}
        for storage_set in self.cluster.tendbclusterstorageset_set.all():
            shard_tuple = storage_set.storage_instance_tuple
            shard_map[(storage_set.shard_id, "master")] = self._endpoint(shard_tuple.ejector)
            shard_map[(storage_set.shard_id, "slave")] = self._endpoint(shard_tuple.receiver)
        return shard_map

    def _metadata_ctl_set(self) -> Set[str]:
        """构造期望的中控路由集合(ctl 端口 = spider_master 端口 + 1000)。

        :return: ctl 节点 "ip:port" 地址集合
        """
        ctl_set: Set[str] = set()
        for spider in self._online_spiders([TenDBClusterSpiderRole.SPIDER_MASTER.value]):
            ctl_set.add(f"{spider.machine.ip}{IP_PORT_DIVIDER}{spider.port + 1000}")
        return ctl_set

    # ==================== 路由表侧(实际值) ====================

    @staticmethod
    def _extract_shard_id(server_name: str, prefix: str) -> Optional[int]:
        """从 Server_name 尾部提取分片序号: SPT0 -> 0, SPT_SLAVE10 -> 10。

        :param server_name: 路由条目名, 如 "SPT0" / "SPT_SLAVE10"
        :param prefix: 按 Wrapper 区分的条目前缀, 见 _SHARD_PREFIX_MAP
        :return: 分片序号; 提不出序号返回 None(该类记录已确认忽略不检测)
        """
        if server_name.startswith(prefix):
            match = re.search(r"\d+$", server_name[len(prefix) :])
            if match:
                return int(match.group())
        return None

    @classmethod
    def _parse_shard_map(cls, entries: List[RoutingEntry]) -> Dict[Tuple[int, str], str]:
        """把路由表存储层条目解析为 {(shard_id, master/slave): ip:port}。

        功能说明 / 怎么做:
            - 按 Wrapper 取分片序号前缀, 尾部数字即分片序号; mysql 记 master, mysql_slave 记 slave
            - 提不出序号 / Wrapper 不在 _SHARD_PREFIX_MAP 的条目跳过

        :param entries: 路由条目列表
        :return: 分片路由字典, 键为 (shard_id, 角色)
        """
        shard_map: Dict[Tuple[int, str], str] = {}
        for entry in entries:
            prefix = _SHARD_PREFIX_MAP.get(entry.wrapper)
            if prefix is None:
                continue
            shard_id = cls._extract_shard_id(entry.server_name, prefix)
            if shard_id is None:
                continue
            role = "master" if entry.wrapper == "mysql" else "slave"
            shard_map[(shard_id, role)] = entry.endpoint
        return shard_map

    # ==================== 通用比对内核 ====================

    @staticmethod
    def _diff_shard_map(
        check: str,
        actual_label: str,
        expected_label: str,
        expected: Dict[Tuple[int, str], str],
        actual: Dict[Tuple[int, str], str],
    ) -> List[RoutingIssue]:
        """(shard_id, 角色) -> endpoint 的双向比对内核: 漏 / 错 / 多。

        功能说明 / 怎么做:
            - 期望有实际无 -> 缺失; 两侧都有但指向不同 -> 指向不符; 实际有期望无 -> 多余(疑似残留)
            - 报错统一为 "{实际侧}与{期望侧}不一致, 请检查: ... {实际侧}取值, {期望侧}取值" 句式,
              明确标出两侧来源与各自取值, 便于人工核对

        :param check: 检测项标签, 见 RoutingCheckType
        :param actual_label: 报错中的实际侧描述(如 "中控路由表" / "节点 x 本地路由")
        :param expected_label: 报错中的期望侧描述(如 "元数据" / "ctl primary 权威路由")
        :param expected: 期望的分片路由(元数据侧)
        :param actual: 实际的分片路由(路由表侧)
        :return: 问题列表, 空列表表示两侧一致

        边界 / 异常:
            - 不抛异常, 差异全部收敛为问题条目; sorted 保证输出顺序稳定
        """
        issues: List[RoutingIssue] = []
        for key in sorted(expected.keys() - actual.keys()):
            issues.append(
                RoutingIssue(
                    check,
                    _(
                        "{}与{}不一致, 请检查: 分片 {} 的 {} 路由, {}缺失, {} {}".format(
                            actual_label, expected_label, key[0], key[1], actual_label, expected_label, expected[key]
                        )
                    ),
                )
            )
        for key in sorted(expected.keys() & actual.keys()):
            if expected[key] != actual[key]:
                issues.append(
                    RoutingIssue(
                        check,
                        _(
                            "{}与{}不一致, 请检查: 分片 {} 的 {} 路由, {} {}, {} {}".format(
                                actual_label,
                                expected_label,
                                key[0],
                                key[1],
                                actual_label,
                                actual[key],
                                expected_label,
                                expected[key],
                            )
                        ),
                    )
                )
        for key in sorted(actual.keys() - expected.keys()):
            issues.append(
                RoutingIssue(
                    check,
                    _(
                        "{}与{}不一致, 请检查: 分片 {} 的 {} 路由, {} {}(疑似残留), {}无对应分片".format(
                            actual_label, expected_label, key[0], key[1], actual_label, actual[key], expected_label
                        )
                    ),
                )
            )
        return issues

    # ==================== 组合式校验方法 ====================

    def check_spider_nodes_routing(self, ips: Optional[List[str]] = None) -> List[RoutingIssue]:
        """接入层路由比对: 元数据 spider_master(+mnt)/spider_slave 与中控 SPIDER/SPIDER_SLAVE 条目双向比对。

        :param ips: 只比对命中 ip 的节点(期望与实际两侧都过滤), 不传则全量
        :return: 问题列表, 空列表表示接入层路由一致

        边界 / 异常:
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        expected = self._metadata_spider_map()
        actual: Dict[str, Set[str]] = {"SPIDER": set(), "SPIDER_SLAVE": set()}
        for entry in self.fetch_ctl_routing():
            if entry.wrapper in actual:
                actual[entry.wrapper].add(entry.endpoint)

        if ips:
            ip_set = set(ips)
            expected = {
                wrapper: {endpoint for endpoint in endpoints if self._ip_of(endpoint) in ip_set}
                for wrapper, endpoints in expected.items()
            }
            actual = {
                wrapper: {endpoint for endpoint in endpoints if self._ip_of(endpoint) in ip_set}
                for wrapper, endpoints in actual.items()
            }

        issues: List[RoutingIssue] = []
        for wrapper in ("SPIDER", "SPIDER_SLAVE"):
            for endpoint in sorted(expected[wrapper] - actual[wrapper]):
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.SPIDER_ROUTING,
                        _("{} 节点在中控路由中缺失(Wrapper={})".format(endpoint, wrapper)),
                    )
                )
            for endpoint in sorted(actual[wrapper] - expected[wrapper]):
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.SPIDER_ROUTING,
                        _("中控路由存在多余 {} 条目 {}, 元数据无对应节点(疑似残留)".format(wrapper, endpoint)),
                    )
                )
        return issues

    def check_storage_shard_routing(
        self, ips: Optional[List[str]] = None, instances: Optional[List[str]] = None
    ) -> List[RoutingIssue]:
        """存储层分片路由比对: 元数据每分片 master(ejector)/slave(receiver) 与中控 SPT{N}/SPT_SLAVE{N} 条目比对。

        功能说明 / 怎么做:
            - 按 (shard_id, 角色) 精确比对 host:port, 双向"漏/错/多"(含主从对调/指向陌生 IP/remote 残留)

        :param ips: 只比对与指定 ip 相关的分片——元数据或路由表任一侧 endpoint 命中该 ip 的分片条目,
                    典型场景: 整机级排查; 不传则全量
        :param instances: 实例级精准过滤(ip:port)——只比对元数据或路由表任一侧 endpoint 精确命中
                          指定实例的分片条目, 典型场景: 原地重建单个 slave 实例时只校验该实例;
                          与 ips 同时传入时以 instances 为准
        :return: 问题列表, 空列表表示存储层路由一致

        边界 / 异常:
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        expected = self._metadata_shard_map()
        actual = self._parse_shard_map(self.fetch_ctl_routing())

        if instances:
            instance_set = set(instances)
            # 相关条目 = 元数据命中实例的分片 ∪ 路由表命中实例的分片,
            # 取并集保证"路由指错到陌生实例"的场景也能定位到对应分片并给出精确的"指向不符"报错
            related_keys = {key for key, endpoint in expected.items() if endpoint in instance_set} | {
                key for key, endpoint in actual.items() if endpoint in instance_set
            }
            expected = {key: expected[key] for key in related_keys if key in expected}
            actual = {key: actual[key] for key in related_keys if key in actual}
        elif ips:
            ip_set = set(ips)
            # 相关条目 = 元数据命中 ip 的分片 ∪ 路由表命中 ip 的分片,
            # 取并集保证"路由指错到陌生 ip"的场景也能定位到对应分片并给出精确的"指向不符"报错
            related_keys = {key for key, endpoint in expected.items() if self._ip_of(endpoint) in ip_set} | {
                key for key, endpoint in actual.items() if self._ip_of(endpoint) in ip_set
            }
            expected = {key: expected[key] for key in related_keys if key in expected}
            actual = {key: actual[key] for key in related_keys if key in actual}

        return self._diff_shard_map(RoutingCheckType.SHARD_ROUTING, _("中控路由表"), _("元数据"), expected, actual)

    def check_ctl_nodes_routing(self, ips: Optional[List[str]] = None) -> List[RoutingIssue]:
        """中控路由比对: 元数据 spider_master 的 ip:port+1000 与中控 TDBCTL 条目双向比对。

        :param ips: 只比对命中 ip 的中控节点, 不传则全量
        :return: 问题列表, 空列表表示中控路由一致

        边界 / 异常:
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        expected = self._metadata_ctl_set()
        actual = {entry.endpoint for entry in self.fetch_ctl_routing() if entry.wrapper == "TDBCTL"}

        if ips:
            ip_set = set(ips)
            expected = {endpoint for endpoint in expected if self._ip_of(endpoint) in ip_set}
            actual = {endpoint for endpoint in actual if self._ip_of(endpoint) in ip_set}

        issues: List[RoutingIssue] = []
        for endpoint in sorted(expected - actual):
            issues.append(
                RoutingIssue(
                    RoutingCheckType.CTL_ROUTING,
                    _("中控节点 {} 在路由表中缺失(Wrapper=TDBCTL)".format(endpoint)),
                )
            )
        for endpoint in sorted(actual - expected):
            issues.append(
                RoutingIssue(
                    RoutingCheckType.CTL_ROUTING,
                    _("路由表存在多余 TDBCTL 条目 {}, 元数据无对应中控(疑似残留)".format(endpoint)),
                )
            )
        return issues

    def check_duplicate_endpoint_routing(self, ips: Optional[List[str]] = None) -> List[RoutingIssue]:
        """路由质量比对: 同一 (host, port) 被多条路由重复指向(如两个分片条目指向同一实例)。

        :param ips: 只比对命中 ip 的实例, 不传则全量
        :return: 问题列表, 空列表表示无重复指向

        边界 / 异常:
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        endpoint_map: Dict[str, List[str]] = {}
        for entry in self.fetch_ctl_routing():
            if ips and entry.host not in set(ips):
                continue
            endpoint_map.setdefault(entry.endpoint, []).append(entry.server_name)

        issues: List[RoutingIssue] = []
        for endpoint, server_names in sorted(endpoint_map.items()):
            if len(server_names) > 1:
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.DUPLICATE_ENDPOINT,
                        _("同一实例 {} 被多条路由重复指向: {}".format(endpoint, ", ".join(sorted(server_names)))),
                    )
                )
        return issues

    def check_spider_local_routing(self, ips: Optional[List[str]] = None) -> List[RoutingIssue]:
        """节点本地路由比对: 各 spider 节点本地 mysql.servers 按角色消费子集, 与 ctl primary 权威集双向比对。

        功能说明 / 怎么做:
            - spider_master 校验 mysql(SPT) 全集, spider_slave 校验 mysql_slave(SPT_SLAVE) 全集
            - 取"角色消费子集"为最低要求语义, 本地表为 ctl primary 全量镜像的节点必然通过, 不会误报

        :param ips: 只比对指定 ip 的 spider 节点的本地路由表, 不传则比对全部 spider 节点
                    (需对每个节点各发一次 DRS 查询, 耗时随节点数线性增长)
        :return: 问题列表, 空列表表示各节点本地路由一致

        边界 / 异常:
            - 单节点查询失败 -> 记为一条问题并跳过, 不打断其余节点
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        issues: List[RoutingIssue] = []
        ctl_shard_map = self._parse_shard_map(self.fetch_ctl_routing())
        role_to_wrapper = {
            TenDBClusterSpiderRole.SPIDER_MASTER.value: "mysql",
            TenDBClusterSpiderRole.SPIDER_SLAVE.value: "mysql_slave",
        }
        for spider in self._online_spiders(list(role_to_wrapper.keys())):
            if ips and spider.machine.ip not in set(ips):
                continue

            node = self._endpoint(spider)
            wrapper = role_to_wrapper[spider.tendbclusterspiderext.spider_role]
            role = "master" if wrapper == "mysql" else "slave"

            # ctl primary 权威集按角色过滤
            expected_map = {key: value for key, value in ctl_shard_map.items() if key[1] == role}

            try:
                local_entries = [self._parse_entry(row) for row in self._query_servers(node)]
            except NormalSpiderFlowException as e:
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.LOCAL_ROUTING,
                        _("节点 {} 本地路由查询失败, 跳过该节点: {}".format(node, e.message)),
                    )
                )
                continue

            local_map = {key: value for key, value in self._parse_shard_map(local_entries).items() if key[1] == role}
            actual_label = _("节点 {} 本地路由(Wrapper={})".format(node, wrapper))
            issues.extend(
                self._diff_shard_map(
                    RoutingCheckType.LOCAL_ROUTING, str(actual_label), _("ctl primary 权威路由"), expected_map, local_map
                )
            )
        return issues

    # master 类节点(spider_master/mnt)只存储 master 路由(mysql)与中控相关路由,
    # spider slave 节点只存储 slave 路由(mysql_slave)与中控相关路由, 与角色不符的条目即非法路由
    _MASTER_LIKE_ROLES = [
        TenDBClusterSpiderRole.SPIDER_MASTER.value,
        TenDBClusterSpiderRole.SPIDER_MNT.value,
    ]

    def check_node_routing_for_target_instances(
        self, target_instances: List[str], node_roles: Optional[List[str]] = None
    ) -> List[RoutingIssue]:
        """提单校验场景: 目标实例在 spider 节点本地路由中的合法性排查(按角色架构两条规则判定)。

        功能说明 / 怎么做:
            - 先在 ctl primary 权威路由中定位每个目标实例: 应有且只有一条记录(缺失/重复直接报错,
              不再往下执行), 同时拿到该实例的 server_name / Wrapper 等路由信息
            - 遍历指定角色的 spider 节点, 每个节点只查询一次本地 mysql.servers 并缓存,
              多个目标实例共享查询结果(控制 DRS 请求数量)
            - 按 ip:port 精确过滤出指向目标实例的本地条目, 判定依据目标实例在 ctl primary 的权威登记类别
              (ctl_entry.wrapper, 不看本地条目的 Wrapper——本地登记值可能本身就错了):
              规则1: 目标实例权威登记为 mysql_slave -> master 类节点(SPIDER_MASTER/SPIDER_MNT)上
                     存在任何指向该实例的记录, 非法(slave 实例路由不应出现在 master 类节点)
              规则2: 目标实例权威登记为 mysql -> spider_slave 节点上存在任何指向该实例的记录,
                     非法(master 实例路由不应出现在 slave 节点)
              其余情况均视为正常

        :param target_instances: 目标实例列表(ip:port)
        :param node_roles: 参与排查的 spider 节点角色列表(TenDBClusterSpiderRole 值),
                           不传则 master/mnt/slave 全部节点参与
        :return: 问题列表, 空列表表示目标实例相关的节点本地路由均合法

        边界 / 异常:
            - target_instances 为空 -> 直接返回空列表
            - 目标实例在 ctl primary 中记录数 != 1 -> 报错并终止排查
            - 单节点查询失败 -> 记为一条问题并跳过, 不打断其余节点
        """
        if not target_instances:
            return []

        issues: List[RoutingIssue] = []
        # ctl primary 定位: 每个目标实例应有且只有一条路由记录
        target_set = set(target_instances)
        endpoint__entries: Dict[str, List[RoutingEntry]] = {}
        for entry in self.fetch_ctl_routing():
            if entry.endpoint in target_set:
                endpoint__entries.setdefault(entry.endpoint, []).append(entry)

        for target in target_instances:
            entries = endpoint__entries.get(target, [])
            if len(entries) != 1:
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.NODE_TARGET_ROUTING,
                        _("目标实例 {} 在 ctl primary 路由表中应有且只有一条记录, 实际 {} 条, " "请检查中控路由表".format(target, len(entries))),
                    )
                )
        # 目标实例在权威路由中缺失/重复, 立即返回, 不再往下执行
        if issues:
            return issues

        endpoint__ctl_entry = {endpoint: entries[0] for endpoint, entries in endpoint__entries.items()}

        # 遍历节点: 每个节点只查询一次本地路由并缓存, 多个目标实例共享查询结果
        check_roles = node_roles or (self._MASTER_LIKE_ROLES + [TenDBClusterSpiderRole.SPIDER_SLAVE.value])
        spiders = self._online_spiders(check_roles)
        node__local_entries: Dict[str, List[RoutingEntry]] = {}
        for spider in spiders:
            node = self._endpoint(spider)
            try:
                node__local_entries[node] = [self._parse_entry(row) for row in self._query_servers(node)]
            except NormalSpiderFlowException as e:
                issues.append(
                    RoutingIssue(
                        RoutingCheckType.NODE_TARGET_ROUTING,
                        _("节点 {} 本地路由查询失败, 跳过该节点: {}".format(node, e.message)),
                    )
                )

        # 判定: 按 ip:port 精确过滤指向目标实例的本地条目——
        # 目标实例的类别以 ctl primary 权威登记为准(ctl_entry.wrapper), 不看本地条目的 Wrapper
        # (本地登记值可能本身就错了); 权威登记为 mysql_slave 的实例, master 类节点上存在
        # 任何指向它的记录即非法; 权威登记为 mysql 的实例, spider_slave 节点上存在任何指向它的记录即非法
        for spider in spiders:
            spider_role = spider.tendbclusterspiderext.spider_role
            node = self._endpoint(spider)
            for entry in node__local_entries.get(node, []):
                if entry.endpoint not in target_set:
                    continue

                ctl_entry = endpoint__ctl_entry[entry.endpoint]
                if spider_role in self._MASTER_LIKE_ROLES and ctl_entry.wrapper == "mysql_slave":
                    issues.append(
                        RoutingIssue(
                            RoutingCheckType.NODE_TARGET_ROUTING,
                            _(
                                "spider 角色[{}] 实例[{}] 存在非法路由, 请检查: slave 实例路由条目 "
                                "{}({} {}) 不应出现在该节点上(中控登记为 {}({})), "
                                "紧急修复命令: {}".format(
                                    spider_role,
                                    node,
                                    entry.server_name,
                                    entry.wrapper,
                                    entry.endpoint,
                                    ctl_entry.server_name,
                                    ctl_entry.wrapper,
                                    _ILLEGAL_ROUTING_FIX_CMD,
                                )
                            ),
                        )
                    )
                elif spider_role == TenDBClusterSpiderRole.SPIDER_SLAVE.value and ctl_entry.wrapper == "mysql":
                    issues.append(
                        RoutingIssue(
                            RoutingCheckType.NODE_TARGET_ROUTING,
                            _(
                                "spider 角色[{}] 实例[{}] 存在非法路由, 请检查: master 实例路由条目 "
                                "{}({} {}) 不应出现在该节点上(中控登记为 {}({})), "
                                "紧急修复命令: {}".format(
                                    spider_role,
                                    node,
                                    entry.server_name,
                                    entry.wrapper,
                                    entry.endpoint,
                                    ctl_entry.server_name,
                                    ctl_entry.wrapper,
                                    _ILLEGAL_ROUTING_FIX_CMD,
                                )
                            ),
                        )
                    )
        return issues

    def check_routing_nodes_connectivity(
        self, wrappers: Optional[List[str]] = None, ips: Optional[List[str]] = None
    ) -> List[RoutingIssue]:
        """路由节点连通性探活: 通过 ctl primary 对路由表条目逐个执行转发命令。

        功能说明 / 怎么做:
            - 转发命令: TDBCTL CONNECT NODE '{server_name}' EXECUTE 'select 1';
            - 实测 DRS 多命令请求遇到错误命令会中止后续命令, 因此每个节点独立发一次 DRS 调用,
              并用线程池并发控制整体耗时(单节点一次调用约 0.3s)

        :param wrappers: 只探活指定 Wrapper 的条目(如 ["mysql", "mysql_slave"]), 默认不限
        :param ips: 只探活 Host 命中指定 ip 的条目, 默认不限; 两个参数都为空时默认探活全部条目
        :return: 异常节点问题列表, 空列表表示全部路由节点连通正常

        边界 / 异常:
            - 过滤后条目为空 -> 直接返回空列表
            - 单节点探活异常(含 DRS 调用异常) -> 记为一条问题, 不打断其余节点
            - ctl 路由查询失败 -> 抛 NormalSpiderFlowException(fetch_ctl_routing 语义)
        """
        entries = self.fetch_ctl_routing()
        if wrappers:
            wrapper_set = set(wrappers)
            entries = [entry for entry in entries if entry.wrapper in wrapper_set]
        if ips:
            ip_set = set(ips)
            entries = [entry for entry in entries if entry.host in ip_set]
        if not entries:
            return []

        issues: List[RoutingIssue] = []
        with ThreadPoolExecutor(max_workers=_CONNECTIVITY_PROBE_WORKERS) as pool:
            # 按 entries 顺序收集结果, 保证输出顺序稳定
            futures = [pool.submit(self._probe_node_connectivity, entry) for entry in entries]
            for future in futures:
                issue = future.result()
                if issue is not None:
                    issues.append(issue)
        return issues

    def _probe_node_connectivity(self, entry: RoutingEntry) -> Optional[RoutingIssue]:
        """对单个路由节点执行转发探活。

        功能说明 / 怎么做:
            - 基础设施连通性已由 fetch_ctl_routing 阶段验证, 此处单节点调用失败
              (含 DRS 调用异常)均按该节点连通性问题处理, 报错原文带 host#port 或 server_name 可人工定位

        :param entry: 待探活的路由条目
        :return: 节点连通性正常返回 None, 异常返回对应 RoutingIssue
        """
        try:
            res = DRSApi.v2_short_rpc(
                {
                    "addresses": [self._ctl_primary_address],
                    "cmds": [
                        "set tc_admin=1",
                        "TDBCTL CONNECT NODE '{}' EXECUTE 'select 1';".format(entry.server_name),
                    ],
                    "force": False,
                    "bk_cloud_id": self.cluster.bk_cloud_id,
                    "skip_set_names": True,
                }
            )
        except Exception as e:  # noqa
            return self._build_connectivity_issue(entry, str(e))

        error_msg = res[0].get("error_msg") or ""
        cmd_results = res[0].get("cmd_results") or []
        if not error_msg:
            # cmd_results 逐条判错(正常应含 tc_admin 与探活两条结果, 每条结果回显 cmd 原文)
            for cmd_result in cmd_results:
                if cmd_result.get("error_msg"):
                    error_msg = cmd_result["error_msg"]
                    break
        if not error_msg and len(cmd_results) < 2:
            # 返回结果条数与下发命令数不符(协议异常), 无法确认探活结果, 按节点异常处理
            error_msg = _("探活命令返回结果不完整, cmd_results 长度为 {}".format(len(cmd_results)))
        if not error_msg:
            return None
        return self._build_connectivity_issue(entry, error_msg)

    @staticmethod
    def _build_connectivity_issue(entry: RoutingEntry, error_msg: str) -> RoutingIssue:
        """构造节点连通性异常的 RoutingIssue。

        :param entry: 异常的路由条目
        :param error_msg: 错误原文(或 DRS 异常信息)
        :return: RoutingIssue, 检测项标签为 NODE_CONNECTIVITY
        """
        return RoutingIssue(
            RoutingCheckType.NODE_CONNECTIVITY,
            _("路由节点 {}({} {}) 通过中控转发访问异常: {}".format(entry.server_name, entry.wrapper, entry.endpoint, error_msg)),
        )

    # ==================== 组合入口 ====================

    def validate_all_routing(
        self,
        include_local_routing: bool = True,
        ips: Optional[List[str]] = None,
    ) -> List[RoutingIssue]:
        """执行全部路由一致性校验(组合入口)。

        功能说明 / 怎么做:
            - 依次执行 spider 节点 / 存储分片 / 中控 / 重复指向 / (可选)本地路由比对, 汇总问题列表

        :param include_local_routing: 是否包含节点本地路由比对(需对每个 spider 节点各发一次 DRS 查询,
                                      提单同步链路可按需关闭), 默认 True
        :param ips: 精准校验的 ip 列表, 透传给各校验方法; 不传则全量比对
        :return: 问题列表, 空列表表示全部通过

        边界 / 异常:
            - 基础设施类错误仍按各方法语义抛 NormalSpiderFlowException, 不在此吞掉
        """
        issues: List[RoutingIssue] = []
        issues.extend(self.check_spider_nodes_routing(ips=ips))
        issues.extend(self.check_storage_shard_routing(ips=ips))
        issues.extend(self.check_ctl_nodes_routing(ips=ips))
        issues.extend(self.check_duplicate_endpoint_routing(ips=ips))
        if include_local_routing:
            issues.extend(self.check_spider_local_routing(ips=ips))
        return issues
