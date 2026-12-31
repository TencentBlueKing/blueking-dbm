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

import re
from ipaddress import IPv4Address, ip_address

from django.db.models import Q
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from backend.db_meta.models import Cluster

MAX_DOMAINS = 1000

# 备份失败事件将备份主机 IP 写入 target，策略聚合保留了 target，但未保留 instance_host。
# 当 event.ip 缺失时，查询和展示可通过 tags.target 找到备份主机。其他策略的 target 未必是主机 IP，
# 因此只对该策略启用兜底。名称须与监控中的策略原名精确匹配，不参与国际化翻译。
MYSQL_BACKUP_FAILED_ALERT = "MySQL 备份执行失败"


def split_values(raw):
    values = (value.strip() for value in re.split(r"[,\r\n]", raw))
    return list(dict.fromkeys(value for value in values if value))


def alert_hosts(ip, instance):
    # 仅旧链接的 instance 参数允许从 IP:端口提取地址，ip 参数中的带端口输入应被丢弃。
    candidates = split_values(ip)
    for value in split_values(instance):
        host, separator, port = value.partition(":")
        if not separator or (re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535):
            candidates.append(host)

    hosts = {}
    for value in candidates:
        try:
            hosts[str(IPv4Address(value))] = None
        except ValueError:
            continue
    return list(hosts)


def quoted(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def host_query(hosts):
    """单个 ip 节点可让监控同时匹配 assign_tags.ip。实例地址以冒号限定完整 IP。"""
    # 监控只对首个 ip 节点扩展分派标签，因此批量地址要合并在同一个节点中。
    ips = " OR ".join(quoted(host) for host in hosts)
    # 将 IP 和冒号一起放进引号，通配符只匹配冒号后的端口部分。
    instances = " OR ".join(quoted(f"{host}:*") for host in hosts)
    # 备份失败策略的 target 维度是备份主机。用未分词字段精确限定告警名称。
    backup = f"(alert_name.raw:{quoted(MYSQL_BACKUP_FAILED_ALERT)} AND tags.target:({ips}))"
    return f"(ip:({ips}) OR tags.instance_host:({ips}) OR tags.instance:({instances}) OR {backup})"


def alert_tags(alert, *, allow_display_key=False):
    """统一监控返回的普通维度和带 tags. 前缀的维度。"""
    tags = {}
    for tag in alert.get("tags") or alert.get("dimensions") or []:
        if not isinstance(tag, dict):
            continue
        key = tag.get("key")
        # 展示名只用于 IP 回填，不能用于判定业务权限。
        if not key and allow_display_key:
            key = tag.get("display_key")
        if isinstance(key, str) and key:
            tags[key.removeprefix("tags.")] = tag.get("value")
    return tags


def alert_appid(alert):
    try:
        return int(alert_tags(alert).get("appid") or 0)
    except (TypeError, ValueError):
        return 0


def alert_host_ip(alert):
    """保留主机 IP，缺失时从实例或分派标签补齐展示值。"""
    # 列表的 tags 通常来自 dimensions。普通 ip 标签可能指采集器，不能当作目标主机。
    original_ip = alert.get("ip")
    if isinstance(original_ip, str) and original_ip:
        try:
            ip_address(original_ip)
            return original_ip
        except ValueError:
            pass

    tags = alert_tags(alert, allow_display_key=True)
    candidates = [tags.get("bk_target_ip"), tags.get("instance_host")]
    if tags.get("instance"):
        candidates.extend(alert_hosts("", str(tags["instance"])))
    candidates.extend(
        tag.get("value") for tag in alert.get("assign_tags") or [] if isinstance(tag, dict) and tag.get("key") == "ip"
    )
    # 与查询条件保持一致，其他策略的 target 可能是域名或其他对象标识。
    if alert.get("alert_name") == MYSQL_BACKUP_FAILED_ALERT:
        candidates.append(tags.get("target"))
    for value in candidates:
        if not value:
            continue
        try:
            return str(IPv4Address(str(value)))
        except ValueError:
            continue
    return ""


def matching_domains(keywords, params, managed_biz_ids):
    """监控对 tags 仅支持精确匹配，先按业务范围展开完整域名。"""
    filters = Q()
    for keyword in keywords:
        if not re.fullmatch(r"[A-Za-z0-9_.#-]+", keyword):
            raise ValidationError({"cluster_domain": _("请输入有效的集群域名关键词")})
        filters |= Q(immute_domain__icontains=keyword)
    if params.get("bk_biz_id"):
        filters &= Q(bk_biz_id=params["bk_biz_id"])
    if params.get("bk_biz_ids"):
        filters &= Q(bk_biz_id__in=params["bk_biz_ids"])
    if managed_biz_ids is not None:
        filters &= Q(bk_biz_id__in=managed_biz_ids)
    # 保留库中域名的原始大小写供监控精确匹配。已从本地删除的集群无法通过此条件查到。
    # 多取一条判断是否超限，避免把截断的结果当作完整筛选条件发给监控。
    domains = list(Cluster.objects.filter(filters).values_list("immute_domain", flat=True)[: MAX_DOMAINS + 1])
    if len(domains) > MAX_DOMAINS:
        message = _("匹配的集群域名超过 {} 个，请缩小筛选范围").format(MAX_DOMAINS)
        raise ValidationError({"cluster_domain": message})
    return domains


def pop_alert_conditions(params, managed_biz_ids=None):
    """结构化条件和查询表达式在监控分页前取交集。None 表示没有匹配的集群。"""
    conditions = []
    expressions = []
    if "ip" in params:
        expressions.append(host_query(params.pop("ip")))
    if "description" in params:
        # 告警内容按词项索引，使用短语查询，避免多字中文或带空格的关键词被当作单个词项。
        expressions.append(f'description: {quoted(params.pop("description"))}')
    if "alert_name" in params:
        # 监控会在 include 值两端添加通配符，用户输入的通配符按普通字符处理。
        literal = re.sub(r"([\\*?])", r"\\\1", params.pop("alert_name"))
        conditions.append({"key": "alert_name", "method": "include", "value": [literal], "condition": "and"})
    if "cluster_domain" in params:
        domains = matching_domains(params.pop("cluster_domain"), params, managed_biz_ids)
        if not domains:
            return None
        conditions.append({"key": "tags.cluster_domain", "method": "eq", "value": domains, "condition": "and"})
    if conditions:
        params["conditions"] = conditions
    for key, field in (
        ("bk_biz_id", "tags.appid"),
        ("bk_biz_ids", "tags.appid"),
        ("severity", "severity"),
        ("stage", "stage"),
        ("status", "status"),
    ):
        if key not in params:
            continue
        value = params.pop(key)
        if isinstance(value, list):
            if value:
                terms = [f"{field}: {quoted(item)}" for item in dict.fromkeys(value)]
                expressions.append("(" + " OR ".join(terms) + ")")
        else:
            expressions.append(f"{field}: {quoted(value)}")
    return expressions
