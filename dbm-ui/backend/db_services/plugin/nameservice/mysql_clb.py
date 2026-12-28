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
from typing import Any, Dict, Optional

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from backend.components import NameServiceApi
from backend.configuration.models import DBAdministrator
from backend.db_meta import api
from backend.db_meta.enums import ClusterEntryType, TenDBClusterSpiderRole
from backend.db_meta.enums.cluster_entry_role import ClusterEntryRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import CLBEntryDetail, Cluster, ClusterEntry, ProxyInstance
from backend.db_services.plugin.nameservice.clb import get_dns_status_by_ip, response_fail, response_ok
from backend.env import CLB_DOMAIN
from backend.flow.utils import dns_manage


def get_slave_dns_entry(cluster_id: int) -> Optional[str]:
    """获取集群 slave DNS 入口域名，不存在时返回 None"""
    slave_dns_entry = ClusterEntry.objects.filter(
        cluster=cluster_id, cluster_entry_type=ClusterEntryType.DNS.value, role=ClusterEntryRole.SLAVE_ENTRY
    ).first()
    return slave_dns_entry.entry if slave_dns_entry else None


def create_lb_and_register_target(cluster_id: int, role: str) -> Dict[str, Any]:
    """创建clb并绑定后端主机"""

    # 获取信息
    cluster = Cluster.objects.get(id=cluster_id)
    immute_domain = cluster.immute_domain
    bk_biz_id = cluster.bk_biz_id
    region = cluster.region
    entry_role = ClusterEntryRole.MASTER_ENTRY
    # spider_slave 的从库域名不在 Cluster.immute_domain 中，需从 ClusterEntry(slave_entry) 获取作为 CLB 名称，避免与 spider_master 冲突
    if role == TenDBClusterSpiderRole.SPIDER_SLAVE:
        entry_role = ClusterEntryRole.SLAVE_ENTRY
        immute_domain = get_slave_dns_entry(cluster_id=cluster_id)
        if not immute_domain:
            message = _("集群[{}]不存在从库 DNS 入口，无法创建 spider_slave CLB").format(cluster.immute_domain)
            return response_fail(code=3, message=message)
    # 判断clb是否已经存在
    if ClusterEntry.objects.filter(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    ).exists():
        message = "clb of cluster:{} has existed".format(immute_domain)
        return response_fail(code=3, message=message)
    if cluster.cluster_type == ClusterType.TenDBHA:
        proixes = ProxyInstance.objects.filter(cluster=cluster).all()
        ips = [f"{proxy.machine.ip}:{proxy.port}" for proxy in proixes]
    elif cluster.cluster_type == ClusterType.TenDBCluster:
        proixes = cluster.proxyinstance_set.filter(tendbclusterspiderext__spider_role=role)
        ips = [f"{proxy.machine.ip}:{proxy.port}" for proxy in proixes]
    else:
        message = "not supported cluster type"
        return response_fail(code=4, message=message)
    if not ips or len(proixes) < 0:
        message = "no target to bind"
        return response_fail(code=5, message=message)
    db_type = ClusterType.cluster_type_to_db_type(cluster.cluster_type)
    # 通过bk_biz_id获取manager，backupmanager，去除admin
    users = DBAdministrator().get_biz_db_type_admins(bk_biz_id=bk_biz_id, db_type=db_type)
    users = [user for user in users if user != "admin"]
    manager = users[0]
    backupmanager = users[1] if len(users) > 1 else users[0]
    clb_port = proixes[0].port
    # 进行请求，得到返回结果
    output = NameServiceApi.clb_create_lb_and_register_target(
        {
            "region": region,
            "loadbalancername": immute_domain,
            "listenername": immute_domain,
            "manager": manager,
            "backupmanager": backupmanager,
            "protocol": "TCP",
            "ips": ips,
        },
        raw=True,
    )
    output["clb_port"] = clb_port
    return output


def operate_part_target(cluster_id: int, ips: list, bind: bool, role: str) -> dict:
    """绑定或解绑部分后端主机"""

    # 获取信息
    cluster = Cluster.objects.get(id=cluster_id)
    entry_role = get_cluster_entry_role(role)
    cluster_entry = ClusterEntry.objects.get(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    )
    clb_detail = CLBEntryDetail.objects.get(entry=cluster_entry)
    params = {
        "region": clb_detail.clb_region,
        "loadbalancerid": clb_detail.clb_id,
        "listenerid": clb_detail.listener_id,
        "ips": ips,
    }
    # 进行请求，得到返回结果
    if bind:
        output = NameServiceApi.clb_register_part_target(params, raw=True)
    else:
        output = NameServiceApi.clb_deregister_part_target(params, raw=True)
    return output


def deregister_target_and_delete_lb(cluster_id: int, role: str) -> Dict[str, Any]:
    """解绑后端主机并删除clb"""

    # 获取集群信息
    cluster = Cluster.objects.get(id=cluster_id)
    entry_role = get_cluster_entry_role(role)
    cluster_entry = ClusterEntry.objects.get(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    )
    clb_detail = CLBEntryDetail.objects.get(entry=cluster_entry)
    region = clb_detail.clb_region
    loadbalancerid = clb_detail.clb_id
    listenerid = clb_detail.listener_id

    # 进行请求，得到返回结果
    output = NameServiceApi.clb_deregister_target_and_del_lb(
        {
            "region": region,
            "loadbalancerid": loadbalancerid,
            "listenerid": listenerid,
        },
        raw=True,
    )
    return output


def add_clb_info_to_meta(output: Dict[str, Any], cluster_id: int, role: str, creator: str) -> Dict[str, Any]:
    """将创建 CLB 的返回结果写入元数据；上游返回非 0 时直接返回失败结果"""
    if output["code"] != 0:
        return response_fail(code=output["code"], message=output.get("message", "create clb failed"))
    clb_ip = output["data"]["loadbalancerip"]
    try:
        api.entry.clb.create_by_role(
            [
                {
                    "cluster_id": cluster_id,
                    "clb_ip": clb_ip,
                    "clb_id": output["data"]["loadbalancerid"],
                    "clb_listener_id": output["data"]["listenerid"],
                    "clb_port": output["clb_port"],
                }
            ],
            role,
            creator,
        )
    except Exception as e:
        message = "add clb info to meta fail, error:{}".format(str(e))
        return response_fail(code=3, message=message)
    return response_ok()


def delete_clb_info_from_meta(output: Dict[str, Any], cluster_id: int, role: str) -> Dict[str, Any]:
    """从元数据中删除 CLB 信息；上游返回非 0 时直接返回失败结果"""
    if output["code"] != 0:
        return response_fail(code=output["code"], message=output.get("message", "delete clb failed"))

    # 获取信息
    cluster = Cluster.objects.get(id=cluster_id)
    entry_role = get_cluster_entry_role(role)
    cluster_entry = ClusterEntry.objects.get(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    )
    clb_detail = CLBEntryDetail.objects.get(entry=cluster_entry)
    loadbalancerid = clb_detail.clb_id
    try:
        cluster.clusterentry_set.filter(cluster_entry_type=ClusterEntryType.CLB, role=entry_role).delete()
    except Exception as e:
        message = "delete clb:{} info in db fail, error:{}".format(loadbalancerid, str(e))
        return response_fail(code=1, message=message)
    return response_ok()


def add_clb_domain_to_dns(cluster_id: int, role: str, creator: str) -> Dict[str, Any]:
    """添加clb域名到dns"""

    # 获取信息

    cluster = Cluster.objects.get(id=cluster_id)
    immute_domain = cluster.immute_domain
    entry_role = get_cluster_entry_role(role=role)
    # spider_slave 的 CLB 域名需在从库 DNS 域名上拼接 clb. 前缀（clb.<slave_domain>），避免与 spider_master 撞名
    if role == TenDBClusterSpiderRole.SPIDER_SLAVE:
        immute_domain = get_slave_dns_entry(cluster_id=cluster_id)
        if not immute_domain:
            message = _("集群[{}]不存在从库 DNS 入口，无法生成 spider_slave CLB 域名").format(cluster.immute_domain)
            return response_fail(code=3, message=message)
    cluster_entry = ClusterEntry.objects.get(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    )
    clb_detail = CLBEntryDetail.objects.get(entry=cluster_entry)
    bk_cloud_id = cluster.bk_cloud_id
    bk_biz_id = cluster.bk_biz_id
    clb_ip = clb_detail.clb_ip
    # 添加clb域名以及dns
    if CLB_DOMAIN:
        # 添加clb域名dns
        clb_domain = "{}.{}".format("clb", immute_domain)
        result = dns_manage.DnsManage(bk_biz_id=bk_biz_id, bk_cloud_id=bk_cloud_id).get_domain(domain_name=clb_domain)
        if len(result) < 1:
            result = dns_manage.DnsManage(bk_biz_id=bk_biz_id, bk_cloud_id=bk_cloud_id).create_domain(
                instance_list=["{}#{}".format(clb_ip, str(clb_detail.clb_port))], add_domain_name=clb_domain
            )
        if not result:
            return {"code": 3, "message": "add clb domain to dns fail"}
        try:
            if not ClusterEntry.objects.filter(
                cluster=cluster, cluster_entry_type=ClusterEntryType.CLBDNS.value, role=entry_role
            ).exists():
                ClusterEntry.objects.create(
                    cluster=cluster,
                    cluster_entry_type=ClusterEntryType.CLBDNS,
                    entry=clb_domain,
                    creator=creator,
                    forward_to_id=cluster_entry.id,
                    role=entry_role,
                )
        except Exception as e:
            message = "cluster:{} add clb domain fail, error:{}".format(immute_domain, str(e))
            return response_fail(code=3, message=message)
    return response_ok()


def delete_clb_domain_from_dns(cluster_id: int, role: str) -> Dict[str, Any]:
    """从 DNS 与元数据中删除对应角色（master/slave）的 CLB 域名"""

    cluster = Cluster.objects.get(id=cluster_id)
    entry_role = get_cluster_entry_role(role=role)
    dnsclb_entry = ClusterEntry.objects.filter(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLBDNS.value, role=entry_role
    ).first()
    # 如果存在clb域名指向clb ip，则删除
    if dnsclb_entry:
        clb_detail = CLBEntryDetail.objects.get(entry=dnsclb_entry.forward_to)
        bk_cloud_id = cluster.bk_cloud_id
        bk_biz_id = cluster.bk_biz_id
        clb_ip = clb_detail.clb_ip
        port = clb_detail.clb_port
        clb_domain = dnsclb_entry.entry
        # 删除dns：clb域名绑定clb ip
        dns_list = dns_manage.DnsManage(bk_biz_id=bk_biz_id, bk_cloud_id=bk_cloud_id).get_domain(
            domain_name=clb_domain
        )
        if len(dns_list) >= 1:
            result = dns_manage.DnsManage(bk_biz_id=bk_biz_id, bk_cloud_id=bk_cloud_id).remove_domain_ip(
                domain=clb_domain, del_instance_list=["{}#{}".format(clb_ip, str(port))]
            )
            if not result:
                message = "delete {} dns info fail".format(clb_domain)
                return response_fail(code=1, message=message)
        # 删除元数据clbDns信息
        try:
            cluster.clusterentry_set.filter(cluster_entry_type=ClusterEntryType.CLBDNS, role=entry_role).delete()
        except Exception as e:
            message = "delete clb domain {} fail, error:{}".format(clb_domain, str(e))
            return response_fail(code=1, message=message)
    return response_ok()


def immute_domain_clb_ip(cluster_id: int, creator: str, bind: bool, role: str) -> Dict[str, Any]:
    """将集群对应角色的入口域名（主域名或 spider_slave 从域名）绑定或解绑 CLB IP

    Args:
        cluster_id: 集群 ID
        creator: 操作人
        bind: True 表示绑定，False 表示解绑
        role: 接入层角色（TenDBCluster 可传入 spider_master/spider_slave，TenDBHA 为 None）

    Returns:
        操作结果字典
    """
    try:
        # 获取集群及目标角色对应的入口域名
        entry_role = get_cluster_entry_role(role=role)
        cluster = Cluster.objects.get(id=cluster_id)
        target_domain = cluster.immute_domain
        if role == TenDBClusterSpiderRole.SPIDER_SLAVE:
            target_domain = get_slave_dns_entry(cluster_id=cluster_id)
            if not target_domain:
                return response_fail(
                    code=3,
                    message=_("集群[{}]不存在从库 DNS 入口，无法绑定或解绑 spider_slave CLB IP").format(cluster.immute_domain),
                )

        # 检查对应角色的 CLB 是否存在
        if not ClusterEntry.objects.filter(
            cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
        ).exists():
            return response_fail(code=3, message=_("集群:{}的CLB不存在,无法绑定或解绑CLB IP").format(target_domain))

        clb_detail = get_clb_detail_by_cluster(cluster=cluster, entry_role=entry_role)
        # 提取公共参数
        bk_cloud_id = cluster.bk_cloud_id
        bk_biz_id = cluster.bk_biz_id
        clb_ip = clb_detail.clb_ip
        port = clb_detail.clb_port
        clb_ip_port = f"{clb_ip}#{port}"

        # 检查集群类型并获取对应角色的代理 IP 列表
        if cluster.cluster_type == ClusterType.TenDBHA:
            proxies = ProxyInstance.objects.filter(cluster=cluster).all()
            proxy_ips = [proxy.machine.ip for proxy in proxies]
        elif cluster.cluster_type == ClusterType.TenDBCluster:
            spider_role = role or TenDBClusterSpiderRole.SPIDER_MASTER.value
            proxies = cluster.proxyinstance_set.filter(tendbclusterspiderext__spider_role=spider_role)
            proxy_ips = [proxy.machine.ip for proxy in proxies]
        else:
            return response_fail(code=4, message=_("不支持的集群类型"))

        if bind:
            return _bind_clb_ip(
                cluster, target_domain, entry_role, bk_cloud_id, bk_biz_id, clb_ip_port, proxy_ips, port, creator
            )
        else:
            return _unbind_clb_ip(
                cluster, target_domain, entry_role, bk_cloud_id, bk_biz_id, clb_ip_port, proxy_ips, port, creator
            )

    except Exception as e:
        return response_fail(code=1, message=_("操作异常: {}").format(str(e)))


def _bind_clb_ip(cluster, target_domain, entry_role, bk_cloud_id, bk_biz_id, clb_ip_port, proxy_ips, port, creator):
    """将目标域名 DNS 与元数据绑定到对应角色的 CLB IP"""
    if domain_bind_clb_status(cluster=cluster, domain=target_domain, entry_role=entry_role):
        return response_fail(code=3, message=_("域名[{}]已绑定CLB IP").format(target_domain))

    # 添加 DNS：目标域名指向 CLB IP
    if not get_dns_status_by_ip(
        bk_biz_id=bk_biz_id, bk_cloud_id=bk_cloud_id, domain=target_domain, ip=clb_ip_port.split("#")[0]
    ):
        if not dns_manage.DnsManage(bk_biz_id, bk_cloud_id).create_domain(
            instance_list=[clb_ip_port], add_domain_name=target_domain
        ):
            return response_fail(code=3, message=_("添加域名[{}]CLB IP到DNS失败").format(target_domain))

    # 删除老的 DNS：目标域名指向 proxy
    delete_dns_list = [
        f"{ip}#{port}" for ip in proxy_ips if get_dns_status_by_ip(bk_biz_id, bk_cloud_id, target_domain, ip)
    ]

    if delete_dns_list and not dns_manage.DnsManage(bk_biz_id, bk_cloud_id).remove_domain_ip(
        domain=target_domain, del_instance_list=delete_dns_list
    ):
        return response_fail(code=3, message=_("从DNS删除域名[{}]代理IP失败").format(target_domain))

    # 修改元数据
    try:
        bind_clb_domain(cluster=cluster, domain=target_domain, entry_role=entry_role, created_by=creator)
    except Exception as e:
        return response_fail(code=3, message=_("修改域名[{}]绑定CLB IP元数据失败: {}").format(target_domain, str(e)))

    return response_ok()


def _unbind_clb_ip(cluster, target_domain, entry_role, bk_cloud_id, bk_biz_id, clb_ip_port, proxy_ips, port, creator):
    """将目标域名 DNS 与元数据从对应角色的 CLB IP 解绑并恢复指向代理节点"""
    if not domain_bind_clb_status(cluster=cluster, domain=target_domain, entry_role=entry_role):
        return response_ok()

    # 添加 DNS：目标域名指向 proxy
    add_dns_list = [
        f"{ip}#{port}" for ip in proxy_ips if not get_dns_status_by_ip(bk_biz_id, bk_cloud_id, target_domain, ip)
    ]

    if add_dns_list and not dns_manage.DnsManage(bk_biz_id, bk_cloud_id).create_domain(
        instance_list=add_dns_list, add_domain_name=target_domain
    ):
        return response_fail(code=3, message=_("添加域名[{}]代理IP到DNS失败").format(target_domain))

    # 删除老的 DNS：目标域名指向 CLB IP
    if get_dns_status_by_ip(bk_biz_id, bk_cloud_id, target_domain, clb_ip_port.split("#")[0]):
        if not dns_manage.DnsManage(bk_biz_id, bk_cloud_id).remove_domain_ip(target_domain, [clb_ip_port]):
            return response_fail(code=3, message=_("从DNS删除域名[{}]CLB IP失败").format(target_domain))

    # 修改元数据
    try:
        unbind_clb_domain(cluster=cluster, domain=target_domain, entry_role=entry_role, created_by=creator)
    except Exception as e:
        return response_fail(code=3, message=_("修改域名[{}]解绑CLB IP元数据失败: {}").format(target_domain, str(e)))

    return response_ok()


@transaction.atomic
def bind_clb_domain(cluster: Cluster, domain: str, entry_role: ClusterEntryRole, created_by: str):
    """将指定角色的 DNS 入口（主域名或从域名）直接指向对应角色的 CLB"""
    dns_entry = cluster.clusterentry_set.get(
        cluster_entry_type=ClusterEntryType.DNS.value, entry=domain, role=entry_role
    )
    clb_entry = cluster.clusterentry_set.get(cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role)
    dns_entry.forward_to_id = clb_entry.id
    dns_entry.creator = created_by
    dns_entry.save(update_fields=["forward_to_id", "creator"])


@transaction.atomic
def unbind_clb_domain(cluster: Cluster, domain: str, entry_role: ClusterEntryRole, created_by: str):
    """将指定角色的 DNS 入口（主域名或从域名）解绑 CLB"""
    dns_entry = cluster.clusterentry_set.get(
        cluster_entry_type=ClusterEntryType.DNS.value, entry=domain, role=entry_role
    )
    dns_entry.forward_to_id = None
    dns_entry.creator = created_by
    dns_entry.save(update_fields=["forward_to_id", "creator"])


def get_cluster_entry_role(role: str) -> ClusterEntryRole:
    """根据角色获取集群入口角色
    Args:
        role: 集群角色
    Returns:
        ClusterEntryRole: 返回MASTER_ENTRY或SLAVE_ENTRY
    """
    if role in [TenDBClusterSpiderRole.SPIDER_SLAVE]:
        return ClusterEntryRole.SLAVE_ENTRY
    return ClusterEntryRole.MASTER_ENTRY


def get_clb_detail_by_cluster(cluster: Cluster, entry_role: ClusterEntryRole) -> CLBEntryDetail:
    """根据集群与入口角色获取 CLB 详情

    Args:
        cluster: 集群对象
        entry_role: 集群入口角色（MASTER_ENTRY 或 SLAVE_ENTRY）

    Returns:
        CLB 详情对象

    Raises:
        DoesNotExist: 当对应角色的 CLB 不存在时抛出
    """
    clb_entry = ClusterEntry.objects.get(
        cluster=cluster, cluster_entry_type=ClusterEntryType.CLB.value, role=entry_role
    )
    return CLBEntryDetail.objects.get(entry=clb_entry)


def domain_bind_clb_status(cluster: Cluster, domain: str, entry_role: ClusterEntryRole) -> bool:
    """判断指定角色的入口域名是否已绑定 CLB IP"""
    dns_entry = cluster.clusterentry_set.filter(
        cluster_entry_type=ClusterEntryType.DNS.value, entry=domain, role=entry_role
    ).first()
    return dns_entry is not None and dns_entry.forward_to_id is not None
