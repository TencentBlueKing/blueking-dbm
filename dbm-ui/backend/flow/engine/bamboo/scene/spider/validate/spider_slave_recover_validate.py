# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBCluster slave 重建相关的 flow validator(集群级路由探活 + 针对重建 slave 实例的路由合理性排查)
- TendbClusterSlaveRecoverFlowValidator:       slave 新机重建(TENDBCLUSTER_RESTORE_SLAVE)
- TendbClusterSlaveLocalRecoverFlowValidator:  slave 原地重建(TENDBCLUSTER_RESTORE_LOCAL_SLAVE), 校验逻辑一致, 仅目标实例提取不同
"""
import logging
from collections import defaultdict
from typing import List

from django.utils.translation import gettext as _

from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import InstanceInnerRole, TenDBClusterSpiderRole
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.spider.common.exceptions import NormalSpiderFlowException
from backend.flow.engine.validate.exceptions import TicketDataException
from backend.flow.engine.validate.mysql_base_validate import MysqlBaseValidator
from backend.flow.engine.validate.tendbcluster_routing_validate import RoutingIssue, TenDBClusterRoutingValidator

logger = logging.getLogger("flow")


class TendbClusterSlaveRecoverFlowValidator(MysqlBaseValidator):
    """
    TenDBRemoteSlaveRecoverFlow类对应的validate类(slave 新机重建)
    判断传入flow的data参数合法性
    校验内容：
    每行入参校验：
        检验1：传入集群合法性
        检验2：重建 slave 实例信息必填且可提取(缺失/为空即单据形态异常, 拦截提单)
    集合校验(按集群去重)：
        检验1：集群ctl primary路由表访问与中控/spider节点连通性探活, 异常则拦截提单;
              只探活 TDBCTL/SPIDER/SPIDER_SLAVE 条目, 不探活 SPT/SPT_SLAVE 存储层条目——
              slave 重建的典型场景就是待重建 slave 故障不可达, 且重建流程的路由操作
              (ALTER NODE + FLUSH ROUTING)只依赖 ctl primary 与 spider 节点, 不访问待重建 slave
        检验2：spider master/mnt 节点的本地路由不应存在指向重建slave实例的条目(存在即非法)——
              remote slave 实例的路由只能存在于 spider slave 节点, 出现在 master 类节点会让核心访问
              走到待重建的 slave, 重建单据执行会受影响
    不校验(不影响单据执行): ctl primary路由表与元数据是否一致、
        重建slave实例在ctl primary路由表中是否存在/如何登记
    """

    def run_check_for_info(self, info: dict, index: int) -> list:
        """
        @param info 单据每行传入的参数
        @param index 单据每行的编号
        """
        row_key = info.get("row_key", "")
        error_msg_list = []

        # 检查集群是否存在
        log_format_tag = self.create_log_tag(field="cluster_id", index=index, row_key=row_key)
        error_msg = self.pre_check_cluster_exist([info["cluster_id"]], **log_format_tag)
        if error_msg:
            error_msg_list.append(error_msg)

        # 检查必填的重建 slave 实例信息能否提取出目标实例(缺失/为空即单据形态异常, 拦截提单)
        try:
            self.extract_target_instances(info)
        except TicketDataException as e:
            error_msg_list.append(str(e))

        return error_msg_list

    def extract_target_instances(self, info: dict) -> List[str]:
        """
        提取该行单据重建涉及的目标实例列表 ip:port(路由排查的比对对象)
        新机重建(整机替换可退化为实例级): old_slave 宿主信息带端口则精确到该实例;
        不带端口(整机替换)则按元数据展开为该机器在该集群上的全部 slave 实例
        (手动录入分支疑似 builder 残留代码, 不予支持; 资源池模式新 ip 提单时尚未分配, 无需排查)
        @param info 单据每行传入的参数(validator 在 serializer 校验期执行, 收到的是
        format_ticket_data 之前的单据原始形态: {cluster_id, old_nodes: {old_slave: [宿主信息]}})
        @raise TicketDataException 必填的旧 slave 宿主信息缺失/为空、集群不存在、
        或元数据上找不到对应 slave 实例时抛出(必填信息不做静默兜底)
        """
        try:
            old_slaves = info["old_nodes"]["old_slave"]
            hosts = [(host["ip"], host.get("port")) for host in old_slaves]
        except (KeyError, TypeError) as e:
            raise TicketDataException(
                _("集群[{}] 缺少必填的重建 slave 信息 old_nodes.old_slave, 请检查单据参数({})").format(info.get("cluster_id"), e)
            )
        if not hosts:
            raise TicketDataException(
                _("集群[{}] 的 old_nodes.old_slave 为空, 无法提取重建 slave 的目标实例, 请检查单据参数").format(info.get("cluster_id"))
            )

        try:
            cluster = Cluster.objects.get(id=int(info["cluster_id"]))
        except Cluster.DoesNotExist:
            # 行级存在性校验已报错, 此处同样收敛为校验错误, 避免异常逃逸
            raise TicketDataException(_("集群[{}] 不存在, 无法提取重建 slave 的目标实例").format(info.get("cluster_id")))

        instances = []
        for ip, port in hosts:
            if port:
                # 宿主信息带端口: 精确到实例级(整机替换退化为实例级的场景)
                instances.append("{}{}{}".format(ip, IP_PORT_DIVIDER, port))
                continue

            # 宿主级(整机替换): 按元数据展开为该机器上该集群的全部 slave 实例
            slave_endpoints = [
                "{}{}{}".format(instance.machine.ip, IP_PORT_DIVIDER, instance.port)
                for instance in cluster.storageinstance_set.filter(
                    machine__ip=ip, instance_inner_role=InstanceInnerRole.SLAVE.value
                )
            ]
            if not slave_endpoints:
                raise TicketDataException(
                    _("集群[{}] 的 slave 机器 {} 在元数据上没有 slave 实例, 请检查单据参数").format(cluster.immute_domain, ip)
                )
            instances.extend(slave_endpoints)

        return list(dict.fromkeys(instances))

    # 存活探活的路由条目 Wrapper 白名单: 只探活中控(TDBCTL)与 spider 节点(SPIDER/SPIDER_SLAVE),
    # 与 mysql.servers 中 Wrapper 取值一致(见 add_spider_routing);
    # 不含存储层 mysql/mysql_slave(SPT/SPT_SLAVE): 待重建 slave 可能已故障, 且重建流程不依赖它
    PROBE_WRAPPERS: List[str] = ["TDBCTL", "SPIDER", "SPIDER_SLAVE"]

    # 需要排查本地路由的 spider 节点角色: master 类节点(spider master/mnt)承载核心访问,
    # remote slave 实例的路由不应出现在这些节点上
    MASTER_LIKE_ROLES: List[str] = [
        TenDBClusterSpiderRole.SPIDER_MASTER.value,
        TenDBClusterSpiderRole.SPIDER_MNT.value,
    ]

    def check_ctl_primary_routing_for_clusters(self) -> list:
        """
        集群级别的路由排查: 遍历单据 infos 按 cluster_id 去重聚合目标实例(ip:port), 逐集群执行
        检验1(探活: 仅中控与 spider 节点) -> 检验2(spider master/mnt 节点本地路由不应指向重建 slave 实例)
        (slave 重建单据同一集群可能多行——多个 slave 各一行, 去重避免对同一集群重复发起 DRS 探活;
        探活方法对不存在的集群静默返回空串, 已由行级存在性检查兜底报错)
        @return: 错误信息列表, 空列表表示全部通过
        """
        error_msgs = []
        # 按集群聚合目标实例(同一集群多行时取并集)
        cluster__target_instances = defaultdict(list)
        for info in self.data["infos"]:
            cluster__target_instances[int(info["cluster_id"])].extend(self.extract_target_instances(info))

        for cluster_id, target_instances in cluster__target_instances.items():
            # 检验1: ctl primary 路由表访问与中控/spider 节点连通性探活(不探活存储层条目)
            err = self.pre_check_ctl_primary_routing_accessible(cluster_id, wrappers=self.PROBE_WRAPPERS)
            if err:
                error_msgs.append(err)
                # ctl primary 不可访问时, 后续路由比对无法执行, 直接跳过该集群
                continue

            try:
                cluster = Cluster.objects.get(id=cluster_id)
            except Cluster.DoesNotExist:
                # 行级存在性校验已报错, 此处跳过路由排查
                continue

            # 目标实例已由行级校验保证可提取(每行至少一个), 聚合后必非空, 不再做空值兜底
            target_instances = list(dict.fromkeys(target_instances))

            try:
                issues = self.check_cluster_routing(cluster, target_instances)
            except (DBMetaException, NormalSpiderFlowException, TicketDataException) as e:
                # TicketDataException: 集群类型非 TenDBCluster 等, 同样收敛为校验错误, 避免异常逃逸
                message = _("集群【{}】slave重建有可能失败\n 因为路由表访问异常: {}, \n请先处理路由表异常后再提交单据\n").format(
                    cluster.immute_domain, str(e)
                )
                logger.error(message)
                error_msgs.append(message)
                continue

            if issues:
                message = _("集群【{}】slave重建有可能失败\n 因为路由表存在异常:\n {}, \n请先处理路由表异常后再提交单据\n").format(
                    cluster.immute_domain, ";\n ".join(str(issue) for issue in issues)
                )
                logger.error(message)
                error_msgs.append(message)

        return error_msgs

    def check_cluster_routing(self, cluster: Cluster, target_instances: List[str]) -> List[RoutingIssue]:
        """
        单集群的路由排查(探活通过后执行): 只检查 spider master/mnt 节点的本地路由是否指向重建 slave 实例
        remote slave 实例的路由只能存在于 spider slave 节点, 出现在 master 类节点会让核心访问
        走到待重建的 slave, 重建单据执行会受影响, 存在即非法
        不校验(不影响单据执行): ctl primary 路由表与元数据是否一致、
        重建 slave 实例在 ctl primary 路由表中是否存在/如何登记
        @param cluster: 集群元数据对象(TenDBCluster)
        @param target_instances: 该集群下所有行聚合去重后的目标实例列表(ip:port), 非空
        @return: 路由问题列表(RoutingIssue), 空列表表示通过
        @raise DBMetaException / NormalSpiderFlowException / TicketDataException 路由表访问等基础异常, 由调用方收敛
        """
        routing_validator = TenDBClusterRoutingValidator(cluster)
        return routing_validator.check_target_instances_absent_on_nodes(
            target_instances=target_instances,
            node_roles=self.MASTER_LIKE_ROLES,
        )

    def __call__(self):
        """
        发起校验, 实例函数化
        """

        # 阶段1 检测每个行的数据合法性
        error_msgs = []
        for index, info in enumerate(self.data["infos"]):
            error_msgs += self.run_check_for_info(info, index)
        if error_msgs:
            return error_msgs

        # 阶段2 集群级别的路由排查(探活 + 重建 slave 实例的路由合理性, 按集群去重)
        error_msgs = self.check_ctl_primary_routing_for_clusters()
        if error_msgs:
            return error_msgs

        return None


class TendbClusterSlaveLocalRecoverFlowValidator(TendbClusterSlaveRecoverFlowValidator):
    """
    TenDBRemoteSlaveLocalRecoverFlow类对应的validate类(slave 原地重建)
    校验逻辑与新机重建一致(探活 + spider master/mnt 节点本地路由排查), 仅目标实例提取不同:
    原地重建的 infos 行为单据原始形态 {cluster_id, slave: 宿主信息(含 ip/port)},
    重建涉及的目标实例即该行重建 slave 实例的 ip:port(原地重建天然是实例级重建)
    """

    def extract_target_instances(self, info: dict) -> List[str]:
        """
        原地重建: 目标实例即该行重建的 slave 实例 ip:port(单据原始形态 infos[].slave)
        @raise TicketDataException 必填的重建 slave 实例信息缺失/为空时抛出(必填字段不做静默兜底)
        """
        try:
            ip, port = info["slave"]["ip"], info["slave"]["port"]
        except (KeyError, TypeError) as e:
            raise TicketDataException(
                _("集群[{}] 缺少必填的重建 slave 实例信息 slave(ip/port), 请检查单据参数({})").format(info.get("cluster_id"), e)
            )
        if not ip or not port:
            raise TicketDataException(
                _("集群[{}] 的 slave ip/port 为空, 无法提取重建 slave 的目标实例, 请检查单据参数").format(info.get("cluster_id"))
            )
        return ["{}{}{}".format(ip, IP_PORT_DIVIDER, port)]
