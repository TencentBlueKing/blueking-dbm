# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

按集群标签配置告警子策略监控目标

监控侧没有标签概念，只认集群域名。因此 DBM 侧保留两份数据：
- 配置态：MonitorPolicy.tag_conditions，永久保留用户配置的标签条件
- 生效态：MonitorPolicy.targets 中的 cluster_domain，由标签条件编译出的域名列表

本模块负责两者之间的编译、校验、有效性判断，以及集群/标签变化后的增量同步。
注意：生效态永远只能由本模块计算，不能反向推导配置态。
"""
import logging
import uuid
from collections import defaultdict
from typing import Iterable, List, Optional, Set, Tuple

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType
from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster, Tag
from backend.db_monitor.constants import (
    TAG_DOMAIN_PLACEHOLDER,
    TAG_POLICY_SYNC_LOCK_KEY,
    TAG_POLICY_SYNC_LOCK_TTL,
    TagConditionStatus,
    TagMatchType,
    TargetLevel,
)
from backend.db_monitor.models import ClusterTagSnapshot, MonitorPolicy
from backend.exceptions import ValidationError
from backend.utils.md5 import count_md5
from backend.utils.redis import RedisConn

logger = logging.getLogger("root")

# 定时任务/系统操作的默认操作人
SYSTEM_USER = "system"

# 只有持有锁的调用方能释放锁，避免误删他人的锁
_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""

# 对象条件目标的运算符展示映射：eq 为多值集合，展示为 in 更符合阅读习惯
_TARGET_METHOD_DISPLAY = {"eq": "in", "neq": "not in"}


# ---------------------------------------------------------------------------
# 定时同步的全局锁：同一时刻只跑一轮，不参与页面保存
# 页面保存的并发（值域重叠）不做拦截，详见 views.policy._clone_policy
# ---------------------------------------------------------------------------
def acquire_sync_lock() -> Optional[str]:
    """抢同步锁，成功返回 token，失败返回 None（上一轮还在跑）"""
    token = uuid.uuid4().hex
    if RedisConn.set(TAG_POLICY_SYNC_LOCK_KEY, token, nx=True, ex=TAG_POLICY_SYNC_LOCK_TTL):
        return token
    return None


def release_sync_lock(token: str) -> None:
    """释放同步锁，Lua 比对 token，只删自己加的"""
    try:
        RedisConn.register_script(_RELEASE_LOCK_LUA)(keys=[TAG_POLICY_SYNC_LOCK_KEY], args=[token])
    except Exception:  # pylint: disable=broad-except
        # 释放失败不影响主流程，锁会由 TTL 兜底过期
        logger.exception("[tag_policy] release sync lock failed")


# ---------------------------------------------------------------------------
# 标签条件本身
# ---------------------------------------------------------------------------
def get_tag_condition(policy) -> Optional[dict]:
    """取策略上的标签条件，未配置返回 None"""
    conditions = policy.tag_conditions or []
    return conditions[0] if conditions else None


def build_summaries(policy) -> List[str]:
    """列表监控目标列的展示文本，同时也是列表搜索的冗余文本"""
    condition = get_tag_condition(policy)
    if condition:
        key, values = condition["key"], condition["values"]
        if condition["match_type"] == TagMatchType.EXISTS.value:
            return [_("{}: 任意值").format(key)]
        if len(values) == 1:
            return [_("{}: {}").format(key, values[0])]
        return [_("{} in {}").format(key, ", ".join(values))]

    # 按对象条件：平台级和 appid 都不展示，appid 就是策略所属业务，列出来只增加干扰信息
    hidden_levels = (TargetLevel.PLATFORM.value, TargetLevel.APP.value)
    summaries = []
    for target in policy.targets or []:
        if target.get("level") in hidden_levels:
            continue
        rule = target.get("rule") or {}
        key, values, method = rule.get("key"), rule.get("value") or [], rule.get("method", "eq")
        if not key or not values:
            continue
        operator = _TARGET_METHOD_DISPLAY.get(method, method)
        summaries.append(f"{key} {operator} {', '.join(map(str, values))}")

    return summaries


def get_tag_values(bk_biz_id: int, key: str) -> Set[str]:
    """业务下某个标签键的全部可选值"""
    return set(Tag.objects.filter(bk_biz_id=bk_biz_id, key=key, type=TagType.CLUSTER).values_list("value", flat=True))


def get_biz_tag_values_cache(bk_biz_id) -> dict:
    """列表序列化用的标签值缓存：一次查出业务下全部集群标签，避免逐条查库

    返回 {(bk_biz_id, key): set(values)}；bk_biz_id 非法时返回空字典。
    """
    try:
        bk_biz_id = int(bk_biz_id)
    except (TypeError, ValueError):
        return {}

    tag_values_cache = defaultdict(set)
    rows = Tag.objects.filter(bk_biz_id=bk_biz_id, type=TagType.CLUSTER).values_list("key", "value")
    for key, value in rows:
        tag_values_cache[(bk_biz_id, key)].add(value)
    return tag_values_cache


def build_condition_status(bk_biz_id: int, tag_conditions: list, tag_values_cache: Optional[dict] = None) -> dict:
    """标签条件的有效性：标签键/值被删除后用于列表置灰与 tooltip

    tag_values_cache 为 {(bk_biz_id, key): set(values)} 时直接取用，避免列表序列化逐条查库。
    """
    conditions = tag_conditions or []
    if not conditions:
        return {"status": TagConditionStatus.VALID.value, "invalid_values": []}

    condition = conditions[0]
    if tag_values_cache is not None:
        exist_values = tag_values_cache.get((bk_biz_id, condition["key"]), set())
    else:
        exist_values = get_tag_values(bk_biz_id, condition["key"])

    # 标签键已删除
    if not exist_values:
        return {"status": TagConditionStatus.INVALID.value, "invalid_values": condition["values"]}

    # 任意值只关心标签键是否存在
    if condition["match_type"] == TagMatchType.EXISTS.value:
        return {"status": TagConditionStatus.VALID.value, "invalid_values": []}

    invalid_values = [value for value in condition["values"] if value not in exist_values]
    if not invalid_values:
        return {"status": TagConditionStatus.VALID.value, "invalid_values": []}
    if len(invalid_values) == len(condition["values"]):
        return {"status": TagConditionStatus.INVALID.value, "invalid_values": invalid_values}

    return {"status": TagConditionStatus.PARTIAL.value, "invalid_values": invalid_values}


# ---------------------------------------------------------------------------
# 条件编译：标签 -> 集群域名
# ---------------------------------------------------------------------------
def resolve_policy_domains(policy) -> List[str]:
    """把策略的标签条件编译成集群域名列表

    三重收敛：
    1. 业务：策略所属业务，标签策略不会命中其他业务的集群
    2. 组件：策略 db_type 对应的全部 cluster_type（如 redis 有十几种集群类型）
    3. 标签：同一 filter 内的 key/value 落在同一行标签关联上

    标签匹配只按 key/value，不额外限制 tag.bk_biz_id：
    集群已经按业务过滤过，集群上的标签必然属于该业务。
    """
    condition = get_tag_condition(policy)
    if not condition:
        return []

    cluster_types = ClusterType.db_type_to_cluster_types(policy.db_type) or []
    if not cluster_types:
        return []

    # 注意：tags__ 的多个条件必须写在同一个 filter() 中，否则 Django 会拆成多次 JOIN，
    # 变成「存在某行标签 key 匹配」且「存在另一行标签 value 匹配」，导致跨标签行误命中
    tag_filters = {"tags__type": TagType.CLUSTER, "tags__key": condition["key"]}
    if condition["match_type"] != TagMatchType.EXISTS.value:
        tag_filters["tags__value__in"] = condition["values"]

    clusters = Cluster.objects.filter(bk_biz_id=policy.bk_biz_id, cluster_type__in=cluster_types, **tag_filters)

    return sorted(set(clusters.values_list("immute_domain", flat=True)))


def build_tag_targets(policy, domains: Iterable[str]) -> list:
    """按标签条件重建监控目标
    标签模式只表达「某业务下符合标签的集群」，因此 targets 一律重建：
    """
    is_promql = bool(policy.agg_info and policy.agg_info[0].get("promql"))
    method = "=" if is_promql else "eq"

    targets = []
    if policy.bk_biz_id:
        targets.append(
            {
                "level": TargetLevel.APP.value,
                "rule": {"key": TargetLevel.APP.value, "method": method, "value": [str(policy.bk_biz_id)]},
            }
        )

    targets.append(
        {
            "level": TargetLevel.CLUSTER.value,
            "rule": {
                "key": TargetLevel.CLUSTER.value,
                "method": method,
                "value": list(domains) or [TAG_DOMAIN_PLACEHOLDER],
            },
        }
    )

    return targets


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def _validate_key_and_values(bk_biz_id: int, condition: dict) -> None:
    """标签键、标签值必须仍然存在

    只挡「页面停留期间标签被删除」这种情况：值为空、eq 多值等结构问题由
    TagConditionSerializer 保证，这里不重复校验。
    """
    exist_values = get_tag_values(bk_biz_id, condition["key"])
    if not exist_values:
        raise ValidationError(_("标签键 [{}] 不存在或已从业务移除，请重新选择").format(condition["key"]))

    if condition["match_type"] == TagMatchType.EXISTS.value:
        return

    invalid_values = [value for value in condition["values"] if value not in exist_values]
    if invalid_values:
        raise ValidationError(
            _("标签值 [{}] 已被删除，请重新选择").format(", ".join(invalid_values)),
            data={"invalid_values": invalid_values},
        )


def _validate_value_range(bk_biz_id: int, parent_id: int, policy_id: Optional[int], condition: dict) -> None:
    """同一父策略下、同一标签键的值域不允许重叠

    子策略的 parent_id 都指向平台策略，不同业务的子策略互为兄弟，
    因此必须按业务隔离后再比较，否则会误判跨业务冲突。
    停用、部分失效、已失效的子策略按原保存值域参与判断；
    不同标签键、按对象条件的子策略不参与判断。
    """
    sub_policies = (
        MonitorPolicy.objects.filter(parent_id=parent_id, bk_biz_id=bk_biz_id)
        .exclude(id=policy_id or 0)
        .only("id", "name", "tag_conditions")
    )
    for sub_policy in sub_policies:
        tag_condition = get_tag_condition(sub_policy)
        if not tag_condition or tag_condition["key"] != condition["key"]:
            continue

        # 任意值视为全集，否则两个值集合有交集即算重叠
        overlapped = (
            condition["match_type"] == TagMatchType.EXISTS.value
            or tag_condition["match_type"] == TagMatchType.EXISTS.value
            or bool(set(condition["values"]) & set(tag_condition["values"]))
        )
        if overlapped:
            raise ValidationError(_("标签键 [{}] 的值域与子策略 [{}] 重叠，请调整").format(condition["key"], sub_policy.name))


def validate_tag_conditions(
    bk_biz_id: int, parent_id: int, tag_conditions: list, policy_id: Optional[int] = None
) -> None:
    """标签条件的业务校验，通过后才允许落库"""
    conditions = tag_conditions or []
    if not conditions:
        return

    if not parent_id:
        raise ValidationError(_("仅业务告警子策略支持按集群标签配置监控目标"))

    if len(conditions) > 1:
        raise ValidationError(_("每条子策略最多只能配置一个标签键"))

    condition = conditions[0]
    _validate_key_and_values(bk_biz_id, condition)
    _validate_value_range(bk_biz_id, parent_id, policy_id, condition)


# ---------------------------------------------------------------------------
# 快照与同步：定时任务对比集群标签变化，只重算受影响的策略
# ---------------------------------------------------------------------------
def list_policy_biz_ids() -> List[int]:
    """存在按集群标签配置的子策略的业务列表，只有这些业务需要建快照"""
    biz_ids = set()
    for policy in MonitorPolicy.objects.filter(parent_id__gt=0).only("id", "bk_biz_id", "tag_conditions"):
        if policy.tag_conditions:
            biz_ids.add(policy.bk_biz_id)
    return sorted(biz_ids)


def _cluster_type_to_db_type(cluster_type: str) -> str:
    try:
        return ClusterType.cluster_type_to_db_type(cluster_type)
    except ValueError:
        logger.warning("[tag_policy] unknown cluster_type: %s", cluster_type)
        return ""


def diff_cluster_tags(bk_biz_ids: Iterable[int]) -> Tuple[Set[Tuple[int, str]], int, dict]:
    """对比集群标签快照，返回 (有变动的 (bk_biz_id, db_type) 集合, 变动集群数, 待提交的快照变更)

    只计算不落库：调用方在监控策略同步成功后，再通过 commit_cluster_tag_snapshots 保存快照，
    这样同步失败时快照保持旧值，下一轮还能重新识别并重试。
    变动包含：新增集群、标签变化、集群被删除（只能通过快照差集识别）。
    """
    affected: Set[Tuple[int, str]] = set()
    biz_ids = list(bk_biz_ids)
    if not biz_ids:
        return affected, 0, {}

    snapshots = {
        snapshot.cluster_id: snapshot for snapshot in ClusterTagSnapshot.objects.filter(bk_biz_id__in=biz_ids)
    }
    to_create, to_update, changed = [], [], 0

    clusters = list(
        Cluster.objects.filter(bk_biz_id__in=biz_ids).values("id", "bk_biz_id", "cluster_type", "immute_domain")
    )
    # 按业务关联过滤，避免 cluster_id__in 大列表；同时直接带出标签键值，省掉按 tag_id 二次回查。
    # 只统计集群类型标签，与 resolve_policy_domains 的匹配口径一致
    relations = Cluster.tags.through.objects.filter(
        cluster__bk_biz_id__in=biz_ids, tag__type=TagType.CLUSTER
    ).values_list("cluster_id", "tag__key", "tag__value")
    cluster_tags = defaultdict(list)
    for cluster_id, key, value in relations:
        cluster_tags[cluster_id].append(f"{key}={value}")

    for cluster in clusters:
        bk_biz_id = cluster["bk_biz_id"]
        digest = count_md5(sorted(cluster_tags.get(cluster["id"], [])))
        db_type = _cluster_type_to_db_type(cluster["cluster_type"])
        snapshot = snapshots.pop(cluster["id"], None)

        # 1. 快照里没有：新集群
        if snapshot is None:
            to_create.append(
                ClusterTagSnapshot(
                    cluster_id=cluster["id"],
                    bk_biz_id=bk_biz_id,
                    cluster_type=cluster["cluster_type"],
                    immute_domain=cluster["immute_domain"],
                    tag_digest=digest,
                    creator=SYSTEM_USER,
                    updater=SYSTEM_USER,
                )
            )
            affected.add((bk_biz_id, db_type))
            changed += 1
            continue

        # 2. 标签、归属和集群域名都没变。不比较 cluster_type：同一 db_type 内的集群类型都在匹配范围内，
        #    类型变了不影响命中结果，而跨 db_type 的类型变更不存在
        if (
            snapshot.tag_digest == digest
            and snapshot.bk_biz_id == bk_biz_id
            and snapshot.immute_domain == cluster["immute_domain"]
        ):
            continue

        # 3. 变了：集群转到别的业务时，原业务下与它相关的策略也要重算
        if snapshot.bk_biz_id != bk_biz_id:
            affected.add((snapshot.bk_biz_id, _cluster_type_to_db_type(snapshot.cluster_type)))

        snapshot.bk_biz_id = bk_biz_id
        snapshot.cluster_type = cluster["cluster_type"]
        snapshot.immute_domain = cluster["immute_domain"]
        snapshot.tag_digest = digest
        snapshot.updater = SYSTEM_USER
        to_update.append(snapshot)
        affected.add((bk_biz_id, db_type))
        changed += 1

    # 4. 快照里剩下的是已删除的集群
    for snapshot in snapshots.values():
        affected.add((snapshot.bk_biz_id, _cluster_type_to_db_type(snapshot.cluster_type)))
        changed += 1

    pending = {"create": to_create, "update": to_update, "delete_ids": list(snapshots.keys())}
    return affected, changed, pending


def commit_cluster_tag_snapshots(pending: dict) -> None:
    """提交集群标签快照变更：仅在受影响策略全部同步成功后调用"""
    to_create = pending.get("create") or []
    to_update = pending.get("update") or []
    delete_ids = pending.get("delete_ids") or []
    if not (to_create or to_update or delete_ids):
        return

    with transaction.atomic():
        if to_create:
            ClusterTagSnapshot.objects.bulk_create(to_create, batch_size=500)
        if to_update:
            # update_at 为 auto_now，bulk_update 不会自动刷新，这里不纳入更新字段
            ClusterTagSnapshot.objects.bulk_update(
                to_update, ["bk_biz_id", "cluster_type", "immute_domain", "tag_digest", "updater"], batch_size=500
            )
        if delete_ids:
            ClusterTagSnapshot.objects.filter(cluster_id__in=delete_ids).delete()


def list_sync_policy_ids(pairs: Optional[Iterable[Tuple[int, str]]] = None) -> List[int]:
    """列出需要重算的子策略

    pairs 为 (bk_biz_id, db_type) 集合，传 None 表示全量。
    """
    pair_set = set(pairs) if pairs is not None else None
    if pair_set is not None and not pair_set:
        return []

    policy_ids = []
    for policy in MonitorPolicy.objects.filter(parent_id__gt=0).only("id", "bk_biz_id", "db_type", "tag_conditions"):
        if not policy.tag_conditions:
            continue
        if pair_set is not None and (policy.bk_biz_id, policy.db_type) not in pair_set:
            continue
        policy_ids.append(policy.id)
    return policy_ids


def cleanup_snapshots(biz_ids: Iterable[int]) -> None:
    """清理不再有标签子策略的业务的快照，避免数据长期滞留"""
    biz_ids = list(biz_ids)
    if not biz_ids:
        ClusterTagSnapshot.objects.all().delete()
        return
    ClusterTagSnapshot.objects.exclude(bk_biz_id__in=biz_ids).delete()


def sync_policy(policy_id: int, force: bool = False) -> bool:
    """重算单个策略的集群域名并同步监控，返回是否发生了变更

    只写生效态(targets)，绝不修改 tag_conditions，避免覆盖用户正在编辑的配置。
    不加锁：写回前重读 update_at，若用户在本次计算期间保存过则放弃本轮，
    以用户的写入为准（用户保存时已经按新条件算过 targets，不需要补偿）。
    """
    policy = MonitorPolicy.objects.filter(id=policy_id).first()
    if not policy or not policy.tag_conditions:
        return False

    domains = resolve_policy_domains(policy)
    new_targets = build_tag_targets(policy, domains)
    if not force and new_targets == policy.targets:
        return False

    latest_update_at = MonitorPolicy.objects.filter(id=policy_id).values_list("update_at", flat=True).first()
    if latest_update_at and latest_update_at != policy.update_at:
        logger.info("[tag_policy] policy %s changed during sync, skip this round", policy_id)
        return False

    policy.targets = new_targets
    # targets 已按标签条件编译好，保存时跳过重复编译
    policy.save(skip_tag_compile=True)
    logger.info("[tag_policy] policy %s synced, matched clusters: %s", policy.id, len(domains))
    return True
