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

import logging
from collections import defaultdict

logger = logging.getLogger("root")


def parse_ip_list(ip) -> list:
    """Parse a single IP or a comma/semicolon separated IP list."""
    if not ip:
        return []
    raw = str(ip).replace("，", ",").replace(";", ",")
    ips = []
    for part in raw.split(","):
        item = part.strip()
        if item and item not in ips:
            ips.append(item)
    return ips


def deploy_exporter(ip: str = None, port: int = 0, bk_cloud_id: int = 0, cluster_domain: str = None) -> list:
    """按 IP 列表或集群域名触发 exporter INSTALL，返回执行日志。"""
    cluster_domain = (cluster_domain or "").strip()
    ip = (ip or "").strip()
    if cluster_domain and ip:
        return ["error: --cluster_domain and --ip cannot be specified at the same time"]
    if cluster_domain:
        return deploy_exporter_by_cluster_domain(cluster_domain, port)
    return deploy_exporter_by_ip(ip or None, port, bk_cloud_id)


def deploy_exporter_by_cluster_domain(cluster_domain: str, port: int = 0) -> list:
    from backend.db_meta.enums import ClusterType
    from backend.db_meta.models import Cluster
    from backend.flow.utils.cc_manage import trigger_operate_collector

    lines = [f"deploy_exporter: cluster_domain: {cluster_domain}, port: {port}"]
    try:
        cluster = Cluster.objects.get(immute_domain=cluster_domain)
    except Cluster.DoesNotExist:
        lines.append(f"error: Cluster.DoesNotExist: {cluster_domain}")
        return lines
    except Exception as err:
        lines.append(f"error: Exception: {err}")
        return lines

    machine_type_instances = defaultdict(dict)
    for inst in cluster.storageinstance_set.select_related("machine").all():
        if port > 0 and inst.port != port:
            continue
        machine_type_instances[inst.machine.machine_type][inst.bk_instance_id] = f"{inst.machine.ip}:{inst.port}"
    for inst in cluster.proxyinstance_set.select_related("machine").all():
        if port > 0 and inst.port != port:
            continue
        machine_type_instances[inst.machine.machine_type][inst.bk_instance_id] = f"{inst.machine.ip}:{inst.port}"

    if not machine_type_instances:
        lines.append(f"error: no instance found, cluster_domain: {cluster_domain}, port: {port}")
        return lines

    db_type = ClusterType.cluster_type_to_db_type(cluster.cluster_type)
    for machine_type, bk_instance_ids in machine_type_instances.items():
        lines.append(f"info: machine_type: {machine_type}, bk_instance_ids: {bk_instance_ids}")
        trigger_operate_collector(db_type, machine_type, list(bk_instance_ids.keys()), "INSTALL")
        lines.append(
            f"success: trigger_operate_collector: {db_type} {machine_type}, "
            f"{list(bk_instance_ids.keys())}, INSTALL"
        )
    logger.info("deploy_exporter finished: %s", lines[-1])
    return lines


def deploy_exporter_by_ip(ip: str, port: int = 0, bk_cloud_id: int = 0) -> list:
    ips = parse_ip_list(ip)
    if not ips:
        return [
            f"deploy_exporter: ip: {ip}, port: {port}, bk_cloud_id: {bk_cloud_id}",
            "error: ip or bk_cloud_id is None",
        ]
    lines = []
    for one_ip in ips:
        lines.extend(_deploy_exporter_one_ip(one_ip, port, bk_cloud_id))
    return lines


def _deploy_exporter_one_ip(ip: str, port: int = 0, bk_cloud_id: int = 0) -> list:
    from backend.db_meta.enums import ClusterType
    from backend.db_meta.models import Machine, ProxyInstance, StorageInstance
    from backend.flow.utils.cc_manage import trigger_operate_collector

    lines = [f"deploy_exporter: ip: {ip}, port: {port}, bk_cloud_id: {bk_cloud_id}"]
    try:
        machine = Machine.objects.get(ip=ip, bk_cloud_id=bk_cloud_id)
        machine_type = machine.machine_type
    except Machine.DoesNotExist:
        lines.append(f"error: Machine.DoesNotExist: {bk_cloud_id}:{ip}")
        return lines
    except Exception as err:
        lines.append(f"error: Exception: {err}")
        return lines

    bk_instance_ids = {}
    for inst in StorageInstance.objects.filter(machine__ip=ip, machine__bk_cloud_id=bk_cloud_id):
        if port > 0 and inst.port != port:
            continue
        bk_instance_ids[inst.bk_instance_id] = f"{inst.machine.ip}:{inst.port}"
    for inst in ProxyInstance.objects.filter(machine__ip=ip, machine__bk_cloud_id=bk_cloud_id):
        if port > 0 and inst.port != port:
            continue
        bk_instance_ids[inst.bk_instance_id] = f"{inst.machine.ip}:{inst.port}"

    if len(bk_instance_ids.keys()) == 0:
        lines.append(f"error: no instance found, ip: {ip}, bk_cloud_id: {bk_cloud_id}, port: {port}")
        return lines
    lines.append(f"info: bk_instance_ids: {bk_instance_ids}")
    db_type = ClusterType.cluster_type_to_db_type(machine.cluster_type)
    trigger_operate_collector(db_type, machine_type, list(bk_instance_ids.keys()), "INSTALL")
    lines.append(
        f"success: trigger_operate_collector: {db_type} {machine_type}, {list(bk_instance_ids.keys())}, INSTALL"
    )
    logger.info("deploy_exporter finished: %s", lines[-1])
    return lines
