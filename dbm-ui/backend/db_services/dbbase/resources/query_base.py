from collections import defaultdict

from django.db.models import Q

from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import ClusterEntryType
from backend.db_meta.models import Cluster, Tag


def build_q_for_cluster_name_or_alias(name):
    names = [name.strip() for name in name.split(",") if name.strip()]
    if len(names) == 1:
        single_name = names[0]
        query = Q(name__icontains=single_name) | Q(alias__icontains=single_name)
    else:
        query = Q(name__in=names) | Q(alias__in=names)

    return query


def build_q_for_domain_by_cluster(domains, role=None):
    # 域名可能会带端口查询，要清除掉端口
    domains = [domain.split(":")[0] for domain in domains]
    # 基础查询条件
    base_query = Q()
    if role:
        base_query &= Q(clusterentry__role=role)

    # 单个域名模糊查询，多个域名精确查询
    if len(domains) == 1:
        query = Q(clusterentry__entry__icontains=domains[0].strip())
    else:
        # 使用strip确保去除前后空格
        domains = [domain.strip() for domain in domains if domain.strip()]
        query = Q(clusterentry__entry__in=domains)
    return base_query & query


def build_q_for_domain_by_instance(query_params):
    # 从查询参数中提取域
    domains = query_params.get("domain", "").split(",")

    # 基础查询条件
    base_query = Q(cluster__clusterentry__cluster_entry_type=ClusterEntryType.DNS.value)

    if len(domains) == 1:  # 单个域，执行模糊查询
        query = Q(cluster__clusterentry__entry__icontains=domains[0].strip())
    else:
        domains = [domain.strip() for domain in domains if domain.strip()]
        query = Q(cluster__clusterentry__entry__in=domains)

    return base_query & query


def build_q_for_domain_by_machines(query_params):
    # 从查询参数中提取域
    domains = query_params.get("domain", "").split(",")

    base_query = Q()
    if len(domains) == 1:
        storage_instance_query = Q(storageinstance__cluster__clusterentry__entry__icontains=domains[0].strip())
        proxy_instance_query = Q(proxyinstance__cluster__clusterentry__entry__icontains=domains[0].strip())
    else:
        domains = [domain.strip() for domain in domains if domain.strip()]
        storage_instance_query = Q(storageinstance__cluster__clusterentry__entry__in=domains)
        proxy_instance_query = Q(proxyinstance__cluster__clusterentry__entry__in=domains)

    return base_query & storage_instance_query | base_query & proxy_instance_query


def build_q_for_domain_by_mongo_instance(query_params):
    # 从查询参数中提取域
    domains = query_params.get("domain", "").split(",")
    # 基础查询条件
    base_query = Q(cluster__clusterentry__cluster_entry_type=ClusterEntryType.DNS.value)

    if len(domains) == 1:  # 单个域，执行模糊查询
        query = Q(bind_entry__entry=domains[0].strip())
    else:
        domains = [domain.strip() for domain in domains if domain.strip()]
        query = Q(bind_entry__entry__in=domains)

    return base_query & query


def build_q_for_instance_filter(params_data: dict) -> Q:
    instance_list = params_data.get("instance", "").split(",")
    # 初始化两个空的Q对象，稍后用于构造过滤条件
    q_ip = Q()
    q_ip_port = Q()
    # 对筛选条件进行区分ip,还是ip:port
    for instance in instance_list:
        if IP_PORT_DIVIDER in instance:
            ip, port = instance.split(IP_PORT_DIVIDER)
            q_ip_port |= Q(machine__ip=ip, port=port)
        else:
            q_ip |= Q(machine__ip=instance)

    # 合并两种过滤条件
    return q_ip | q_ip_port


def build_empty_and_in_q(field_name: str, raw_value: str, field_expr: str = "exact") -> Q:
    values = [v.strip() for v in raw_value.split(",") if v.strip()]
    if not values:
        return Q()

    if len(values) == 1 and values[0] != "__empty__":
        return Q(**{f"{field_name}__{field_expr}": values[0]})

    condition = Q()
    if "__empty__" in values:
        condition |= Q(**{f"{field_name}__isnull": True}) | Q(**{field_name: ""})

    normal_values = [v for v in values if v != "__empty__"]
    if normal_values:
        condition |= Q(**{f"{field_name}__in": normal_values})

    return condition


def build_q_for_tag_ids(tag_ids):
    """按标签筛选：同一标签键的多个值取或，不同标签键之间取且。"""
    if not tag_ids:
        return Q()

    tag_ids_by_key = defaultdict(list)
    for tag_id, key in Tag.objects.filter(id__in=tag_ids.split(",")).values_list("id", "key"):
        tag_ids_by_key[key].append(tag_id)
    if not tag_ids_by_key:
        return Q(pk__in=[])

    query = Q()
    for selected_ids in tag_ids_by_key.values():
        # 每个标签键使用独立子查询，集群须命中该键下的任一所选值。
        query &= Q(pk__in=Cluster.objects.filter(tags__in=selected_ids).values("pk"))
    return query


def build_q_for_tag_keys(tag_keys):
    """按标签键筛选：集群必须包含全部所选标签键，缺任一键即不命中。"""
    query = Q()
    if tag_keys:
        for key in set(tag_keys.split(",")):
            query &= Q(pk__in=Cluster.objects.filter(tags__key=key).values("pk"))
    return query
