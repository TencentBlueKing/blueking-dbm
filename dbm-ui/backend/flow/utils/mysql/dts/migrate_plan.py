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
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any

from django.utils.translation import gettext as _

from backend.bk_web.constants import LEN_NORMAL
from backend.components.mysqldtsapi.types import TargetConfig
from backend.db_meta.enums import ClusterType
from backend.flow.utils.mysql.dts.constants import (
    DTS_DEFAULT_META_SCHEMA,
    CollationCompatible,
    DtsLifecycleMode,
    FullLoadEngine,
    MigrateTopology,
    MigrateType,
    clean_collation_compatible,
    get_default_deploy_path,
)
from backend.flow.utils.mysql.dts.context import DtsHostSpec, MysqlDtsDeploySubflowInput

_RENAME_SOURCE_CLUSTER_TYPES = {ClusterType.TenDBHA.value, ClusterType.TenDBSingle.value}
_RENAME_TARGET_CLUSTER_TYPES = {
    ClusterType.TenDBHA.value,
    ClusterType.TenDBSingle.value,
    ClusterType.TenDBCluster.value,
}

_MISSING_OUTER_SOURCE_ROLE = object()
_SOURCE_ROLE_MASTER = "master"
_SOURCE_ROLE_SLAVE = "slave"
_SOURCE_ROLES = (_SOURCE_ROLE_MASTER, _SOURCE_ROLE_SLAVE)

# 多行 deploy cluster_name 随机后缀（与 source_name 相同：uuid4 hex 前 12 位）
DEPLOY_CLUSTER_NAME_RAND_LEN = 12
_DEPLOY_CLUSTER_NAME_RAND_RE = re.compile(rf"-[0-9a-f]{{{DEPLOY_CLUSTER_NAME_RAND_LEN}}}$")


def _resolve_task_name(raw_name: Any, *, require: bool) -> str:
    """解析 task_name；生产路径缺名显式失败，validate 路径允许为空。"""
    name = (raw_name or "").strip() if isinstance(raw_name, str) else (str(raw_name).strip() if raw_name else "")
    if name:
        return name
    if require:
        raise ValueError(_("迁移任务缺少 task_name，请确认单据已完成自动命名回写"))
    return ""


@dataclass
class TableRoute:
    """对应 DTS routes / OpenAPI table_migrate_rule / Go SyncScope.TableRoute。"""

    source_name: str = ""
    source_db: str = ""
    source_db_pattern: str = ""
    source_table: str = ""
    source_table_pattern: str = ""
    target_db: str = ""
    target_table: str = ""

    def source_schema(self) -> str:
        """源库匹配：pattern 优先于精确名（与 migrate_helper / Go 一致）。"""
        return (self.source_db_pattern or self.source_db or "").strip()

    def source_table_name(self) -> str:
        """源表匹配：pattern 优先；都空则默认 *。"""
        name = (self.source_table_pattern or self.source_table or "").strip()
        return name or "*"


def to_dts_glob(pattern: str) -> str:
    """把单据通配渲染成 DTS 通配。

    单据通配即用户在四列里写的写法，与 MySQL LIKE 一致：% 匹配任意长度，? 匹配单字符，
    整段 * 表示全部。DTS 侧 % 是普通字符，只认末尾 *、? 和 ~ 开头的正则，故需转换：
    独立 * 保持；末尾 % 改成 *；中间 %/? 走 ~正则。
    """
    text = (pattern or "").strip()
    if not text or set(text) == {"*"}:
        return "*"
    if text.startswith("~"):
        return text
    if "%" not in text and "?" not in text:
        return text
    if "?" not in text and text.endswith("%") and text.count("%") == 1:
        return text[:-1] + "*"
    if "%" not in text:
        return text
    regex = "^" + text.replace("%", ".*").replace("?", ".") + "$"
    return "~" + regex


def _table_filter_items(patterns: list | None) -> list[dict]:
    """四列表项保留用户写的单据通配；DTS 通配只在 sync_scope_to_table_filter 里渲染。"""
    items: list[dict] = []
    for pattern in patterns or []:
        if not isinstance(pattern, str) or not pattern.strip():
            continue
        items.append({"schema": "*", "table": pattern.strip()})
    return items


@dataclass
class SyncScope:
    """同步范围，字段与 DTS table_filter / routes 同形。

    同名单据入参是备份四列（db_patterns / ignore_dbs / table_patterns / ignore_tables），
    解析后写入 do_dbs / ignore_dbs / do_tables / ignore_tables（表项 {schema, table}，schema 固定 *），
    内部保留用户写的单据通配（% 任意长度、? 单字符、整段 * 全部），checksum / cutover 直接消费；
    只有下发 DTS table_filter 时才用 to_dts_glob 转成 DTS 通配。
    重名用 table_routes。空范围拒单；整实例 do_dbs=['*'] 且 do_tables=[{schema:'*', table:'*'}]。
    """

    do_dbs: list[str] = field(default_factory=list)
    ignore_dbs: list[str] = field(default_factory=list)
    do_tables: list[dict] = field(default_factory=list)
    ignore_tables: list[dict] = field(default_factory=list)
    table_routes: list[TableRoute] = field(default_factory=list)
    binlog_filters: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.table_routes = [_parse_table_route(item) for item in (self.table_routes or [])]


@dataclass
class MyloaderSpec:
    backup_id: str = ""
    backup_source: str = "remote"
    myloader_path: str = ""
    myloader_dir: str = ""
    threads: int = 16
    regex: str = ""
    sourcedb: str = ""
    tablelist: str = ""
    setnames: str = ""
    defaultsfile: str = ""
    extraargs: str = ""
    dest_worker_ip: str = ""
    shard_id: int | None = None


@dataclass
class DtsTaskConfig:
    task_mode: str = "all"
    enable_validator: bool = False
    shard_mode: str = ""
    on_duplicate: str = "error"
    meta_schema: str = DTS_DEFAULT_META_SCHEMA
    collation_compatible: str = CollationCompatible.STRICT.value
    ignore_checking_items: list[str] = field(default_factory=list)
    full_migrate: dict = field(default_factory=dict)
    incr_migrate: dict = field(default_factory=dict)
    full_load_engine: str = FullLoadEngine.BUILTIN.value
    myloader: MyloaderSpec | None = None
    # 前端编辑后的表结构文件 bkrepo 路径；非空时迁移前在目标端预建表
    schema_file_path: str = ""


@dataclass
class SourceSpec:
    cluster_id: int
    source_name: str
    sync_scope: SyncScope
    source_instance_id: int | None = None
    source_instance_role: str | None = None
    source_host: str | None = None
    backup_locale: str = ""
    myloader: MyloaderSpec | None = None
    # 内部字段：由 expand_tendbcluster_source_specs 填充，不由现网 HA 单据填写
    shard_index: int | None = None
    shard_count: int | None = None
    spider_cluster_id: str = ""
    worker_name: str = ""


@dataclass
class DtsTaskSpec:
    task_name: str
    target_cluster_id: int
    sources: list[SourceSpec]
    target_config: TargetConfig | None = None
    target_spider: str | None = None
    sync_scope_merged: list[dict] = field(default_factory=list)
    dts_task_config: DtsTaskConfig = field(default_factory=DtsTaskConfig)


@dataclass(frozen=True)
class DtsResourceIntent:
    """dts_resource 字段推断结果（不回写 mode）。"""

    kind: str
    default_cleanup: bool
    dts_cluster_id: int | None
    deploy: dict | None


def infer_dts_resource_intent(dts_resource: dict[str, Any] | None) -> DtsResourceIntent:
    """按 dts_cluster_id / deploy 推断资源来源；mode 可选且须与字段一致。"""
    resource = dts_resource or {}
    if not isinstance(resource, dict):
        raise ValueError(_("dts_resource 必须是对象"))

    raw_id = resource.get("dts_cluster_id")
    has_id = raw_id is not None and raw_id != "" and int(raw_id) != 0
    deploy = resource.get("deploy")
    has_deploy = bool(deploy)
    raw_mode = resource.get("mode")
    mode = str(raw_mode).strip() if raw_mode else ""

    if has_id and has_deploy:
        raise ValueError(_("dts_resource 不能同时提供 dts_cluster_id 与 deploy"))
    if not has_id and not has_deploy:
        raise ValueError(_("dts_resource 必须提供 dts_cluster_id 或 deploy 之一"))

    if has_id:
        kind = DtsLifecycleMode.USE_EXISTING.value
        default_cleanup = False
        dts_cluster_id = int(raw_id)
        deploy_spec = None
    else:
        kind = DtsLifecycleMode.DEPLOY.value
        default_cleanup = True
        dts_cluster_id = None
        deploy_spec = deploy
    # 迁完要串销毁单时，本流程不再默认 cleanup，避免和下架单抢同一套集群
    if resource.get("destroy_after_migrate"):
        default_cleanup = False

    if mode:
        if mode not in (DtsLifecycleMode.USE_EXISTING.value, DtsLifecycleMode.DEPLOY.value):
            raise ValueError(_("不支持的 dts_resource.mode: {}").format(mode))
        if mode != kind:
            raise ValueError(_("dts_resource.mode={} 与字段不一致").format(mode))

    return DtsResourceIntent(
        kind=kind,
        default_cleanup=default_cleanup,
        dts_cluster_id=dts_cluster_id,
        deploy=deploy_spec,
    )


@dataclass
class DtsMigratePlan:
    topology: str
    migrate_type: str
    dts_cluster_id: int | None
    dts_lifecycle: str
    auto_deploy_dts: bool
    deploy_subflow_inp: MysqlDtsDeploySubflowInput | None
    cleanup_after_migrate: bool
    recycle_dts_hosts: bool
    dts_task_config: DtsTaskConfig
    task_specs: list[DtsTaskSpec]
    worker_count_required: int
    bk_biz_id: int = 0
    bk_cloud_id: int = 0


def _parse_table_route(raw: dict | TableRoute | Any) -> TableRoute:
    if isinstance(raw, TableRoute):
        return raw
    if not isinstance(raw, dict):
        raise TypeError(_("table_routes 条目必须是 dict 或 TableRoute，实际为 {}").format(type(raw)))
    return TableRoute(
        source_name=(raw.get("source_name") or "").strip(),
        source_db=(raw.get("source_db") or "").strip(),
        source_db_pattern=(raw.get("source_db_pattern") or "").strip(),
        source_table=(raw.get("source_table") or "").strip(),
        source_table_pattern=(raw.get("source_table_pattern") or "").strip(),
        target_db=(raw.get("target_db") or "").strip(),
        target_table=(raw.get("target_table") or "").strip(),
    )


def _parse_sync_scope(raw: dict | None) -> SyncScope:
    raw = raw or {}
    table_routes = [_parse_table_route(item) for item in (raw.get("table_routes") or [])]
    if table_routes:
        return SyncScope(
            table_routes=table_routes,
            ignore_dbs=[item for item in (raw.get("ignore_dbs") or []) if isinstance(item, str)],
            binlog_filters=raw.get("binlog_filters", []),
        )
    # 单据四列原样保留用户写的通配；pipeline asdict 已是 do_dbs/do_tables 则原样还原
    if raw.get("db_patterns") or raw.get("table_patterns"):
        ignore_table_names = [item for item in (raw.get("ignore_tables") or []) if isinstance(item, str)]
        return SyncScope(
            do_dbs=[item for item in (raw.get("db_patterns") or []) if isinstance(item, str) and item.strip()],
            ignore_dbs=[item for item in (raw.get("ignore_dbs") or []) if isinstance(item, str) and item.strip()],
            do_tables=_table_filter_items(raw.get("table_patterns") or []),
            ignore_tables=_table_filter_items(ignore_table_names),
            binlog_filters=raw.get("binlog_filters", []),
        )
    ignore_tables = []
    for item in raw.get("ignore_tables") or []:
        if isinstance(item, dict):
            ignore_tables.append(item)
        elif isinstance(item, str) and item.strip():
            ignore_tables.append({"schema": "*", "table": item.strip()})
    return SyncScope(
        do_dbs=list(raw.get("do_dbs") or []),
        ignore_dbs=list(raw.get("ignore_dbs") or []),
        do_tables=list(raw.get("do_tables") or []),
        ignore_tables=ignore_tables,
        binlog_filters=raw.get("binlog_filters", []),
    )


def _parse_myloader_spec(raw: dict | None) -> MyloaderSpec | None:
    if not raw or not isinstance(raw, dict):
        return None
    return MyloaderSpec(
        backup_id=raw.get("backup_id", "") or "",
        backup_source=raw.get("backup_source", "remote") or "remote",
        myloader_path=raw.get("myloader_path", "") or "",
        myloader_dir=raw.get("myloader_dir") or raw.get("directory") or "",
        threads=int(raw.get("threads", 16) or 16),
        regex=raw.get("regex", "") or "",
        sourcedb=raw.get("sourcedb", "") or "",
        tablelist=raw.get("tablelist", "") or "",
        setnames=raw.get("setnames", "") or "",
        defaultsfile=raw.get("defaultsfile") or raw.get("defaults_file") or "",
        extraargs=raw.get("extraargs") or raw.get("extra_args") or "",
        dest_worker_ip=raw.get("dest_worker_ip", "") or "",
        shard_id=raw.get("shard_id"),
    )


def copy_myloader_spec(spec: MyloaderSpec | None) -> MyloaderSpec | None:
    if spec is None:
        return None
    return MyloaderSpec(
        backup_id=spec.backup_id,
        backup_source=spec.backup_source,
        myloader_path=spec.myloader_path,
        myloader_dir=spec.myloader_dir,
        threads=spec.threads,
        regex=spec.regex,
        sourcedb=spec.sourcedb,
        tablelist=spec.tablelist,
        setnames=spec.setnames,
        defaultsfile=spec.defaultsfile,
        extraargs=spec.extraargs,
        dest_worker_ip=spec.dest_worker_ip,
        shard_id=spec.shard_id,
    )


# 兼容旧名
_copy_myloader_spec = copy_myloader_spec


def _parse_dts_task_config(raw: dict | None) -> DtsTaskConfig:
    raw = raw or {}
    return DtsTaskConfig(
        task_mode=raw.get("task_mode", "all"),
        enable_validator=raw.get("enable_validator", False),
        shard_mode=raw.get("shard_mode", ""),
        on_duplicate=raw.get("on_duplicate", "error"),
        meta_schema=raw.get("meta_schema", DTS_DEFAULT_META_SCHEMA),
        collation_compatible=clean_collation_compatible(raw.get("collation_compatible")),
        ignore_checking_items=raw.get("ignore_checking_items", []),
        full_migrate=raw.get("full_migrate", {}),
        incr_migrate=raw.get("incr_migrate", {}),
        full_load_engine=raw.get("full_load_engine", FullLoadEngine.BUILTIN.value),
        myloader=_parse_myloader_spec(raw.get("myloader")),
        schema_file_path=raw.get("schema_file_path", ""),
    )


def _parse_deploy_subflow_inp(details: dict[str, Any]) -> MysqlDtsDeploySubflowInput | None:
    """从单据 details 解析自动部署入参。"""
    if details.get("deploy_subflow_inp") and isinstance(details["deploy_subflow_inp"], MysqlDtsDeploySubflowInput):
        return details["deploy_subflow_inp"]

    raw = details.get("deploy_subflow") or details.get("deploy_subflow_inp")
    if not raw or not isinstance(raw, dict):
        return None

    cluster_name = raw.get("cluster_name") or details.get("cluster_name") or default_deploy_cluster_name(details)
    master_hosts = [
        DtsHostSpec(ip=h["ip"], bk_cloud_id=h["bk_cloud_id"], name=h.get("name")) for h in raw.get("master_hosts", [])
    ]
    worker_hosts = [
        DtsHostSpec(ip=h["ip"], bk_cloud_id=h["bk_cloud_id"], name=h.get("name")) for h in raw.get("worker_hosts", [])
    ]
    if not master_hosts or not worker_hosts:
        return None
    return MysqlDtsDeploySubflowInput(
        root_id=raw.get("root_id", ""),
        bk_biz_id=int(raw.get("bk_biz_id") or details.get("bk_biz_id", 0)),
        bk_cloud_id=int(raw.get("bk_cloud_id") or details.get("bk_cloud_id", 0)),
        cluster_name=cluster_name,
        master_hosts=master_hosts,
        worker_hosts=worker_hosts,
        deploy_path=raw.get("deploy_path") or get_default_deploy_path(cluster_name),
        master_ha=bool(raw.get("master_ha", False)),
        # 介质默认取最新包，不由单据指定
        creator=raw.get("creator", ""),
    )


def _blank_backup_locale(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if text not in _SOURCE_ROLES:
        raise ValueError(_("backup_locale 只能是 master 或 slave"))
    return text


def merge_backup_locale(outer: Any, local: Any) -> str:
    """单据 details.backup_locale 和这一行 infos.backup_locale 收成一个值。两边都有且不同则失败。"""
    outer_role = _blank_backup_locale(outer)
    local_role = _blank_backup_locale(local)
    if outer_role and local_role and outer_role != local_role:
        raise ValueError(_("外层 backup_locale（{}）与 infos 的 backup_locale（{}）不一致").format(outer_role, local_role))
    return local_role or outer_role


def _reject_source_backup_locale(raw: dict[str, Any]) -> None:
    """source 不是 backup_locale 的入参位置。空值忽略，非空失败。"""
    if _blank_backup_locale(raw.get("backup_locale")):
        raise ValueError(_("backup_locale 请写在单据 details 或 infos 上，不要写在 source 上"))


def _generate_default_source_name(cluster_id: int | str, used_names: set[str] | None = None) -> str:
    """内部默认 source_name：``source-{cluster_id}-{uuid4 hex 前12位}``，同单内唯一。

    不由建单契约传入；含 cluster_id 便于关联，12 hex 熵保证一眼可区分且碰撞极低。
    """
    used = used_names if used_names is not None else set()
    while True:
        name = f"source-{cluster_id}-{uuid.uuid4().hex[:12]}"
        if name not in used:
            used.add(name)
            return name


def _parse_source_spec(
    raw: dict,
    task_myloader: MyloaderSpec | None = None,
    *,
    used_names: set[str] | None = None,
) -> SourceSpec:
    myloader = _parse_myloader_spec(raw.get("myloader"))
    if myloader is None:
        myloader = _copy_myloader_spec(task_myloader)
    # source_name 不由建单契约传入，一律内部生成
    return SourceSpec(
        cluster_id=raw["cluster_id"],
        source_name=_generate_default_source_name(raw["cluster_id"], used_names),
        sync_scope=_parse_sync_scope(raw.get("sync_scope")),
        source_instance_id=raw.get("source_instance_id"),
        source_instance_role=raw.get("source_instance_role"),
        source_host=raw.get("source_host"),
        backup_locale=raw.get("backup_locale") or "",
        myloader=myloader,
    )


def _build_one_to_one_plan(details: dict[str, Any], *, require_task_name: bool = True) -> DtsMigratePlan:
    spec = details["one_to_one"]
    task_cfg = _parse_dts_task_config(details.get("dts_task_config"))
    src = _parse_source_spec(spec["src_info"], task_myloader=task_cfg.myloader)
    task_spec = DtsTaskSpec(
        task_name=_resolve_task_name(spec.get("task_name"), require=require_task_name),
        target_cluster_id=spec["dst_info"]["cluster_id"],
        sources=[src],
        target_spider=spec["dst_info"].get("target_spider"),
        dts_task_config=task_cfg,
    )
    return _wrap_plan(details, [task_spec], worker_count=1)


def _build_many_to_one_plan(details: dict[str, Any], *, require_task_name: bool = True) -> DtsMigratePlan:
    spec = details["many_to_one"]
    task_cfg = _parse_dts_task_config(details.get("dts_task_config"))
    used_names: set[str] = set()
    sources = [
        _parse_source_spec(src, task_myloader=task_cfg.myloader, used_names=used_names) for src in spec["src_infos"]
    ]
    task_spec = DtsTaskSpec(
        task_name=_resolve_task_name(spec.get("task_name"), require=require_task_name),
        target_cluster_id=spec["dst_info"]["cluster_id"],
        sources=sources,
        target_spider=spec["dst_info"].get("target_spider"),
        dts_task_config=task_cfg,
    )
    return _wrap_plan(details, [task_spec], worker_count=len(sources))


def _build_one_to_many_plan(details: dict[str, Any], *, require_task_name: bool = True) -> DtsMigratePlan:
    spec = details["one_to_many"]
    src_info = spec["src_info"]
    task_cfg = _parse_dts_task_config(details.get("dts_task_config"))
    used_names: set[str] = set()
    task_specs = []
    for dst in spec["dst_infos"]:
        src = _parse_source_spec(src_info, task_myloader=task_cfg.myloader, used_names=used_names)
        task_specs.append(
            DtsTaskSpec(
                task_name=_resolve_task_name(dst.get("task_name"), require=require_task_name),
                target_cluster_id=dst["cluster_id"],
                sources=[src],
                target_spider=dst.get("target_spider"),
                dts_task_config=task_cfg,
            )
        )
    return _wrap_plan(details, task_specs, worker_count=len(task_specs))


def _wrap_plan(details: dict[str, Any], task_specs: list[DtsTaskSpec], worker_count: int) -> DtsMigratePlan:
    dts_lifecycle = details.get("dts_lifecycle")
    if not dts_lifecycle:
        dts_lifecycle = (
            DtsLifecycleMode.DEPLOY.value if details.get("auto_deploy_dts") else DtsLifecycleMode.USE_EXISTING.value
        )
    return DtsMigratePlan(
        topology=details["migrate_topology"],
        migrate_type=details.get("migrate_type", MigrateType.MYSQL_TO_MYSQL.value),
        dts_cluster_id=details.get("dts_cluster_id"),
        dts_lifecycle=dts_lifecycle,
        auto_deploy_dts=details.get("auto_deploy_dts", False),
        deploy_subflow_inp=_parse_deploy_subflow_inp(details),
        cleanup_after_migrate=details.get("cleanup_after_migrate", dts_lifecycle == DtsLifecycleMode.DEPLOY.value),
        recycle_dts_hosts=details.get("recycle_dts_hosts", True),
        dts_task_config=_parse_dts_task_config(details.get("dts_task_config")),
        task_specs=task_specs,
        worker_count_required=max(worker_count, details.get("worker_count_required") or worker_count),
        bk_biz_id=details.get("bk_biz_id", 0),
        bk_cloud_id=details.get("bk_cloud_id", 0),
    )


def _has_deploy_cluster_name_random_suffix(name: str) -> bool:
    return bool(name and _DEPLOY_CLUSTER_NAME_RAND_RE.search(name))


def _unique_deploy_cluster_name(base: str, used: set[str] | None = None) -> str:
    """在 base 后追加 uuid4 hex 前 12 位，保证 ≤LEN_NORMAL 且 used 内唯一。"""
    used_names = used if used is not None else set()
    suffix_len = 1 + DEPLOY_CLUSTER_NAME_RAND_LEN
    keep = max(LEN_NORMAL - suffix_len, 1)
    trimmed = (base or "dts-migrate").strip("-")[:keep].rstrip("-") or "dts-migrate"
    while True:
        name = f"{trimmed}-{uuid.uuid4().hex[:DEPLOY_CLUSTER_NAME_RAND_LEN]}"
        if name not in used_names:
            used_names.add(name)
            return name


def default_deploy_cluster_name(details: dict[str, Any]) -> str:
    """本单部署未填 cluster_name 时的默认名。

    单行：dts-migrate-{ticket_id}
    多行 infos：dts-migrate-{ticket_id}-{row_index}-{12hex}。
    多行可能同源、甚至同源同目标只是迁移对象不同，随机后缀避免目录 / MysqlDtsCluster.name 撞名。
    """
    ticket_id = details.get("ticket_id", 0)
    row_index = details.get("row_index")
    if row_index is not None:
        return _unique_deploy_cluster_name(f"dts-migrate-{ticket_id}-{row_index}")
    return f"dts-migrate-{ticket_id}"


def patch_deploy_cluster_names_into_details(details: dict[str, Any], ticket_id: int | str) -> dict[str, Any]:
    """多行 infos 本单部署：把带随机后缀的 cluster_name 写回 details（原地修改）。

    多行可能同源同目标、仅迁移对象不同，用户按源集群填名也会撞车；已带 12 hex 后缀则视为已 patch，幂等。单行不改。
    """
    if not ticket_id:
        return details
    infos = details.get("infos")
    if not infos:
        return details
    used: set[str] = set()
    for idx, row in enumerate(infos):
        deploy = (row.get("dts_resource") or {}).get("deploy")
        if not isinstance(deploy, dict):
            continue
        name = (deploy.get("cluster_name") or "").strip()
        if name and _has_deploy_cluster_name_random_suffix(name) and name not in used:
            used.add(name)
            continue
        if not name:
            name = f"dts-migrate-{ticket_id}-{idx}"
        deploy["cluster_name"] = _unique_deploy_cluster_name(name, used)
        if not (deploy.get("deploy_path") or "").strip():
            deploy["deploy_path"] = get_default_deploy_path(deploy["cluster_name"])
    return details


def _is_layered_ticket_details(details: dict[str, Any]) -> bool:
    """是否为分层单据契约（dts_resource / migrate / task）。"""
    return "dts_resource" in details or "migrate" in details


# 多行 infos 的整单生命周期字段（不写在 infos[].dts_resource）
TICKET_LIFECYCLE_FIELDS = ("destroy_after_migrate", "recycle_hosts", "cleanup_after_migrate")


def is_real_rename_route(route: TableRoute) -> bool:
    """table_route 是否带真实改名（target 非空且与源库/源表不完全相同）。"""
    source_db = route.source_schema()
    source_table = route.source_table_name()
    target_db = (route.target_db or "").strip()
    target_table = (route.target_table or "").strip()
    if not target_db and not target_table:
        return False
    db_renamed = bool(target_db) and target_db != source_db
    table_renamed = bool(target_table) and target_table != source_table
    return db_renamed or table_renamed


def infer_rename_migrate_type(source_types: set[str], target_type: str) -> str:
    """按源/目标集群类型推断 rename 单的 migrate_type。非法组合抛 ValueError。"""
    illegal_sources = sorted(t for t in source_types if t not in _RENAME_SOURCE_CLUSTER_TYPES)
    if illegal_sources:
        raise ValueError(_("重命名迁移源集群仅支持 TenDBHA/TenDBSingle，实际为 {}").format(", ".join(illegal_sources)))
    if target_type not in _RENAME_TARGET_CLUSTER_TYPES:
        raise ValueError(_("重命名迁移目标集群仅支持 TenDBHA/TenDBSingle/TenDBCluster，实际为 {}").format(target_type))
    if target_type == ClusterType.TenDBCluster.value:
        return MigrateType.HA_TO_CLUSTER.value
    return MigrateType.MYSQL_TO_MYSQL.value


def infer_rename_migrate_type_from_plan(plan: "DtsMigratePlan", clusters: dict) -> str:
    """从 plan 的源/目标集群推断 migrate_type。"""
    source_types: set[str] = set()
    target_type = ""
    for spec in plan.task_specs:
        for source in spec.sources:
            cluster = clusters.get(source.cluster_id)
            if cluster is None:
                raise ValueError(_("集群 {} 不存在").format(source.cluster_id))
            source_types.add(cluster.cluster_type)
        target = clusters.get(spec.target_cluster_id)
        if target is None:
            raise ValueError(_("集群 {} 不存在").format(spec.target_cluster_id))
        target_type = target.cluster_type
    if not source_types or not target_type:
        raise ValueError(_("重命名迁移缺少源或目标集群"))
    return infer_rename_migrate_type(source_types, target_type)


def _lifecycle_source(details: dict[str, Any]) -> dict[str, Any]:
    """多行读单据顶层；单行读 dts_resource。"""
    if details.get("infos"):
        return details
    resource = details.get("dts_resource")
    return resource if isinstance(resource, dict) else {}


def resolve_ticket_lifecycle(details: dict[str, Any]) -> dict[str, bool]:
    """整单生命周期。缺省 destroy/recycle=true、cleanup=false。"""
    source = _lifecycle_source(details)
    destroy = source.get("destroy_after_migrate")
    recycle = source.get("recycle_hosts")
    cleanup = source.get("cleanup_after_migrate")
    return {
        "destroy_after_migrate": True if destroy is None else bool(destroy),
        "recycle_hosts": True if recycle is None else bool(recycle),
        "cleanup_after_migrate": False if cleanup is None else bool(cleanup),
    }


def resolve_ticket_destroy_policy(details: dict[str, Any]) -> dict[str, bool]:
    """销毁串联策略：是否销毁、销毁时是否回收主机。"""
    lifecycle = resolve_ticket_lifecycle(details)
    return {
        "destroy_after_migrate": lifecycle["destroy_after_migrate"],
        "recycle_hosts": lifecycle["recycle_hosts"],
    }


def iter_migrate_row_details(details: dict[str, Any]) -> list[dict[str, Any]]:
    """将票据 details 展开为按行的分层契约（单行即其自身）。

    多行时把整单生命周期注入各行 dts_resource 副本，顶层 task 作为行级 task 默认值（行内优先），供 normalize / infer 复用；不改 infos 原文。
    """
    rows = details.get("infos")
    if not rows:
        return [details]
    lifecycle = resolve_ticket_lifecycle(details)
    top_task = details.get("task") if isinstance(details.get("task"), dict) else None
    expanded = []
    for idx, row in enumerate(rows):
        resource = dict(row.get("dts_resource") or {})
        resource.update(lifecycle)
        row_data = {
            **row,
            "dts_resource": resource,
            "bk_biz_id": details.get("bk_biz_id", row.get("bk_biz_id", 0)),
            "ticket_id": details.get("ticket_id", row.get("ticket_id")),
            "migrate_type": details.get("migrate_type") or row.get("migrate_type"),
            "row_index": idx,
        }
        row_task = row.get("task") if isinstance(row.get("task"), dict) else None
        if top_task:
            row_data["task"] = {**top_task, **(row_task or {})}
        expanded.append(row_data)
    return expanded


def normalize_migrate_ticket_details(
    details: dict[str, Any], *, outer_backup_locale: Any = _MISSING_OUTER_SOURCE_ROLE
) -> dict[str, Any]:
    """将分层单据 details 归一化为 build_migrate_plan 使用的扁平结构。

    分层契约：
    - dts_resource: DTS 集群来源与生命周期
    - migrate: 拓扑与源/目标
    - task: 任务运行参数
    """
    if not _is_layered_ticket_details(details):
        return details

    if outer_backup_locale is _MISSING_OUTER_SOURCE_ROLE:
        outer_backup_locale = details.get("backup_locale")

    dts_resource = details.get("dts_resource") or {}
    migrate = details.get("migrate") or {}
    task = details.get("task") or {}

    intent = infer_dts_resource_intent(dts_resource)
    auto_deploy = intent.kind == DtsLifecycleMode.DEPLOY.value
    dts_cluster_id = intent.dts_cluster_id
    deploy_subflow = intent.deploy
    default_cleanup = intent.default_cleanup

    topology = migrate.get("topology")
    if not topology:
        raise ValueError(_("migrate.topology 不能为空"))

    flat: dict[str, Any] = {
        "migrate_topology": topology,
        "dts_cluster_id": dts_cluster_id,
        "auto_deploy_dts": auto_deploy,
        "dts_lifecycle": intent.kind,
        "cleanup_after_migrate": dts_resource.get("cleanup_after_migrate", default_cleanup),
        "recycle_dts_hosts": dts_resource.get("recycle_hosts", True),
        "bk_biz_id": details.get("bk_biz_id", 0),
        "bk_cloud_id": details.get("bk_cloud_id") or (deploy_subflow or {}).get("bk_cloud_id", 0),
    }
    if details.get("migrate_type"):
        flat["migrate_type"] = details["migrate_type"]
    if details.get("ticket_id") is not None:
        flat["ticket_id"] = details["ticket_id"]
    if details.get("row_index") is not None:
        flat["row_index"] = details["row_index"]
    if details.get("worker_count_required") is not None:
        flat["worker_count_required"] = details["worker_count_required"]
    if deploy_subflow is not None:
        flat["deploy_subflow"] = deploy_subflow

    # migrate 拓扑块 → 旧 one_to_one / many_to_one / one_to_many
    if topology == MigrateTopology.ONE_TO_ONE.value:
        block = migrate.get("one_to_one") or {}
        flat["one_to_one"] = {
            "task_name": block.get("task_name"),
            "src_info": _normalize_source_block(block.get("source") or {}, outer_backup_locale),
            "dst_info": _normalize_target_block(block.get("target") or {}),
        }
    elif topology == MigrateTopology.MANY_TO_ONE.value:
        block = migrate.get("many_to_one") or {}
        flat["many_to_one"] = {
            "task_name": block.get("task_name"),
            "src_infos": [_normalize_source_block(s, outer_backup_locale) for s in (block.get("sources") or [])],
            "dst_info": _normalize_target_block(block.get("target") or {}),
        }
    elif topology == MigrateTopology.ONE_TO_MANY.value:
        block = migrate.get("one_to_many") or {}
        flat["one_to_many"] = {
            "src_info": _normalize_source_block(block.get("source") or {}, outer_backup_locale),
            "dst_infos": [_normalize_target_block(t) for t in (block.get("targets") or [])],
        }
    else:
        raise ValueError(_("不支持的 migrate.topology: {}").format(topology))

    full_load = task.get("full_load") or {}
    engine_options = task.get("engine_options") or {}
    flat["dts_task_config"] = {
        "task_mode": task.get("task_mode", "all"),
        "enable_validator": task.get("enable_validator", False),
        "shard_mode": task.get("shard_mode", ""),
        "on_duplicate": task.get("on_duplicate", "error"),
        "meta_schema": task.get("meta_schema", DTS_DEFAULT_META_SCHEMA),
        "collation_compatible": clean_collation_compatible(task.get("collation_compatible")),
        "ignore_checking_items": task.get("ignore_checking_items", []),
        "full_migrate": engine_options.get("full_migrate", {}),
        "incr_migrate": engine_options.get("incr_migrate", {}),
        "full_load_engine": full_load.get("engine", FullLoadEngine.BUILTIN.value),
        "myloader": full_load.get("myloader"),
        "schema_file_path": task.get("schema_file_path", ""),
    }
    return flat


def _normalize_source_block(raw: dict[str, Any], backup_locale: Any = None) -> dict[str, Any]:
    # source_name 非建单契约字段，解析阶段由 _parse_source_spec 内部生成。
    # backup_locale 来自单据 details 或 infos 行，已经收口。source 上的非空值直接失败。
    # 收口结果写在返回的新 dict 上，不改源块原文。
    _reject_source_backup_locale(raw)
    return {
        "cluster_id": raw.get("cluster_id"),
        "sync_scope": raw.get("sync_scope") or {},
        "source_instance_id": raw.get("source_instance_id"),
        "source_instance_role": raw.get("source_instance_role"),
        "source_host": raw.get("source_host"),
        "backup_locale": _blank_backup_locale(backup_locale),
        "myloader": raw.get("myloader"),
    }


def _normalize_target_block(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "cluster_id": raw.get("cluster_id"),
        "task_name": raw.get("task_name"),
        "target_spider": raw.get("target_spider"),
    }


def build_migrate_plans(ticket_details: dict[str, Any], *, require_task_name: bool = True) -> list[DtsMigratePlan]:
    """构建迁移计划列表。多行 infos 切成 N 个独立 plan；单行走长度为 1 的列表。"""
    if ticket_details.get("infos"):
        outer_backup_locale = ticket_details.get("backup_locale")
        plans = []
        for row_details in iter_migrate_row_details(ticket_details):
            resolved = merge_backup_locale(outer_backup_locale, row_details.get("backup_locale"))
            plans.append(
                build_migrate_plan(
                    row_details,
                    require_task_name=require_task_name,
                    outer_backup_locale=resolved,
                )
            )
        return plans
    return [build_migrate_plan(ticket_details, require_task_name=require_task_name)]


def build_migrate_plan(
    ticket_details: dict[str, Any],
    *,
    require_task_name: bool = True,
    outer_backup_locale: Any = _MISSING_OUTER_SOURCE_ROLE,
) -> DtsMigratePlan:
    """构建迁移计划。

    require_task_name:
      - True（默认）：生产路径，details 中必须已有回写的 task_name
      - False：单据 validate 阶段（尚无 ticket.id），允许空名仅做结构校验
    """
    if ticket_details.get("infos"):
        raise ValueError(_("多行 infos 请使用 build_migrate_plans"))
    if outer_backup_locale is _MISSING_OUTER_SOURCE_ROLE:
        outer_backup_locale = ticket_details.get("backup_locale")
    details = (
        normalize_migrate_ticket_details(ticket_details, outer_backup_locale=outer_backup_locale)
        if _is_layered_ticket_details(ticket_details)
        else ticket_details
    )
    topology = details["migrate_topology"]
    builders = {
        MigrateTopology.ONE_TO_ONE.value: _build_one_to_one_plan,
        MigrateTopology.MANY_TO_ONE.value: _build_many_to_one_plan,
        MigrateTopology.ONE_TO_MANY.value: _build_one_to_many_plan,
    }
    builder = builders.get(topology)
    if not builder:
        raise ValueError(_("不支持的迁移拓扑: {}").format(topology))
    return builder(details, require_task_name=require_task_name)


def _target_config_to_dict(target_config: Any) -> dict | None:
    if target_config is None:
        return None
    if isinstance(target_config, dict):
        return target_config
    if hasattr(target_config, "model_dump"):
        return target_config.model_dump()
    if hasattr(target_config, "dict"):
        return target_config.dict()
    raise TypeError(_("不支持的 TargetConfig 类型: {}").format(type(target_config)))


def _target_config_from_dict(raw: Any) -> TargetConfig | None:
    if raw is None:
        return None
    if isinstance(raw, TargetConfig):
        return raw
    if isinstance(raw, dict):
        return TargetConfig(**raw)
    raise TypeError(_("无法还原 TargetConfig: {}").format(type(raw)))


def _source_spec_from_dict(raw: dict | SourceSpec, used_names: set[str] | None = None) -> SourceSpec:
    if isinstance(raw, SourceSpec):
        return raw
    source_name = raw.get("source_name") or _generate_default_source_name(raw["cluster_id"], used_names)
    if used_names is not None:
        used_names.add(source_name)
    return SourceSpec(
        cluster_id=raw["cluster_id"],
        source_name=source_name,
        sync_scope=_parse_sync_scope(raw.get("sync_scope")),
        source_instance_id=raw.get("source_instance_id"),
        source_instance_role=raw.get("source_instance_role"),
        source_host=raw.get("source_host"),
        backup_locale=raw.get("backup_locale") or "",
        myloader=_parse_myloader_spec(raw.get("myloader")),
        shard_index=raw.get("shard_index"),
        shard_count=raw.get("shard_count"),
        spider_cluster_id=raw.get("spider_cluster_id") or "",
        worker_name=raw.get("worker_name") or "",
    )


def dts_task_spec_to_dict(spec: DtsTaskSpec) -> dict[str, Any]:
    """将 DtsTaskSpec 转为 pipeline Act kwargs 可 JSON 序列化的 dict。"""
    data = asdict(spec)
    data["target_config"] = _target_config_to_dict(spec.target_config)
    return data


def dts_task_spec_from_dict(raw: dict | DtsTaskSpec) -> DtsTaskSpec:
    """从 pipeline kwargs / asdict 快照还原 DtsTaskSpec。"""
    if isinstance(raw, DtsTaskSpec):
        return raw
    if not isinstance(raw, dict):
        raise TypeError(_("task_spec 必须是 dict 或 DtsTaskSpec，实际为 {}").format(type(raw)))
    used_names: set[str] = set()
    sources = [_source_spec_from_dict(src, used_names=used_names) for src in (raw.get("sources") or [])]
    return DtsTaskSpec(
        task_name=raw.get("task_name") or "",
        target_cluster_id=int(raw["target_cluster_id"]),
        sources=sources,
        target_config=_target_config_from_dict(raw.get("target_config")),
        target_spider=raw.get("target_spider"),
        sync_scope_merged=list(raw.get("sync_scope_merged") or []),
        dts_task_config=_parse_dts_task_config(raw.get("dts_task_config")),
    )


def dts_migrate_plan_to_dict(plan: DtsMigratePlan) -> dict[str, Any]:
    """将 DtsMigratePlan 转为 pipeline Act kwargs 可 JSON 序列化的 dict。"""
    data = asdict(plan)
    data["task_specs"] = [dts_task_spec_to_dict(spec) for spec in plan.task_specs]
    return data


def dts_migrate_plan_from_dict(raw: dict | DtsMigratePlan) -> DtsMigratePlan:
    """从 pipeline kwargs / asdict 快照还原 DtsMigratePlan。"""
    if isinstance(raw, DtsMigratePlan):
        return raw
    if not isinstance(raw, dict):
        raise TypeError(_("migrate_plan 必须是 dict 或 DtsMigratePlan，实际为 {}").format(type(raw)))
    deploy_inp = raw.get("deploy_subflow_inp")
    if isinstance(deploy_inp, MysqlDtsDeploySubflowInput):
        parsed_deploy = deploy_inp
    elif isinstance(deploy_inp, dict):
        parsed_deploy = _parse_deploy_subflow_inp(
            {
                "deploy_subflow_inp": deploy_inp,
                "bk_biz_id": raw.get("bk_biz_id", 0),
                "bk_cloud_id": raw.get("bk_cloud_id", 0),
                "ticket_id": 0,
            }
        )
    else:
        parsed_deploy = None
    return DtsMigratePlan(
        topology=raw.get("topology") or "",
        migrate_type=raw.get("migrate_type") or MigrateType.MYSQL_TO_MYSQL.value,
        dts_cluster_id=raw.get("dts_cluster_id"),
        dts_lifecycle=raw.get("dts_lifecycle") or "",
        auto_deploy_dts=bool(raw.get("auto_deploy_dts", False)),
        deploy_subflow_inp=parsed_deploy,
        cleanup_after_migrate=bool(raw.get("cleanup_after_migrate", False)),
        recycle_dts_hosts=bool(raw.get("recycle_dts_hosts", True)),
        dts_task_config=_parse_dts_task_config(raw.get("dts_task_config")),
        task_specs=[dts_task_spec_from_dict(spec) for spec in (raw.get("task_specs") or [])],
        worker_count_required=int(raw.get("worker_count_required") or 0),
        bk_biz_id=int(raw.get("bk_biz_id") or 0),
        bk_cloud_id=int(raw.get("bk_cloud_id") or 0),
    )


def contains_dataclass(obj: Any) -> bool:
    """检测对象树中是否仍含 dataclass 实例（pipeline inputs 自检用）。"""
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return False
    if is_dataclass(obj) and not isinstance(obj, type):
        return True
    if isinstance(obj, dict):
        return any(contains_dataclass(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(contains_dataclass(v) for v in obj)
    return False


def collect_migrate_plans_cluster_ids(plans) -> set[int]:
    """从迁移计划收集源∪目标业务集群 ID，不含 dts_cluster_id。"""
    ids: set[int] = set()
    for plan in plans or []:
        for spec in plan.task_specs:
            for source in spec.sources:
                ids.add(source.cluster_id)
            ids.add(spec.target_cluster_id)
    return ids


def resolve_migrate_plans_from_ticket_data(data: dict[str, Any]) -> list[DtsMigratePlan]:
    """从 Flow ticket_data 解析 plan 列表，并 pop 掉 migrate_plan(s) 避免污染 Builder global_data。"""
    data.pop("migrate_plan", None)
    raw_plans = data.pop("migrate_plans", None)
    if isinstance(raw_plans, list) and raw_plans:
        return [
            dts_migrate_plan_from_dict(item) if not isinstance(item, DtsMigratePlan) else item for item in raw_plans
        ]
    return build_migrate_plans(data)


def resolve_migrate_plan_from_ticket_data(data: dict[str, Any]) -> DtsMigratePlan:
    """从 Flow ticket_data 解析单个 plan（兼容旧调用）；多行时取第一行。"""
    plans = resolve_migrate_plans_from_ticket_data(data)
    if not plans:
        raise ValueError(_("未能从 ticket_data 解析出迁移计划"))
    return plans[0]
