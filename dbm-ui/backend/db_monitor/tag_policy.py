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
from typing import Dict, Iterable, List, Optional, Set, Tuple

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType
from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster, Tag
from backend.db_monitor.constants import TAG_DOMAIN_PLACEHOLDER, TagConditionStatus, TagMatchType, TargetLevel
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
_release_lock_script = None


def _get_release_lock_script():
    """延迟加载 lua 脚本，避免模块导入时就触碰 redis 连接"""
    global _release_lock_script
    if _release_lock_script is None:
        _release_lock_script = RedisConn.register_script(_RELEASE_LOCK_LUA)
    return _release_lock_script


# 对象条件目标的运算符展示映射：eq 为多值集合，展示为 in 更符合阅读习惯
_TARGET_METHOD_DISPLAY = {"eq": "in", "neq": "not in"}


# ---------------------------------------------------------------------------
# 分布式锁：仅供定时同步任务做「同一时刻只跑一轮」的互斥
# 页面保存不加锁，值域重叠的并发窗口不做拦截，详见 views.policy._clone_policy
# ---------------------------------------------------------------------------
def try_lock(key: str, ttl: int) -> Optional[str]:
    """尝试加锁，成功返回 token，失败返回 None"""
    token = uuid.uuid4().hex
    return token if RedisConn.set(key, token, nx=True, ex=ttl) else None


def unlock(key: str, token: str) -> None:
    """释放锁（仅持有者可释放）"""
    try:
        _get_release_lock_script()(keys=[key], args=[token])
    except Exception:  # pylint: disable=broad-except
        # 释放失败不影响主流程，锁会由 TTL 兜底过期
        logger.exception("[tag_policy] unlock failed, key=%s", key)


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

    summaries = []
    for target in policy.targets or []:
        if target.get("level") == TargetLevel.PLATFORM.value:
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


def build_condition_status(bk_biz_id: int, tag_conditions: list) -> dict:
    """标签条件的有效性：标签键/值被删除后用于列表置灰与 tooltip"""
    conditions = tag_conditions or []
    if not conditions:
        return {"status": TagConditionStatus.VALID.value, "invalid_values": []}

    condition = conditions[0]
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
def resolve_domains(bk_biz_id: int, db_type: str, condition: dict) -> List[str]:
    """把标签条件编译成集群域名列表

    三重收敛：
    1. 业务：子策略所属业务，标签策略不会命中其他业务的集群
    2. 组件：策略 db_type 对应的全部 cluster_type（如 redis 有十几种集群类型）
    3. 标签：同一 filter 内的 key/value 落在同一行标签关联上

    标签匹配只按 key/value，不额外限制 tag.bk_biz_id：
    集群已经按业务过滤过，集群上的标签必然属于该业务或平台内置标签。
    """
    cluster_types = ClusterType.db_type_to_cluster_types(db_type) or []
    if not cluster_types:
        return []

    # 注意：tags__ 的多个条件必须写在同一个 filter() 中，否则 Django 会拆成多次 JOIN，
    # 变成「存在某行标签 key 匹配」且「存在另一行标签 value 匹配」，导致跨标签行误命中
    tag_filters = {"tags__type": TagType.CLUSTER, "tags__key": condition["key"]}
    if condition["match_type"] != TagMatchType.EXISTS.value:
        tag_filters["tags__value__in"] = condition["values"]

    clusters = Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type__in=cluster_types, **tag_filters)

    return sorted(set(clusters.values_list("immute_domain", flat=True)))


def resolve_policy_domains(policy) -> List[str]:
    """编译策略当前标签条件命中的集群域名"""
    condition = get_tag_condition(policy)
    if not condition:
        return []
    return resolve_domains(policy.bk_biz_id, policy.db_type, condition)


def build_tag_targets(bk_biz_id: int, targets: list, domains: Iterable[str]) -> list:
    """按标签条件重建监控目标

    标签模式只表达「某业务下符合标签的集群」，因此 targets 一律重建：
    appid 取策略所属业务，cluster_domain 取编译结果，其余对象条件全部丢弃，
    避免前端残留的条件（db_module、topic 等）缩小匹配范围。

    未命中任何集群时用占位值：监控侧 promql 渲染遇到空值列表会跳过过滤，
    等价于命中全部集群，必须避免空列表下发。
    """
    level_keys = set(TargetLevel.get_values())
    targets = [target for target in (targets or []) if (target.get("rule") or {}).get("key") not in level_keys]

    if bk_biz_id:
        targets.insert(
            0,
            {
                "level": TargetLevel.APP.value,
                "rule": {"key": TargetLevel.APP.value, "method": "eq", "value": [str(bk_biz_id)]},
            },
        )

    targets.append(
        {
            "level": TargetLevel.CLUSTER.value,
            "rule": {
                "key": TargetLevel.CLUSTER.value,
                "method": "eq",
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
# 快照与同步
# ---------------------------------------------------------------------------
def _cluster_type_to_db_type(cluster_type: str) -> str:
    try:
        return ClusterType.cluster_type_to_db_type(cluster_type)
    except ValueError:
        logger.warning("[tag_policy] unknown cluster_type: %s", cluster_type)
        return ""


def list_policy_biz_ids() -> List[int]:
    """存在按集群标签配置的子策略的业务列表，只有这些业务需要建快照"""
    biz_ids = set()
    for policy in MonitorPolicy.objects.filter(parent_id__gt=0).only("id", "bk_biz_id", "tag_conditions"):
        if policy.tag_conditions:
            biz_ids.add(policy.bk_biz_id)
    return sorted(biz_ids)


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


def get_cluster_tag_digests(bk_biz_id: int) -> Dict[int, dict]:
    """计算业务下所有集群的标签指纹"""
    clusters = list(Cluster.objects.filter(bk_biz_id=bk_biz_id).values("id", "cluster_type", "immute_domain"))
    if not clusters:
        return {}

    cluster_ids = [cluster["id"] for cluster in clusters]
    relations = list(
        Cluster.tags.through.objects.filter(cluster_id__in=cluster_ids).values_list("cluster_id", "tag_id")
    )
    tag_map = {tag.id: (tag.key, tag.value) for tag in Tag.objects.filter(id__in={tag_id for _, tag_id in relations})}

    cluster_tags = defaultdict(list)
    for cluster_id, tag_id in relations:
        if tag_id in tag_map:
            cluster_tags[cluster_id].append("{}={}".format(*tag_map[tag_id]))

    return {
        cluster["id"]: {
            "cluster_type": cluster["cluster_type"],
            "immute_domain": cluster["immute_domain"],
            "digest": count_md5(sorted(cluster_tags.get(cluster["id"], []))),
        }
        for cluster in clusters
    }


def diff_cluster_tags(bk_biz_ids: Iterable[int]) -> Tuple[Set[Tuple[int, str]], int]:
    """对比集群标签快照，返回有变动的 (bk_biz_id, db_type) 集合，并同步快照表

    变动包含：新增集群、标签变化、集群被删除（只能通过快照差集识别）。
    """
    affected: Set[Tuple[int, str]] = set()
    biz_ids = list(bk_biz_ids)
    if not biz_ids:
        return affected, 0

    snapshots = {
        snapshot.cluster_id: snapshot for snapshot in ClusterTagSnapshot.objects.filter(bk_biz_id__in=biz_ids)
    }
    to_create, to_update, changed = [], [], 0

    for bk_biz_id in biz_ids:
        for cluster_id, info in get_cluster_tag_digests(bk_biz_id).items():
            db_type = _cluster_type_to_db_type(info["cluster_type"])
            snapshot = snapshots.pop(cluster_id, None)
            if snapshot is None:
                to_create.append(
                    ClusterTagSnapshot(
                        cluster_id=cluster_id,
                        bk_biz_id=bk_biz_id,
                        cluster_type=info["cluster_type"],
                        immute_domain=info["immute_domain"],
                        tag_digest=info["digest"],
                        creator=SYSTEM_USER,
                        updater=SYSTEM_USER,
                    )
                )
                affected.add((bk_biz_id, db_type))
                changed += 1
                continue

            if (
                snapshot.tag_digest == info["digest"]
                and snapshot.bk_biz_id == bk_biz_id
                and snapshot.cluster_type == info["cluster_type"]
            ):
                continue

            # 集群所属业务/组件发生变化时，原业务与该集群相关的策略也需要重算
            if snapshot.bk_biz_id != bk_biz_id or snapshot.cluster_type != info["cluster_type"]:
                affected.add((snapshot.bk_biz_id, _cluster_type_to_db_type(snapshot.cluster_type)))

            snapshot.bk_biz_id = bk_biz_id
            snapshot.cluster_type = info["cluster_type"]
            snapshot.immute_domain = info["immute_domain"]
            snapshot.tag_digest = info["digest"]
            snapshot.updater = SYSTEM_USER
            to_update.append(snapshot)
            affected.add((bk_biz_id, db_type))
            changed += 1

    # 快照里剩下的是已删除的集群
    for snapshot in snapshots.values():
        affected.add((snapshot.bk_biz_id, _cluster_type_to_db_type(snapshot.cluster_type)))
        changed += 1
    deleted_cluster_ids = list(snapshots.keys())

    with transaction.atomic():
        if to_create:
            ClusterTagSnapshot.objects.bulk_create(to_create, batch_size=500)
        if to_update:
            # update_at 为 auto_now，bulk_update 不会自动刷新，这里不纳入更新字段
            ClusterTagSnapshot.objects.bulk_update(
                to_update, ["bk_biz_id", "cluster_type", "immute_domain", "tag_digest", "updater"], batch_size=500
            )
        if deleted_cluster_ids:
            ClusterTagSnapshot.objects.filter(cluster_id__in=deleted_cluster_ids).delete()

    return affected, changed


def cleanup_snapshots(biz_ids: Iterable[int]) -> None:
    """清理不再有标签子策略的业务的快照，避免数据长期滞留

    无标签子策略的业务快照没有用途，保留只会让对比范围越来越散。
    """
    biz_ids = list(biz_ids)
    if not biz_ids:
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
    new_targets = build_tag_targets(policy.bk_biz_id, policy.targets, domains)
    if not force and new_targets == policy.targets:
        return False

    latest_update_at = MonitorPolicy.objects.filter(id=policy_id).values_list("update_at", flat=True).first()
    if latest_update_at and latest_update_at != policy.update_at:
        logger.info("[tag_policy] policy %s changed during sync, skip this round", policy_id)
        return False

    policy.targets = new_targets
    policy.save()
    logger.info("[tag_policy] policy %s synced, matched clusters: %s", policy.id, len(domains))
    return True
