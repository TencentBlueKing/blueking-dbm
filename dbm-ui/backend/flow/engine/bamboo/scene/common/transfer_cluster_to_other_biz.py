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

import copy
import logging
from collections import OrderedDict, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set, Union

from django.utils.translation import gettext as _

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import ConfType, FormatType, LevelName
from backend.components.mysql_priv_manager.client import DBPrivManagerApi
from backend.configuration.constants import DBType
from backend.configuration.models import DBAdministrator
from backend.db_meta.enums import ClusterEntryType, ClusterType
from backend.db_meta.enums.extra_process_type import ExtraProcessType
from backend.db_meta.models import AppCache, Cluster, ClusterEntry, DBModule, ExtraProcessInstance
from backend.db_services.cmdb.constants import MAX_DB_MODULE_LIMIT
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.clone_module_config import (
    add_clone_cluster_spider_config_act,
    add_clone_cluster_storage_config_act,
)
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import ALLDEPARTS
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.subflow import (
    standardize_mysql_cluster_by_cluster_subflow,
)
from backend.flow.plugins.components.collections.common.clone_priv_rules_to_other_biz import (
    ClonePrivRulesToOtherComponent,
)
from backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz import (
    CloneDBModuleToOtherBizComponent,
    TransferClusterMetaToOtherBizComponent,
    TransferPartitionConfigToOtherBizComponent,
    UpdateClusterDnsBelongAppComponent,
)
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket

logger = logging.getLogger("flow")

SUPPORTED_TRANSFER_CLUSTER_TYPES = {
    ClusterType.TenDBHA.value,
    ClusterType.TenDBSingle.value,
    ClusterType.TenDBCluster.value,
}

AUTHORIZE_TICKET_TYPES = [
    TicketType.MYSQL_AUTHORIZE_RULES.value,
    TicketType.MYSQL_EXCEL_AUTHORIZE_RULES.value,
    TicketType.TENDBCLUSTER_AUTHORIZE_RULES.value,
    TicketType.TENDBCLUSTER_EXCEL_AUTHORIZE_RULES.value,
]

DEFAULT_MODULE_ALIAS = "game"


def validate_transfer_dba_permission(
    user: Any,
    bk_biz_id: int,
    target_biz_id: int,
    cluster_types: Optional[Iterable[str]] = None,
) -> None:
    """校验操作人必须同时具备源业务和目标业务对应 db_type 的 DBA 权限（superuser 放行）。"""
    if user is None or (hasattr(user, "is_authenticated") and not user.is_authenticated):
        raise PermissionError(_("仅 DBA 可执行集群跨业务迁移操作"))

    if getattr(user, "is_superuser", False):
        return

    username = getattr(user, "username", str(user))
    db_types = {ClusterType.cluster_type_to_db_type(ct) for ct in (cluster_types or [])} or {DBType.MySQL.value}

    for db_type in sorted(db_types):
        src_admins = DBAdministrator.get_biz_db_type_admins(bk_biz_id, db_type)
        if username not in src_admins:
            raise PermissionError(_("用户 {} 不是源业务 {}({}) 的 DBA，无权执行集群跨业务迁移").format(username, bk_biz_id, db_type))
        tgt_admins = DBAdministrator.get_biz_db_type_admins(target_biz_id, db_type)
        if username not in tgt_admins:
            raise PermissionError(_("用户 {} 不是目标业务 {}({}) 的 DBA，无权执行集群跨业务迁移").format(username, target_biz_id, db_type))


def find_other_relation_domains(immute_domains: List[str]) -> List[str]:
    """检查待迁移集群所在主机上是否混布了未包含在本次迁移列表中的其他集群。"""
    qs_cluster = Cluster.objects.filter(immute_domain__in=immute_domains)
    fetch_cluster_ids: Set[int] = set()
    for c in qs_cluster.all():
        for s in c.storageinstance_set.all():
            fetch_cluster_ids |= set(s.machine.storageinstance_set.values_list("cluster", flat=True))
        for p in c.proxyinstance_set.all():
            fetch_cluster_ids |= set(p.machine.proxyinstance_set.values_list("cluster", flat=True))

    input_cluster_ids = set(qs_cluster.values_list("id", flat=True))
    missing_cluster_ids = fetch_cluster_ids - input_cluster_ids
    if not missing_cluster_ids:
        return []
    return list(Cluster.objects.filter(id__in=missing_cluster_ids).values_list("immute_domain", flat=True))


def _get_module_deploy_info(bk_biz_id: int, db_module_id: int, cluster_type: str) -> Dict[str, Any]:
    """从 DBConfig 获取模块 deploy_info（charset / db_version / spider_version）。"""
    # 同步预检/校验阶段使用较短超时快速失败，避免多模块串行放大触发网关超时
    resp = DBConfigApi.query_conf_item(
        {
            "bk_biz_id": str(bk_biz_id),
            "level_name": LevelName.MODULE,
            "level_value": str(db_module_id),
            "conf_file": "deploy_info",
            "conf_type": ConfType.DEPLOY.value,
            "namespace": cluster_type,
            "format": FormatType.MAP,
        },
        timeout=10,
    )
    content = (resp or {}).get("content") or {}
    if not content.get("charset") or not content.get("db_version"):
        raise ValueError(
            _("业务 {} 模块 {}({}) 缺少完整的 deploy_info 配置（charset/db_version）").format(bk_biz_id, db_module_id, cluster_type)
        )
    if cluster_type == ClusterType.TenDBCluster.value and not content.get("spider_version"):
        raise ValueError(_("业务 {} TenDBCluster 模块 {} 缺少 spider_version 配置").format(bk_biz_id, db_module_id))
    return content


def _suggest_non_conflict_module_name(
    base_name: str,
    existing_names: Set[str],
    max_len: int = MAX_DB_MODULE_LIMIT,
) -> str:
    """当目标业务存在同名模块时，生成不冲突且不超长的建议模块名。"""
    suffix = "_mig"
    idx = 1
    while True:
        cur_suffix = suffix if idx == 1 else f"{suffix}_{idx}"
        candidate = f"{base_name[: max_len - len(cur_suffix)]}{cur_suffix}"
        if candidate not in existing_names:
            return candidate
        idx += 1


def _priv_group_for_cluster_type(cluster_type: str) -> str:
    """将集群类型归一化为 db-priv 账号表分组键（tendbha/tendbsingle 共用 mysql）。"""
    if cluster_type == ClusterType.TenDBCluster.value:
        return ClusterType.TenDBCluster.value
    return DBType.MySQL.value


def _clone_api_cluster_type_for_priv_group(priv_group: str) -> str:
    """db-priv clone_account_rule 仅接受 tendbha/tendbsingle/tendbcluster，不接受 mysql。"""
    if priv_group == ClusterType.TenDBCluster.value:
        return ClusterType.TenDBCluster.value
    return ClusterType.TenDBHA.value


def _extract_ticket_authorize_rules(details: Dict[str, Any]) -> List[Dict[str, Any]]:
    """兼容 DBM 各类授权单据 details 结构，统一抽出包含 user / cluster_ids / target_instances 的规则列表。"""
    if not isinstance(details, dict):
        return []
    rules: List[Dict[str, Any]] = []
    if isinstance(details.get("rules_set"), list):
        rules.extend(r for r in details["rules_set"] if isinstance(r, dict))
    if isinstance(details.get("authorize_data"), dict):
        rules.append(details["authorize_data"])
    if isinstance(details.get("authorize_data_list"), list):
        rules.extend(r for r in details["authorize_data_list"] if isinstance(r, dict))
    if isinstance(details.get("authorize_plugin_infos"), list):
        rules.extend(r for r in details["authorize_plugin_infos"] if isinstance(r, dict))
    return rules


def _get_biz_priv_accounts(bk_biz_id: int, priv_cluster_type: str) -> Set[str]:
    """查询业务在 db-priv 下指定权限组（mysql / tendbcluster）现存的账号名集合。"""
    resp = DBPrivManagerApi.get_account(
        params={
            "bk_biz_id": bk_biz_id,
            "cluster_type": priv_cluster_type,
            "limit": 10000,
            "offset": 0,
        },
        timeout=10,
    )
    results = (resp or {}).get("results") or []
    return {item["user"] for item in results if isinstance(item, dict) and item.get("user")}


def _scan_cluster_priv_accounts(
    source_biz_id: int,
    target_biz_id: int,
    clusters: List[Cluster],
    clone_priv_users: Optional[Union[List[str], Dict[str, List[str]]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    计算各权限组（mysql / tendbcluster）待克隆账号：
    - 若显式传入 clone_priv_users（非 None），跳过历史授权单据扫描，直接使用指定账号；
      支持 list[str]（应用于本次涉及的权限组）或 dict[str, list[str]]（按 mysql/tendbcluster 隔离）；
    - 否则通过源业务历史授权单据扫描待迁集群曾使用过的账号；
    最终均与源业务现存账号取交集，再扣除目标业务已存在账号。
    """
    group_cluster_ids: Dict[str, Set[int]] = defaultdict(set)
    group_domains: Dict[str, Set[str]] = defaultdict(set)
    for cluster in clusters:
        pg = _priv_group_for_cluster_type(cluster.cluster_type)
        group_cluster_ids[pg].add(cluster.id)
        group_domains[pg].add(cluster.immute_domain)

    if clone_priv_users is not None:
        source_mode = "manual"
        scanned_by_group: Dict[str, Set[str]] = {pg: set() for pg in group_cluster_ids}
        if isinstance(clone_priv_users, dict):
            for raw_key, users in clone_priv_users.items():
                norm_pg = (
                    ClusterType.TenDBCluster.value if raw_key == ClusterType.TenDBCluster.value else DBType.MySQL.value
                )
                if norm_pg in scanned_by_group and isinstance(users, list):
                    scanned_by_group[norm_pg].update(u.strip() for u in users if isinstance(u, str) and u.strip())
        else:
            specified = {u.strip() for u in clone_priv_users if isinstance(u, str) and u.strip()}
            for pg in scanned_by_group:
                scanned_by_group[pg] = set(specified)
    else:
        source_mode = "ticket_scan"
        scanned_by_group = {pg: set() for pg in group_cluster_ids}
        tickets = (
            Ticket.objects.filter(
                bk_biz_id=source_biz_id,
                ticket_type__in=AUTHORIZE_TICKET_TYPES,
            )
            .values_list("ticket_type", "details")
            .iterator(chunk_size=500)
        )

        for ticket_type, details in tickets:
            is_spider_ticket = ticket_type in {
                TicketType.TENDBCLUSTER_AUTHORIZE_RULES.value,
                TicketType.TENDBCLUSTER_EXCEL_AUTHORIZE_RULES.value,
            }
            pg = ClusterType.TenDBCluster.value if is_spider_ticket else DBType.MySQL.value
            if pg not in scanned_by_group:
                continue
            target_ids = group_cluster_ids[pg]
            target_doms = group_domains[pg]
            for rule in _extract_ticket_authorize_rules(details):
                user = rule.get("user")
                if not user:
                    continue
                rule_cids = set(rule.get("cluster_ids") or [])
                rule_domains = set(rule.get("target_instances") or [])
                if (rule_cids & target_ids) or (rule_domains & target_doms):
                    scanned_by_group[pg].add(user)

    priv_plan: Dict[str, Dict[str, Any]] = {}
    for pg in sorted(group_cluster_ids.keys()):
        scanned = scanned_by_group[pg]
        if not scanned:
            priv_plan[pg] = {
                "cluster_type": pg,
                "source": source_mode,
                "scanned_users": [],
                "to_clone": [],
                "skipped_conflicts": [],
                "missing_in_source": [],
            }
            continue
        source_accounts = _get_biz_priv_accounts(source_biz_id, pg)
        target_accounts = _get_biz_priv_accounts(target_biz_id, pg)
        valid_in_source = scanned & source_accounts
        to_clone = sorted(valid_in_source - target_accounts)
        skipped_conflicts = sorted(valid_in_source & target_accounts)
        missing_in_source = sorted(scanned - source_accounts)
        priv_plan[pg] = {
            "cluster_type": pg,
            "source": source_mode,
            "scanned_users": sorted(scanned),
            "to_clone": to_clone,
            "skipped_conflicts": skipped_conflicts,
            "missing_in_source": missing_in_source,
        }
    return priv_plan


def _dedup_preserve_order(items: Iterable[str]) -> List[str]:
    """按原始顺序去重。"""
    return list(OrderedDict.fromkeys(items))


def _check_deploy_info_match(
    src_info: Dict[str, Any],
    tgt_info: Dict[str, Any],
    cluster_type: str,
    src_module_id: int,
    tgt_module_id: int,
) -> None:
    """校验源模块与目标模块的字符集、数据库版本及 TenDBCluster 的 Spider 版本是否完全一致。"""
    if src_info.get("charset") != tgt_info.get("charset") or src_info.get("db_version") != tgt_info.get("db_version"):
        raise ValueError(
            _("源模块 {}({}/{}) 与目标模块 {}({}/{}) 的版本或字符集不一致").format(
                src_module_id,
                src_info.get("db_version"),
                src_info.get("charset"),
                tgt_module_id,
                tgt_info.get("db_version"),
                tgt_info.get("charset"),
            )
        )
    if cluster_type == ClusterType.TenDBCluster.value and src_info.get("spider_version") != tgt_info.get(
        "spider_version"
    ):
        raise ValueError(
            _("源模块 {}({}) 与目标模块 {}({}) 的 Spider 版本不一致").format(
                src_module_id,
                src_info.get("spider_version"),
                tgt_module_id,
                tgt_info.get("spider_version"),
            )
        )


def _validate_and_load_clusters(bk_biz_id: int, domains: List[str]) -> Dict[str, Cluster]:
    """批量加载并强校验待迁移域名：非空、均存在、全部属于源业务且为支持的集群类型。"""
    if not domains:
        raise ValueError(_("待迁移集群列表不能为空"))

    found_clusters = list(Cluster.objects.filter(immute_domain__in=domains))
    domain_to_cluster = {c.immute_domain: c for c in found_clusters}

    not_found = [d for d in domains if d not in domain_to_cluster]
    if not_found:
        raise ValueError(_("以下集群域名不存在: {}").format(", ".join(not_found)))

    wrong_biz = [f"{c.immute_domain}(biz={c.bk_biz_id})" for c in found_clusters if c.bk_biz_id != bk_biz_id]
    if wrong_biz:
        raise ValueError(_("以下集群不属于源业务 {}: {}").format(bk_biz_id, ", ".join(wrong_biz)))

    unsupported = [
        f"{c.immute_domain}({c.cluster_type})"
        for c in found_clusters
        if c.cluster_type not in SUPPORTED_TRANSFER_CLUSTER_TYPES
    ]
    if unsupported:
        raise ValueError(_("以下集群类型暂不支持跨业务迁移: {}").format(", ".join(unsupported)))

    return domain_to_cluster


def _append_existing_module_groups(
    bk_biz_id: int,
    target_biz_id: int,
    tgt_mod: DBModule,
    clusters: List[Cluster],
    source_modules: Dict[int, DBModule],
    entries_by_cluster: Dict[int, List[str]],
    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]],
    get_deploy_info,
    plan_groups: List[Dict[str, Any]],
) -> None:
    """按 (bk_cloud_id, cluster_type, db_module_id) 分桶校验 deploy_info 并追加到已有目标模块的分组列表。"""
    tgt_deploy_info = get_deploy_info(target_biz_id, tgt_mod.db_module_id, tgt_mod.cluster_type)
    sub_buckets: Dict[tuple, List[Cluster]] = defaultdict(list)
    for c in clusters:
        sub_buckets[(c.bk_cloud_id, c.cluster_type, c.db_module_id)].append(c)
    for (bk_cloud_id, ctype, src_mod_id), bucket_clusters in sub_buckets.items():
        src_deploy_info = get_deploy_info(bk_biz_id, src_mod_id, ctype)
        _check_deploy_info_match(src_deploy_info, tgt_deploy_info, ctype, src_mod_id, tgt_mod.db_module_id)
        plan_groups.append(
            _build_group_record(
                bk_cloud_id=bk_cloud_id,
                cluster_type=ctype,
                source_module=source_modules.get(src_mod_id),
                source_module_id=src_mod_id,
                source_deploy_info=src_deploy_info,
                target_action="existing",
                target_module_id=tgt_mod.db_module_id,
                target_module_name=tgt_mod.db_module_name,
                target_alias_name=tgt_mod.alias_name,
                bucket_clusters=bucket_clusters,
                entries_by_cluster=entries_by_cluster,
                dumpers_by_cluster=dumpers_by_cluster,
            )
        )


def _plan_custom_groups(
    bk_biz_id: int,
    target_biz_id: int,
    transfer_groups: List[Dict[str, Any]],
    domain_to_cluster: Dict[str, Cluster],
    source_modules: Dict[int, DBModule],
    target_existing_modules_by_key: Dict[tuple, DBModule],
    entries_by_cluster: Dict[int, List[str]],
    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]],
    get_deploy_info,
):
    """自定义分组模式（transfer_groups）：逐组校验目标已有模块或新建模块并生成执行分组。"""
    plan_groups: List[Dict[str, Any]] = []
    submit_groups: List[Dict[str, Any]] = []
    requested_new_modules: Dict[tuple, int] = {}

    for idx, grp in enumerate(transfer_groups):
        grp_domains = _dedup_preserve_order(grp.get("cluster_domain_list") or [])
        grp_clusters = [domain_to_cluster[d] for d in grp_domains]
        t_mod_id = grp.get("target_module_id")
        t_mod_name = (grp.get("target_module_name") or "").strip()
        t_alias_name = (grp.get("target_alias_name") or "").strip()

        if bool(t_mod_id) == bool(t_mod_name):
            raise ValueError(_("transfer_groups[{}] 的 target_module_id 与 target_module_name 必须且只能传其一").format(idx))

        if t_mod_id:
            tgt_mod = DBModule.objects.filter(db_module_id=t_mod_id, bk_biz_id=target_biz_id).first()
            if not tgt_mod:
                raise ValueError(_("目标业务 {} 不存在模块 {}").format(target_biz_id, t_mod_id))
            grp_ctypes = {c.cluster_type for c in grp_clusters}
            if grp_ctypes != {tgt_mod.cluster_type}:
                raise ValueError(
                    _("transfer_groups[{}] 的集群类型 {} 与目标模块 {}({}) 不一致").format(
                        idx, sorted(grp_ctypes), tgt_mod.db_module_name, tgt_mod.cluster_type
                    )
                )
            _append_existing_module_groups(
                bk_biz_id,
                target_biz_id,
                tgt_mod,
                grp_clusters,
                source_modules,
                entries_by_cluster,
                dumpers_by_cluster,
                get_deploy_info,
                plan_groups,
            )
            submit_groups.append({"cluster_domain_list": grp_domains, "target_module_id": tgt_mod.db_module_id})
        else:
            grp_ctypes = {c.cluster_type for c in grp_clusters}
            grp_src_mods = {c.db_module_id for c in grp_clusters}
            if len(grp_ctypes) != 1 or len(grp_src_mods) != 1:
                raise ValueError(
                    _("transfer_groups[{}] 指定新建模块 '{}' 时，组内集群必须来自同一个源模块和集群类型，请拆分为多个分组").format(idx, t_mod_name)
                )
            ctype = next(iter(grp_ctypes))
            src_mod_id = next(iter(grp_src_mods))
            if len(t_mod_name) > MAX_DB_MODULE_LIMIT:
                raise ValueError(_("目标模块名 '{}' 长度不能超过 {} 字符").format(t_mod_name, MAX_DB_MODULE_LIMIT))
            if (ctype, t_mod_name) in target_existing_modules_by_key:
                exist_mod = target_existing_modules_by_key[(ctype, t_mod_name)]
                raise ValueError(
                    _("目标业务 {} 下已存在同类型同名模块 {}({})，请更换 target_module_name 或改用 target_module_id").format(
                        target_biz_id, t_mod_name, exist_mod.db_module_id
                    )
                )
            if (ctype, t_mod_name) in requested_new_modules and requested_new_modules[
                (ctype, t_mod_name)
            ] != src_mod_id:
                raise ValueError(_("同一新建目标模块 '{}' 不能同时关联多个不同源模块").format(t_mod_name))
            requested_new_modules[(ctype, t_mod_name)] = src_mod_id

            src_mod = source_modules.get(src_mod_id)
            src_deploy_info = get_deploy_info(bk_biz_id, src_mod_id, ctype)
            resolved_alias = t_alias_name or (
                src_mod.alias_name if src_mod and src_mod.alias_name else DEFAULT_MODULE_ALIAS
            )

            cloud_buckets: Dict[int, List[Cluster]] = defaultdict(list)
            for c in grp_clusters:
                cloud_buckets[c.bk_cloud_id].append(c)
            for bk_cloud_id, bucket_clusters in cloud_buckets.items():
                plan_groups.append(
                    _build_group_record(
                        bk_cloud_id=bk_cloud_id,
                        cluster_type=ctype,
                        source_module=src_mod,
                        source_module_id=src_mod_id,
                        source_deploy_info=src_deploy_info,
                        target_action="create",
                        target_module_id=None,
                        target_module_name=t_mod_name,
                        target_alias_name=resolved_alias,
                        bucket_clusters=bucket_clusters,
                        entries_by_cluster=entries_by_cluster,
                        dumpers_by_cluster=dumpers_by_cluster,
                    )
                )
            submit_groups.append(
                {
                    "cluster_domain_list": grp_domains,
                    "target_module_name": t_mod_name,
                    "target_alias_name": resolved_alias,
                }
            )
    return plan_groups, submit_groups


def _plan_manual_module(
    bk_biz_id: int,
    target_biz_id: int,
    db_module_id: int,
    all_domains: List[str],
    clusters: List[Cluster],
    source_modules: Dict[int, DBModule],
    entries_by_cluster: Dict[int, List[str]],
    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]],
    get_deploy_info,
):
    """单一手动目标模块模式（兼容老调用）：校验类型/版本/字符集一致后按源模块分桶。"""
    tgt_mod = DBModule.objects.filter(db_module_id=db_module_id, bk_biz_id=target_biz_id).first()
    if not tgt_mod:
        raise ValueError(_("目标业务 {} 的 db 模块 {} 不存在").format(target_biz_id, db_module_id))

    uniq_ctypes = {c.cluster_type for c in clusters}
    if len(uniq_ctypes) != 1 or next(iter(uniq_ctypes)) != tgt_mod.cluster_type:
        raise ValueError(_("手动指定单一目标模块时，待迁移集群必须与目标模块({})类型一致").format(tgt_mod.cluster_type))

    plan_groups: List[Dict[str, Any]] = []
    _append_existing_module_groups(
        bk_biz_id,
        target_biz_id,
        tgt_mod,
        clusters,
        source_modules,
        entries_by_cluster,
        dumpers_by_cluster,
        get_deploy_info,
        plan_groups,
    )
    submit_groups = [{"cluster_domain_list": all_domains, "target_module_id": tgt_mod.db_module_id}]
    return plan_groups, submit_groups


def _plan_auto_clone_module(
    bk_biz_id: int,
    target_biz_id: int,
    clusters: List[Cluster],
    source_modules: Dict[int, DBModule],
    target_existing_modules_by_key: Dict[tuple, DBModule],
    target_existing_names_by_type: Dict[str, Set[str]],
    entries_by_cluster: Dict[int, List[str]],
    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]],
    get_deploy_info,
    blockers: List[str],
):
    """自动克隆模块模式：按源模块分组规划新建模块，若目标业务存在同名模块则记入 blockers 并给出建议名。"""
    plan_groups: List[Dict[str, Any]] = []
    submit_groups: List[Dict[str, Any]] = []
    sub_buckets: Dict[tuple, List[Cluster]] = defaultdict(list)
    for c in clusters:
        sub_buckets[(c.bk_cloud_id, c.cluster_type, c.db_module_id)].append(c)

    suggested_names_by_src: Dict[tuple, Dict[str, Any]] = {}
    reserved_names_by_type: Dict[str, Set[str]] = defaultdict(
        set, {k: set(v) for k, v in target_existing_names_by_type.items()}
    )

    for (bk_cloud_id, ctype, src_mod_id), bucket_clusters in sub_buckets.items():
        src_mod = source_modules.get(src_mod_id)
        src_name = src_mod.db_module_name if src_mod else f"module_{src_mod_id}"
        src_alias = src_mod.alias_name if src_mod and src_mod.alias_name else DEFAULT_MODULE_ALIAS
        src_deploy_info = get_deploy_info(bk_biz_id, src_mod_id, ctype)

        src_key = (ctype, src_mod_id)
        if src_key not in suggested_names_by_src:
            existing_mod = target_existing_modules_by_key.get((ctype, src_name))
            if existing_mod or len(src_name) > MAX_DB_MODULE_LIMIT:
                suggested = _suggest_non_conflict_module_name(src_name, reserved_names_by_type[ctype])
                reserved_names_by_type[ctype].add(suggested)
                if existing_mod:
                    blockers.append(
                        _(
                            "自动克隆模块冲突: 目标业务 {} 已存在同类型同名模块 {}({})，"
                            "请通过 transfer_groups 显式指定 target_module_id={} 或新模块名（建议 {}）"
                        ).format(
                            target_biz_id, src_name, existing_mod.db_module_id, existing_mod.db_module_id, suggested
                        )
                    )
                else:
                    blockers.append(
                        _("源模块名 '{}' 超过长度限制 {}，请通过 transfer_groups 指定新模块名（建议 {}）").format(
                            src_name, MAX_DB_MODULE_LIMIT, suggested
                        )
                    )
                suggested_names_by_src[src_key] = {
                    "conflict": True,
                    "existing_target_module_id": existing_mod.db_module_id if existing_mod else None,
                    "target_module_name": src_name,
                    "suggested_module_name": suggested,
                    "target_alias_name": src_alias,
                    "domains": [],
                }
            else:
                reserved_names_by_type[ctype].add(src_name)
                suggested_names_by_src[src_key] = {
                    "conflict": False,
                    "existing_target_module_id": None,
                    "target_module_name": src_name,
                    "suggested_module_name": src_name,
                    "target_alias_name": src_alias,
                    "domains": [],
                }

        meta = suggested_names_by_src[src_key]
        meta["domains"].extend([c.immute_domain for c in bucket_clusters])
        group_rec = _build_group_record(
            bk_cloud_id=bk_cloud_id,
            cluster_type=ctype,
            source_module=src_mod,
            source_module_id=src_mod_id,
            source_deploy_info=src_deploy_info,
            target_action="conflict" if meta["conflict"] else "create",
            target_module_id=meta["existing_target_module_id"] if meta["conflict"] else None,
            target_module_name=meta["target_module_name"],
            target_alias_name=meta["target_alias_name"],
            bucket_clusters=bucket_clusters,
            entries_by_cluster=entries_by_cluster,
            dumpers_by_cluster=dumpers_by_cluster,
        )
        if meta["conflict"]:
            group_rec["target_module"]["suggested_module_name"] = meta["suggested_module_name"]
        plan_groups.append(group_rec)

    for meta in suggested_names_by_src.values():
        submit_groups.append(
            {
                "cluster_domain_list": _dedup_preserve_order(meta["domains"]),
                "target_module_name": meta["suggested_module_name"],
                "target_alias_name": meta["target_alias_name"],
            }
        )
    return plan_groups, submit_groups


def _collect_input_domains(
    cluster_domain_list: Optional[List[str]],
    db_module_id: Optional[int],
    transfer_groups: Optional[List[Dict[str, Any]]],
) -> List[str]:
    """校验传参模式互斥性（cluster_domain_list 与 transfer_groups 二选一），并提取去重后的待迁域名列表。"""
    has_domain_list = bool(cluster_domain_list)
    has_transfer_groups = bool(transfer_groups)
    if has_domain_list == has_transfer_groups:
        raise ValueError(_("cluster_domain_list 与 transfer_groups 必须且只能传其一"))
    if has_transfer_groups and db_module_id is not None:
        raise ValueError(_("传入 transfer_groups 时不允许同时指定全局 db_module_id"))
    if not has_transfer_groups:
        return _dedup_preserve_order(cluster_domain_list or [])

    all_domains: List[str] = []
    seen_domains: Set[str] = set()
    dup_domains: List[str] = []
    for idx, grp in enumerate(transfer_groups):
        grp_domains = _dedup_preserve_order(grp.get("cluster_domain_list") or [])
        if not grp_domains:
            raise ValueError(_("transfer_groups[{}] 的 cluster_domain_list 不能为空").format(idx))
        for d in grp_domains:
            if d in seen_domains:
                dup_domains.append(d)
            seen_domains.add(d)
            all_domains.append(d)
    if dup_domains:
        raise ValueError(_("transfer_groups 中存在重复集群域名: {}").format(", ".join(_dedup_preserve_order(dup_domains))))
    return all_domains


def _preload_transfer_context(target_biz_id: int, clusters: List[Cluster]):
    """批量预加载源模块、目标业务已有模块、DNS/CLBDNS 入口与关联 tbinlogdumper，减少循环查询。"""
    source_module_ids = {c.db_module_id for c in clusters}
    source_modules = {m.db_module_id: m for m in DBModule.objects.filter(db_module_id__in=source_module_ids)}

    target_existing_modules_by_key: Dict[tuple, DBModule] = {}
    target_existing_names_by_type: Dict[str, Set[str]] = defaultdict(set)
    for m in DBModule.objects.filter(bk_biz_id=target_biz_id):
        target_existing_modules_by_key[(m.cluster_type, m.db_module_name)] = m
        target_existing_names_by_type[m.cluster_type].add(m.db_module_name)

    cluster_ids = [c.id for c in clusters]
    entries_by_cluster: Dict[int, List[str]] = defaultdict(list)
    for entry in ClusterEntry.objects.filter(
        cluster_id__in=cluster_ids,
        cluster_entry_type__in=[ClusterEntryType.DNS.value, ClusterEntryType.CLBDNS.value],
    ):
        entries_by_cluster[entry.cluster_id].append(entry.entry)

    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for dumper in ExtraProcessInstance.objects.filter(
        cluster_id__in=cluster_ids,
        proc_type=ExtraProcessType.TBINLOGDUMPER.value,
    ):
        dumpers_by_cluster[dumper.cluster_id].append(
            {
                "id": dumper.id,
                "ip": dumper.ip,
                "listen_port": dumper.listen_port,
                "dumper_id": (dumper.extra_config or {}).get("dumper_id", ""),
                "add_type": (dumper.extra_config or {}).get("add_type", ""),
            }
        )
    return (
        source_modules,
        target_existing_modules_by_key,
        target_existing_names_by_type,
        entries_by_cluster,
        dumpers_by_cluster,
    )


def build_transfer_plan(
    bk_biz_id: int,
    target_biz_id: int,
    cluster_domain_list: Optional[List[str]] = None,
    db_module_id: Optional[int] = None,
    transfer_groups: Optional[List[Dict[str, Any]]] = None,
    need_clone_priv_rules: bool = False,
    clone_priv_users: Optional[Union[List[str], Dict[str, List[str]]]] = None,
    strict: bool = False,
) -> Dict[str, Any]:
    """
    构建并校验集群跨业务迁移计划（只读，供 Plan 预检接口、提单校验与 Flow 编排共同复用）。

    strict=False: 允许返回带 blockers + can_submit=False 的完整计划（如 tbinlogdumper / 自动模式重名冲突）。
    strict=True: 遇到任何 blocker 立即抛 ValueError 拦截。
    """
    if target_biz_id == bk_biz_id:
        raise ValueError(_("目标业务不能与源业务相同"))

    # 1. 校验输入域名、加载集群及检查同机混布遗漏
    all_domains = _collect_input_domains(cluster_domain_list, db_module_id, transfer_groups)
    domain_to_cluster = _validate_and_load_clusters(bk_biz_id, all_domains)
    clusters = [domain_to_cluster[d] for d in all_domains]

    other_domains = find_other_relation_domains(all_domains)
    if other_domains:
        raise ValueError(_("以下域名与待迁集群存在同机混布关联，请一并迁移或先拆分: {}").format(", ".join(other_domains)))

    blockers: List[str] = []

    # 2. 校验目标业务 AppCache 信息（分区配置 v2 迁移必填）
    target_app = AppCache.objects.filter(bk_biz_id=target_biz_id).first()
    target_app_abbr = getattr(target_app, "db_app_abbr", "") or ""
    target_biz_name = getattr(target_app, "bk_biz_name", "") or ""
    if not target_app_abbr or not target_biz_name:
        blockers.append(_("目标业务 {} 在 AppCache 中缺少 db_app_abbr 或 bk_biz_name，无法执行分区配置迁移").format(target_biz_id))

    # 3. 预加载模块、DNS/CLBDNS 与 tbinlogdumper 上下文
    (
        source_modules,
        target_existing_modules_by_key,
        target_existing_names_by_type,
        entries_by_cluster,
        dumpers_by_cluster,
    ) = _preload_transfer_context(target_biz_id, clusters)

    deploy_info_cache: Dict[tuple, Dict[str, Any]] = {}

    def get_deploy_info(biz_id: int, mod_id: int, ctype: str) -> Dict[str, Any]:
        key = (biz_id, mod_id, ctype)
        if key not in deploy_info_cache:
            deploy_info_cache[key] = _get_module_deploy_info(biz_id, mod_id, ctype)
        return deploy_info_cache[key]

    # 4. 按传参模式构建迁移分组与目标模块映射
    if transfer_groups:
        mode = "custom_groups"
        plan_groups, submit_groups = _plan_custom_groups(
            bk_biz_id,
            target_biz_id,
            transfer_groups,
            domain_to_cluster,
            source_modules,
            target_existing_modules_by_key,
            entries_by_cluster,
            dumpers_by_cluster,
            get_deploy_info,
        )
    elif db_module_id is not None:
        mode = "manual_module"
        plan_groups, submit_groups = _plan_manual_module(
            bk_biz_id,
            target_biz_id,
            db_module_id,
            all_domains,
            clusters,
            source_modules,
            entries_by_cluster,
            dumpers_by_cluster,
            get_deploy_info,
        )
    else:
        mode = "auto_clone_module"
        plan_groups, submit_groups = _plan_auto_clone_module(
            bk_biz_id,
            target_biz_id,
            clusters,
            source_modules,
            target_existing_modules_by_key,
            target_existing_names_by_type,
            entries_by_cluster,
            dumpers_by_cluster,
            get_deploy_info,
            blockers,
        )

    # 5. 汇总同机跨模块混布冲突与 tbinlogdumper 阻断项
    blockers.extend(_find_cross_module_shared_machines(clusters, plan_groups))
    for grp in plan_groups:
        if grp["dumpers"]:
            dumper_ids = [d["id"] for d in grp["dumpers"]]
            blockers.append(
                _("分组({})存在关联 tbinlogdumper(ids={})，请先下架或处理 dumper 后再迁移").format(
                    ", ".join(grp["cluster_domain_list"]), dumper_ids
                )
            )

    if strict and blockers:
        raise ValueError("; ".join(blockers))

    # 6. 权限账号计算（仅 need_clone_priv_rules=True 时；若已指定 clone_priv_users 则跳过单据扫描）
    priv_clone_plan: Dict[str, Any] = {}
    if need_clone_priv_rules:
        priv_clone_plan = _scan_cluster_priv_accounts(
            bk_biz_id, target_biz_id, clusters, clone_priv_users=clone_priv_users
        )

    submit_payload: Dict[str, Any] = {
        "bk_biz_id": bk_biz_id,
        "target_biz_id": target_biz_id,
        "need_clone_priv_rules": need_clone_priv_rules,
        "transfer_groups": submit_groups,
    }
    if need_clone_priv_rules:
        if len(priv_clone_plan) > 1:
            submit_payload["clone_priv_users"] = {
                pg: list(info.get("to_clone") or []) for pg, info in priv_clone_plan.items()
            }
        else:
            only_info = next(iter(priv_clone_plan.values()), {})
            submit_payload["clone_priv_users"] = list(only_info.get("to_clone") or [])

    plan = {
        "bk_biz_id": bk_biz_id,
        "target_biz_id": target_biz_id,
        "mode": mode,
        "need_clone_priv_rules": need_clone_priv_rules,
        "total_clusters": len(clusters),
        "total_groups": len(plan_groups),
        "can_submit": len(blockers) == 0,
        "blockers": blockers,
        "groups": plan_groups,
        "priv_clone_plan": priv_clone_plan,
        "partition_plan": {
            "enabled": True,
            "target_biz_id": target_biz_id,
            "db_app_abbr": target_app_abbr,
            "bk_biz_name": target_biz_name,
        },
        "submit_payload": submit_payload,
    }
    plan["summary"] = format_transfer_plan_text(plan).splitlines()
    return plan


def _find_cross_module_shared_machines(
    clusters: List[Cluster],
    plan_groups: List[Dict[str, Any]],
) -> List[str]:
    """检测同机混布集群：若源模块不同且迁移到目标业务仍落入不同模块，返回冲突详情用于拦截。"""
    cluster_target_map: Dict[int, tuple] = {}
    cluster_source_map: Dict[int, int] = {}
    for grp in plan_groups:
        tgt = grp["target_module"]
        tgt_key = (tgt["db_module_id"], tgt["db_module_name"])
        src_mod_id = grp["source_module"]["db_module_id"]
        for cid in grp["cluster_ids"]:
            cluster_target_map[cid] = tgt_key
            cluster_source_map[cid] = src_mod_id

    machine_clusters: Dict[int, Set[Cluster]] = defaultdict(set)
    machine_ips: Dict[int, str] = {}
    for c in clusters:
        for s in c.storageinstance_set.select_related("machine").all():
            machine_clusters[s.machine_id].add(c)
            machine_ips[s.machine_id] = s.machine.ip
        for p in c.proxyinstance_set.select_related("machine").all():
            machine_clusters[p.machine_id].add(c)
            machine_ips[p.machine_id] = p.machine.ip

    conflicts: List[str] = []
    for machine_id, m_clusters in machine_clusters.items():
        if len(m_clusters) < 2:
            continue
        src_mods = {cluster_source_map[c.id] for c in m_clusters if c.id in cluster_source_map}
        tgt_mods = {cluster_target_map[c.id] for c in m_clusters if c.id in cluster_target_map}
        if len(src_mods) > 1 and len(tgt_mods) > 1:
            detail = ", ".join(
                f"{c.immute_domain}(src_mod={cluster_source_map[c.id]}->tgt={cluster_target_map[c.id][1]})"
                for c in sorted(m_clusters, key=lambda item: item.immute_domain)
            )
            conflicts.append(_("主机 {} 存在跨模块同机混布且目标模块不一致: {}").format(machine_ips.get(machine_id, machine_id), detail))
    return conflicts


def _build_group_record(
    bk_cloud_id: int,
    cluster_type: str,
    source_module: Optional[DBModule],
    source_module_id: int,
    source_deploy_info: Dict[str, Any],
    target_action: str,
    target_module_id: Optional[int],
    target_module_name: str,
    target_alias_name: str,
    bucket_clusters: List[Cluster],
    entries_by_cluster: Dict[int, List[str]],
    dumpers_by_cluster: Dict[int, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """组装单个并行迁移分组的结构化描述（供 Plan 展示与 Flow 子流编排共用）。"""
    dns_domains: List[str] = []
    group_dumpers: List[Dict[str, Any]] = []
    cluster_items: List[Dict[str, Any]] = []
    for c in bucket_clusters:
        dns_domains.append(c.immute_domain)
        dns_domains.extend(entries_by_cluster.get(c.id, []))
        group_dumpers.extend(dumpers_by_cluster.get(c.id, []))
        cluster_items.append(
            {
                "cluster_id": c.id,
                "immute_domain": c.immute_domain,
                "cluster_type": c.cluster_type,
            }
        )

    return {
        "bk_cloud_id": bk_cloud_id,
        "cluster_type": cluster_type,
        "cluster_ids": [c.id for c in bucket_clusters],
        "cluster_domain_list": [c.immute_domain for c in bucket_clusters],
        "clusters": cluster_items,
        "source_module": {
            "db_module_id": source_module_id,
            "db_module_name": source_module.db_module_name if source_module else "",
            "alias_name": source_module.alias_name if source_module else "",
            "charset": source_deploy_info.get("charset", ""),
            "db_version": source_deploy_info.get("db_version", ""),
            "spider_version": source_deploy_info.get("spider_version", ""),
        },
        "target_module": {
            "action": target_action,
            "db_module_id": target_module_id,
            "db_module_name": target_module_name,
            "alias_name": target_alias_name,
        },
        "dns_domains": _dedup_preserve_order(dns_domains),
        "dumpers": group_dumpers,
    }


def format_transfer_plan_text(plan: Dict[str, Any]) -> str:
    """将结构化迁移计划格式化为易读纯文本。"""
    mode_labels = {
        "auto_clone_module": _("自动克隆模块"),
        "manual_module": _("手动指定单一模块"),
        "custom_groups": _("自定义分组(transfer_groups)"),
    }
    lines = [
        _("迁移计划: 业务 {} -> {} | 模式: {} | 共 {} 个集群, {} 个并行子流分组 | 可提单: {}").format(
            plan["bk_biz_id"],
            plan["target_biz_id"],
            mode_labels.get(plan["mode"], plan["mode"]),
            plan["total_clusters"],
            plan["total_groups"],
            _("是") if plan["can_submit"] else _("否"),
        ),
        "",
    ]

    for idx, grp in enumerate(plan["groups"], start=1):
        src = grp["source_module"]
        tgt = grp["target_module"]
        ver_str = f"{src['db_version']}/{src['charset']}"
        if src.get("spider_version"):
            ver_str += f"/{src['spider_version']}"

        if tgt["action"] == "existing":
            tgt_desc = _("已有模块 {}({})").format(tgt["db_module_name"], tgt["db_module_id"])
        elif tgt["action"] == "conflict":
            tgt_desc = _("[冲突阻断] 目标已存在同名模块 {}({}), 建议改名={}").format(
                tgt["db_module_name"],
                tgt["db_module_id"],
                tgt.get("suggested_module_name", ""),
            )
        else:
            tgt_desc = _("新建 db_module_name={}, alias_name={}").format(tgt["db_module_name"], tgt["alias_name"])

        lines.append(_("[分组 {}] {} | 云区域 {}").format(idx, grp["cluster_type"], grp["bk_cloud_id"]))
        lines.append(_("  模块: {}({}, {}) -> {}").format(src["db_module_name"], src["db_module_id"], ver_str, tgt_desc))
        lines.append(_("  集群({}): {}").format(len(grp["cluster_domain_list"]), ", ".join(grp["cluster_domain_list"])))
        dns_preview = ", ".join(grp["dns_domains"][:6])
        if len(grp["dns_domains"]) > 6:
            dns_preview += _(", ... (共 {} 个)").format(len(grp["dns_domains"]))
        lines.append(f"  DNS/CLBDNS({len(grp['dns_domains'])}): {dns_preview}")
        if grp["dumpers"]:
            d_ids = [d["id"] for d in grp["dumpers"]]
            lines.append(_("  Dumper({}): ids={} [阻断: 存在关联 tbinlogdumper，提单将被拒绝]").format(len(grp["dumpers"]), d_ids))
        else:
            lines.append(_("  Dumper(0): 无"))
        lines.append("")

    if plan.get("need_clone_priv_rules"):
        priv_plan = plan.get("priv_clone_plan") or {}
        is_manual = any(info.get("source") == "manual" for info in priv_plan.values())
        source_label = _("指定账号") if is_manual else _("DBM 授权单据")
        lines.append(_("[权限克隆] 开启 (来源: {} ∩ 源业务账号 - 目标业务已有账号)").format(source_label))
        for pg, info in priv_plan.items():
            if info["to_clone"]:
                clone_desc = _("将克隆 {} 个 {}").format(len(info["to_clone"]), info["to_clone"])
            else:
                clone_desc = _("无需克隆")
            if info["skipped_conflicts"]:
                clone_desc += _(" | 跳过冲突 {} 个 {}").format(len(info["skipped_conflicts"]), info["skipped_conflicts"])
            lines.append(f"  {pg}: {clone_desc}")
    else:
        lines.append(_("[权限克隆] 关闭"))

    part = plan.get("partition_plan") or {}
    lines.append(
        _("[分区规则] 将调用 DBPartitionApi.migrate_biz_v2 同步更新目标业务归属 (db_app_abbr={}, bk_biz_name={})").format(
            part.get("db_app_abbr", ""), part.get("bk_biz_name", "")
        )
    )

    if plan.get("blockers"):
        lines.append("")
        lines.append(_("[阻断项({})]").format(len(plan["blockers"])))
        for b in plan["blockers"]:
            lines.append(f"  - {b}")

    return "\n".join(lines)


class TransferMySQLClusterToOtherBizFlow(object):
    """
    将 MySQL（TenDBHA / TenDBSingle / TenDBCluster）集群转移到其他业务。

    编排顺序：
    1. 按权限组（mysql / tendbcluster）克隆权限规则（可选）；
    2. 在并行子流前统一去重创建所需的新目标模块（DBModule + deploy_info）；
    3. 按模块分组并行执行 SubBuilder：迁移元数据 -> 克隆 DBConfig（含 Spider 层）-> 周边标准化与 CC 迁移 -> 更新 DNS/CLBDNS -> 迁移分区 v2。
    """

    def __init__(self, root_id: str, data: Optional[Dict]) -> None:
        self.root_id = root_id
        self.data = data or {}
        self.bk_biz_id = self.data.get("bk_biz_id")
        self.target_biz_id = self.data.get("target_biz_id")
        self.cluster_domain_list = self.data.get("cluster_domain_list")
        self.dest_db_module_id = self.data.get("db_module_id")
        self.transfer_groups = self.data.get("transfer_groups")
        self.need_clone_priv_rules = bool(self.data.get("need_clone_priv_rules", False))
        self.clone_priv_users = self.data.get("clone_priv_users")
        self.created_by = self.data.get("created_by") or "admin"

    def transfer_to_other_biz_flow(self):
        plan = build_transfer_plan(
            bk_biz_id=self.bk_biz_id,
            target_biz_id=self.target_biz_id,
            cluster_domain_list=self.cluster_domain_list,
            db_module_id=self.dest_db_module_id,
            transfer_groups=self.transfer_groups,
            need_clone_priv_rules=self.need_clone_priv_rules,
            clone_priv_users=self.clone_priv_users,
            strict=True,
        )

        p = Builder(root_id=self.root_id, data=self.data)

        # 1. 按权限组（mysql / tendbcluster）克隆权限规则
        if self.need_clone_priv_rules:
            for pg, priv_info in (plan.get("priv_clone_plan") or {}).items():
                if not priv_info.get("to_clone"):
                    continue
                p.add_act(
                    act_name=_("clone {} 权限规则").format(pg),
                    act_component_code=ClonePrivRulesToOtherComponent.code,
                    kwargs={
                        "source_biz": self.bk_biz_id,
                        "target_biz_id": self.target_biz_id,
                        "cluster_type": _clone_api_cluster_type_for_priv_group(pg),
                        "users": priv_info["to_clone"],
                    },
                )

        # 2. 在并行子流之前统一克隆需要新建的目标模块（按 cluster_type + target_module_name 去重，避免跨云区域并行竞态）
        created_module_keys: Set[tuple] = set()
        for grp in plan["groups"]:
            tgt = grp["target_module"]
            if tgt["action"] != "create":
                continue
            dedup_key = (grp["cluster_type"], tgt["db_module_name"])
            if dedup_key in created_module_keys:
                continue
            created_module_keys.add(dedup_key)
            target_module_key = f"target_module_{grp['cluster_type']}_{tgt['db_module_name']}"
            p.add_act(
                act_name=_("目标业务新建模块 {}").format(tgt["db_module_name"]),
                act_component_code=CloneDBModuleToOtherBizComponent.code,
                kwargs={
                    "source_biz_id": self.bk_biz_id,
                    "target_biz_id": self.target_biz_id,
                    "source_db_module_id": grp["source_module"]["db_module_id"],
                    "cluster_type": grp["cluster_type"],
                    "target_module_name": tgt["db_module_name"],
                    "target_alias_name": tgt["alias_name"],
                    "creator": self.created_by,
                    "target_module_key": target_module_key,
                },
            )

        # 3. 按模块分组并行构建子 Flow
        sub_pipelines = []
        for grp in plan["groups"]:
            src = grp["source_module"]
            tgt = grp["target_module"]
            cluster_type = grp["cluster_type"]
            bk_cloud_id = grp["bk_cloud_id"]
            group_domains = grp["cluster_domain_list"]
            target_module_id = tgt["db_module_id"] if tgt["action"] == "existing" else None
            target_module_name = tgt["db_module_name"]
            target_module_key = (
                f"target_module_{cluster_type}_{target_module_name}" if target_module_id is None else ""
            )

            sub_data = copy.deepcopy(self.data)
            sub_data["cluster_domain_list"] = group_domains
            if target_module_id is not None:
                sub_data["db_module_id"] = target_module_id
            sub_pipeline = SubBuilder(root_id=self.root_id, data=sub_data)

            # 3.1 迁移元数据
            sub_pipeline.add_act(
                act_name=_("迁移元数据({})").format(target_module_name),
                act_component_code=TransferClusterMetaToOtherBizComponent.code,
                kwargs={
                    "source_biz_id": self.bk_biz_id,
                    "target_biz_id": self.target_biz_id,
                    "cluster_domain_list": group_domains,
                    "db_module_id": target_module_id,
                    "cluster_type": cluster_type,
                    "target_module_name": target_module_name,
                    "target_module_key": target_module_key,
                },
            )

            # 3.2 克隆 DBConfig 集群/模块配置（TenDBCluster 额外克隆 Spider 层配置）
            add_clone_cluster_storage_config_act(
                sub_pipeline=sub_pipeline,
                source_module_id=src["db_module_id"],
                target_module_id=target_module_id,
                cluster_domains=group_domains,
                source_bk_biz_id=self.bk_biz_id,
                target_bk_biz_id=self.target_biz_id,
                cluster_type=cluster_type,
                target_module_name=target_module_name,
                target_module_key=target_module_key,
                source_conf_file=src["db_version"],
                target_conf_file=src["db_version"],
            )
            if cluster_type == ClusterType.TenDBCluster.value:
                add_clone_cluster_spider_config_act(
                    sub_pipeline=sub_pipeline,
                    source_module_id=src["db_module_id"],
                    target_module_id=target_module_id,
                    cluster_domains=group_domains,
                    source_bk_biz_id=self.bk_biz_id,
                    target_bk_biz_id=self.target_biz_id,
                    cluster_type=cluster_type,
                    target_module_name=target_module_name,
                    target_module_key=target_module_key,
                    source_conf_file=src["spider_version"],
                    target_conf_file=src["spider_version"],
                )

            # 3.3 周边标准化 & CC 拓扑迁移
            sub_pipeline.add_sub_pipeline(
                sub_flow=standardize_mysql_cluster_by_cluster_subflow(
                    root_id=self.root_id,
                    data=copy.deepcopy(sub_data),
                    bk_cloud_id=bk_cloud_id,
                    bk_biz_id=self.target_biz_id,
                    cluster_ids=list(set(grp["cluster_ids"])),
                    departs=ALLDEPARTS,
                    with_deploy_binary=self.data.get("with_deploy_binary", True),
                    with_push_config=self.data.get("with_push_config", True),
                    with_collect_sysinfo=False,
                    with_actuator=True,
                    with_bk_plugin=self.data.get("with_deploy_binary", True),
                    with_cc_standardize=self.data.get("with_cc_standardize", True),
                    with_instance_standardize=self.data.get("with_instance_standardize", False),
                    with_backup_client=self.data.get("with_deploy_binary", True),
                    with_exporter_config=self.data.get("with_push_config", True),
                )
            )

            # 3.4 更新 DNS / CLBDNS 归属业务
            sub_pipeline.add_act(
                act_name=_("更新dns记录归属业务({})").format(target_module_name),
                act_component_code=UpdateClusterDnsBelongAppComponent.code,
                kwargs={
                    "target_biz_id": self.target_biz_id,
                    "source_biz_id": self.bk_biz_id,
                    "cluster_domain_list": grp["dns_domains"],
                    "bk_cloud_id": bk_cloud_id,
                },
            )

            # 3.5 迁移分区配置 v2
            sub_pipeline.add_act(
                act_name=_("迁移分区配置({})").format(target_module_name),
                act_component_code=TransferPartitionConfigToOtherBizComponent.code,
                kwargs={
                    "source_biz_id": self.bk_biz_id,
                    "target_biz_id": self.target_biz_id,
                    "clusters": grp["clusters"],
                },
            )

            sub_pipelines.append(
                sub_pipeline.build_sub_process(
                    sub_name=_("迁移分组 {}({})/云区域{}").format(target_module_name, cluster_type, bk_cloud_id)
                )
            )

        if sub_pipelines:
            p.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)

        p.run_pipeline(init_trans_data_class={}, is_drop_random_user=False)
