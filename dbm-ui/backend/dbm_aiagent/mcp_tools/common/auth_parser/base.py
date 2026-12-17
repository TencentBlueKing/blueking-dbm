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

from collections import defaultdict

from django.http import HttpRequest

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.dbm_aiagent.mcp_tools.common.impl.biz_helpers import get_biz_by_abbr, get_managed_biz
from backend.dbm_aiagent.mcp_tools.typing import BizIdList, ClusterIdList


class FakeRequest:
    """构造给公共 auth parser 复用的最小 request 外壳。"""

    def __init__(self, method: str, data: dict):
        self.method = method
        self.data = data
        self.query_params = data


def auth_default(request: HttpRequest, *args, **kwargs) -> list:
    """默认鉴权"""
    return []


def auth_parse_bizs(request: HttpRequest, *args, **kwargs) -> BizIdList:
    """
    解析业务列表 - 获取业务列表鉴权
    request 接收params:
    - bk_biz_id: 业务ID 或 业务ID列表 (optional)
    - app_abbr: 业务英文名(db_app_abbr)，通过 AppCache 模糊匹配 (optional)
    需要至少提供 bk_biz_id 或 app_abbr 其中一个
    """
    data = request.query_params if request.method == "GET" else request.data
    if "bk_biz_id" in data:
        val = data["bk_biz_id"]
        ids = [val] if isinstance(val, (int, str)) else list(val)
        return [int(x) for x in ids]
    if "app_abbr" in data and data["app_abbr"]:
        apps = get_biz_by_abbr(data["app_abbr"])
        if not apps:
            raise ValueError("parse error, no biz found for the given app_abbr")
        return apps
    raise ValueError("bk_biz_id or app_abbr is required")


def auth_parse_taskflow(request: HttpRequest, *args, **kwargs) -> list:
    """
    解析任务流 root_id - 任务流查看鉴权
    request 接收params:
    - root_id: 任务流 root_id (required)
    """
    data = request.query_params if request.method == "GET" else request.data
    root_id = data.get("root_id")
    if not root_id or not isinstance(root_id, str):
        raise ValueError("root_id is required")
    return [root_id]


def auth_parse_my_bizs(request: HttpRequest, *args, db_type: DBType, **kwargs) -> BizIdList:
    """
    Auth adapter – resolves managed biz IDs for the permission layer.
    注意需要指定db_type
    无需 request params；使用username获取管理业务列表
    """
    username = getattr(request.user, "username", None)
    if not username:
        raise ValueError("user must be authenticated")
    return get_managed_biz(username, db_type)


def auth_parse_clusters(request: HttpRequest, *args, **kwargs) -> ClusterIdList:
    """
    解析集群列表 - 获取集群列表鉴权
    request 接收params:
    - cluster_id: 集群 ID（与 cluster_domain/cluster_domains 二选一）
    - cluster_domain: 集群域名
    - cluster_domains: 集群域名列表
    """
    from backend.db_meta.models import Cluster

    data = request.query_params if request.method == "GET" else request.data
    cluster_id = data.get("cluster_id")
    cluster_domain = data.get("cluster_domain")
    cluster_domains = data.get("cluster_domains")

    has_id = cluster_id is not None
    has_domain = cluster_domain is not None or cluster_domains is not None
    if not has_id and not has_domain:
        raise ValueError("cluster_id or cluster_domain is required")
    if has_id and has_domain:
        raise ValueError("cluster_id and cluster_domain cannot be provided at the same time")

    if has_id:
        cluster_ids = [int(cluster_id)] if not isinstance(cluster_id, list) else [int(x) for x in cluster_id]
        exists_ids = set(Cluster.objects.filter(id__in=cluster_ids).values_list("id", flat=True))
        if not exists_ids or len(exists_ids) != len(set(cluster_ids)):
            raise ValueError("parse error, no clusters found for the given cluster_id")
        return cluster_ids

    domains = []
    if cluster_domain is not None:
        domains.extend(cluster_domain if isinstance(cluster_domain, list) else [cluster_domain])
    if cluster_domains is not None:
        domains.extend(cluster_domains if isinstance(cluster_domains, list) else [cluster_domains])
    cluster_ids = list(Cluster.objects.filter(immute_domain__in=domains).values_list("id", flat=True))

    if not cluster_ids:
        raise ValueError("parse error, no clusters found for the given params")

    return cluster_ids


def _cluster_ids_by_machine_ids(machine_ids) -> list:
    """按机器主键分别查 storage / proxy 所属集群，避免从 Cluster 同时 LEFT JOIN 两侧再 OR。"""
    from backend.db_meta.models import ProxyInstance, StorageInstance

    machine_ids = list(machine_ids)
    if not machine_ids:
        return []

    storage_ids = StorageInstance.objects.filter(machine_id__in=machine_ids).values_list("cluster__id", flat=True)
    proxy_ids = ProxyInstance.objects.filter(machine_id__in=machine_ids).values_list("cluster__id", flat=True)
    cluster_ids = set(storage_ids)
    cluster_ids.update(proxy_ids)
    cluster_ids.discard(None)
    return list(cluster_ids)


def _cluster_ids_by_machine_port_pairs(pairs: set) -> list:
    """按 (machine_id, port) 精确命中 storage / proxy，再取集群 ID。空 pairs 不查库。"""
    from backend.db_meta.models import ProxyInstance, StorageInstance

    if not pairs:
        return []

    machine_ids = {machine_id for machine_id, _port in pairs}
    ports = {port for _machine_id, port in pairs}
    cluster_ids = set()
    for model in (StorageInstance, ProxyInstance):
        rows = model.objects.filter(machine_id__in=machine_ids, port__in=ports).values_list(
            "machine_id", "port", "cluster__id"
        )
        for machine_id, port, cluster_id in rows:
            if cluster_id is not None and (machine_id, port) in pairs:
                cluster_ids.add(cluster_id)
    return list(cluster_ids)


def auth_parse_hosts(request: HttpRequest, *args, **kwargs) -> ClusterIdList:
    """
    解析主机列表 - 获取集群列表鉴权
    request 接收params:
    - ip: 主机IP
    - ips: 主机IP列表
    - bk_host_id: 主机ID
    - bk_host_ids: 主机ID列表
    """
    from backend.db_meta.models import Machine

    data = request.query_params if request.method == "GET" else request.data
    if "ip" in data:
        machine_ids = Machine.objects.filter(ip=data["ip"]).values_list("bk_host_id", flat=True)
    elif "ips" in data:
        machine_ids = Machine.objects.filter(ip__in=data["ips"]).values_list("bk_host_id", flat=True)
    elif "bk_host_id" in data:
        machine_ids = [data["bk_host_id"]]
    elif "bk_host_ids" in data:
        machine_ids = data["bk_host_ids"]
    else:
        raise ValueError("ip or bk_host_id is required")

    cluster_ids = _cluster_ids_by_machine_ids(machine_ids)
    if not cluster_ids:
        raise ValueError("parse error, no clusters found for the given params")

    return cluster_ids


def auth_parse_ticket_biz(request: HttpRequest, *args, **kwargs) -> BizIdList:
    """
    解析单据 - 获取单据所属业务鉴权
    request 接收params:
    - bill_id: 单据ID
    - ticket_id: 单据ID
    - bill_ids: 单据ID列表
    - ticket_ids: 单据ID列表
    """
    from backend.ticket.models import Ticket

    data = request.query_params if request.method == "GET" else request.data
    ticket_ids = data.get("bill_id") or data.get("ticket_id") or data.get("bill_ids") or data.get("ticket_ids")
    if not ticket_ids:
        raise ValueError("bill_id or ticket_id is required")

    ticket_ids = ticket_ids if isinstance(ticket_ids, list) else [ticket_ids]
    biz_ids = list(Ticket.objects.filter(id__in=ticket_ids).values_list("bk_biz_id", flat=True).distinct())

    if not biz_ids:
        raise ValueError("parse error, no tickets found for the given params")

    return biz_ids


def auth_parse_cluster_biz(request: HttpRequest, *args, **kwargs) -> BizIdList:
    """
    解析集群所属业务鉴权
    request 接收params:
    - cluster_domain: 集群域名
    - cluster_domains: 集群域名列表
    """
    from backend.db_meta.models import Cluster

    data = request.query_params if request.method == "GET" else request.data

    if "cluster_domain" not in data and "cluster_domains" not in data:
        raise ValueError("cluster_domain is required")
    data = data.get("cluster_domain") or data.get("cluster_domains")
    data = data if isinstance(data, list) else [data]
    biz_ids = list(Cluster.objects.filter(immute_domain__in=data).values_list("bk_biz_id", flat=True).distinct())
    if not biz_ids:
        raise ValueError("parse error, no clusters found for the given params")
    return biz_ids


def auth_parse_instances(request: HttpRequest, *args, **kwargs) -> ClusterIdList:
    """
    解析实例地址 - 获取实例所属集群鉴权
    request 接收params:
    - instances/address: ["ip:port", ...] 或 [{"ip": xx, "port": xxxx}]
    - instance/ip_port: "ip:port" 或 {"ip": xx, "port": xxxx}
    - ip: 主机IP
    - port: 端口
    """
    data = request.query_params if request.method == "GET" else request.data
    addresses = data.get("instances") or data.get("address") or data.get("instance") or data.get("ip_port")
    ip, port = data.get("ip"), data.get("port")

    ip_ports = []
    if addresses:
        addresses = addresses if isinstance(addresses, list) else [addresses]
        for address in addresses:
            if isinstance(address, dict):
                addr_ip = address.get("ip")
                addr_port = address.get("port")
                if not addr_ip or addr_port is None:
                    raise ValueError("address must contain ip and port")
            else:
                if IP_PORT_DIVIDER not in str(address):
                    raise ValueError("address must be in ip:port format")
                addr_ip, addr_port = str(address).split(IP_PORT_DIVIDER, 1)
            ip_ports.append((addr_ip, int(addr_port)))
    elif ip and port is not None:
        ip_ports.append((ip, int(port)))
    else:
        raise ValueError("instances/address/instance/ip_port is required")

    # 先按 IP 查机器，再按 (machine_id, port) 命中实例。不从 Cluster 做 JOIN，也不对空条件 filter。
    from backend.db_meta.models import Machine

    ip_to_machine_ids = defaultdict(list)
    ips = {addr_ip for addr_ip, _port in ip_ports}
    for machine_id, machine_ip in Machine.objects.filter(ip__in=ips).values_list("bk_host_id", "ip"):
        ip_to_machine_ids[machine_ip].append(machine_id)

    pairs = set()
    for addr_ip, addr_port in ip_ports:
        for machine_id in ip_to_machine_ids.get(addr_ip, []):
            pairs.add((machine_id, addr_port))

    cluster_ids = _cluster_ids_by_machine_port_pairs(pairs)
    if not cluster_ids:
        raise ValueError("parse error, no clusters found for the given params")

    return cluster_ids
