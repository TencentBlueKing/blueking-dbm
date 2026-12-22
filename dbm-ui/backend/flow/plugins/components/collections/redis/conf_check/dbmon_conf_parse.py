# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Decode, parse, normalize and compare ``dbmon_conf`` host blocks emitted by
``build_dbmon_conf_check_snippet``. Kept free of Django imports for isolated unit tests.
"""
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from .storage_conf_parse import SEVERITY_ABNORMAL, decode_section, normalize_severity

WHITELIST_WILDCARD = "*"
ABSENT = "<absent>"
DEFAULT_DBMON_CONF_WHITELIST = (WHITELIST_WILDCARD,)
DEFAULT_KEY_LIFE_STAT_DIR = "/data/dbbak/keylifecycle"

DEFAULT_BASE_CONFIG: Dict[str, str] = {
    "report_save_dir": "/home/mysql/dbareport",
    "report_left_day": "15",
    "http_address": "127.0.0.1:6677",
    "agent_address": "/usr/local/gse_bkte/agent/data/ipc.state.report",
    "beat_path": "/usr/local/gse_bkte/plugins/bin/bkmonitorbeat",
    "backup_client_storage_type": "",
}

CACHE_CLUSTER_TYPES = frozenset({"PredixyRedisCluster", "RedisCluster", "TwemproxyRedisInstance", "RedisInstance"})
SEG_RANGE_CLUSTER_TYPES = frozenset(
    {
        "TwemproxyRedisInstance",
        "TwemproxyTendisplusInstance",
        "TwemproxyTendisSSDInstance",
        "PredixyTendisplusInstance",
    }
)

# Built-in allow_absent rules for newly added fields whose omission in legacy
# dbmon-config.yaml behaves identically to bk-dbmon's compiled-in defaults.
DEFAULT_FIELD_RULES: Dict[str, Dict[str, Any]] = {
    "base.report_left_day": {"allow_absent": DEFAULT_BASE_CONFIG["report_left_day"]},
    "base.beat_path": {"allow_absent": DEFAULT_BASE_CONFIG["beat_path"]},
    "base.backup_client_storage_type": {"allow_absent": ""},
    "redis_fullbackup.old_file_left_day": {"allow_absent": "3"},
    "redis_fullbackup.full_backup_tag": {"allow_absent": "REDIS_FULL"},
    "redis_binlogbackup.old_file_left_day": {"allow_absent": "3"},
    "redis_binlogbackup.binlog_backup_tag": {"allow_absent": "REDIS_BINLOG"},
    "redis_keylife.hotkey_conf.enable": {"allow_absent": "true"},
    "redis_keylife.hotkey_conf.qps_threshold": {"allow_absent": "10000"},
    "redis_keylife.bigkey_conf.enable": {"allow_absent": "true"},
}

# (dbconfig conf_file, yaml section, keys)
_FLAT_DBCONFIG_SECTIONS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    (
        "fullbackup",
        "redis_fullbackup",
        ("cron", "to_backup_system", "old_file_left_day", "full_backup_tag", "tar_split", "tar_split_part_size"),
    ),
    ("binlogbackup", "redis_binlogbackup", ("cron", "to_backup_system", "old_file_left_day", "binlog_backup_tag")),
    ("heartbeat", "redis_heartbeat", ("cron",)),
    ("monitor", "redis_monitor", ("cron",)),
    (
        "maxmemory_set",
        "redis_maxmemory_set",
        ("enable", "used_memory_change_percent", "used_memory_change_threshold"),
    ),
)

_BKM_REPORT_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("event", "redis_monitor.bkmonitor_event_data_id"),
    ("metric", "redis_monitor.bkmonitor_metric_data_id"),
)

_KEYLIFE_SUBKEYS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("hotkey", "hotkey_conf", ("enable", "qps_threshold", "duration_seconds", "top_count")),
    (
        "bigkey",
        "bigkey_conf",
        (
            "enable",
            "disk_max_usage",
            "duration_seconds",
            "keymod_engine",
            "keymod_spec",
            "on_master",
            "top_count",
            "use_rdb",
        ),
    ),
)
_KEYLIFE_DEFAULTS = {"hotkey.enable": "true", "hotkey.qps_threshold": "10000", "bigkey.enable": "true"}

_KEYMOD_FIELDS: Tuple[str, ...] = ("redis_keylife.cron",) + tuple(
    "redis_keylife.{}.{}".format(yaml_sub, k) for _prefix, yaml_sub, keys in _KEYLIFE_SUBKEYS for k in keys
)

ALL_GLOBAL_FIELDS: Tuple[str, ...] = (
    tuple("base.{}".format(k) for k in DEFAULT_BASE_CONFIG)
    + tuple("{}.{}".format(sec, k) for _cf, sec, keys in _FLAT_DBCONFIG_SECTIONS for k in keys)
    + tuple(field_name for _rk, field_name in _BKM_REPORT_FIELDS)
    + ("redis_keylife.stat_dir",)
    + _KEYMOD_FIELDS
)

SERVER_SUBITEMS = (
    "bk_biz_id",
    "bk_cloud_id",
    "cluster_name",
    "cluster_type",
    "meta_role",
    "server_ports",
    "server_shards",
    "cache_backup_mode",
    "orphan",
)

_ITEM_ALIASES = {
    "servers.orphan_domains": "servers.orphan",
    "servers.orphan_cluster_domains": "servers.orphan",
}


@dataclass
class DbmonHostData:
    conf_path: str = ""
    yaml_conf: Optional[Dict[str, Any]] = None
    conf_error: str = ""
    proc_alive: Optional[bool] = None
    proc_start_ts: int = 0
    conf_mtime: int = 0
    collection_error: str = ""


@dataclass
class ExpectedServerItem:
    cluster_domain: str
    bk_biz_id: str = ""
    bk_cloud_id: int = 0
    cluster_name: str = ""
    cluster_type: str = ""
    meta_role: str = ""
    server_ip: str = ""
    server_ports: List[int] = field(default_factory=list)
    server_shards: Dict[str, str] = field(default_factory=dict)
    cache_backup_mode: Optional[str] = None


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_dbmon_host_block(block: Optional[Dict]) -> DbmonHostData:
    """Turn a parsed <CONFCHK checker="dbmon_conf"> JSON body into DbmonHostData."""
    data = DbmonHostData()
    if not block:
        data.collection_error = "no_host_data"
        return data
    if block.get("error"):
        data.collection_error = str(block["error"])
        return data

    data.conf_path = str(block.get("conf_path") or "")
    if block.get("proc_alive") is not None:
        data.proc_alive = bool(_safe_int(block.get("proc_alive"), 0))
    data.proc_start_ts = max(_safe_int(block.get("proc_start_ts"), 0), 0)
    data.conf_mtime = max(_safe_int(block.get("conf_mtime"), 0), 0)

    if block.get("conf_err"):
        data.conf_error = str(block["conf_err"])
        return data
    encoded = str(block.get("conf") or "")
    if not encoded:
        data.conf_error = "missing_conf"
        return data

    try:
        raw_text = decode_section(encoded)
    except ValueError:
        data.conf_error = "decode_failed"
        return data
    try:
        loaded = yaml.safe_load(raw_text)
    except yaml.YAMLError:
        data.conf_error = "yaml_parse_failed"
        return data

    if loaded is None:
        data.yaml_conf = {}
    elif isinstance(loaded, dict):
        data.yaml_conf = loaded
    else:
        data.conf_error = "yaml_not_mapping"
    return data


def normalize_scalar(value: Any, field_name: str = "") -> str:
    """Normalize YAML native scalars and dbconfig string values into canonical text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if field_name.endswith("keymod_spec"):
        if isinstance(value, (list, dict)):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))
        text = str(value).strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, (list, dict)):
                return json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            pass
        return text
    text = str(value).strip()
    return text.lower() if text.lower() in ("true", "false") else text


def _norm_item(name: Any) -> str:
    norm = str(name or "").strip().lower()
    return _ITEM_ALIASES.get(norm, norm)


def _parse_patterns(items: Any, default: Iterable[str] = ()) -> frozenset:
    if items is None:
        items = default
    elif isinstance(items, str):
        items = items.split(",")
    return frozenset(n for n in (_norm_item(i) for i in items or ()) if n)


def _matches(item: str, patterns: frozenset) -> bool:
    if WHITELIST_WILDCARD in patterns or item in patterns:
        return True
    return any(item.startswith(pat + ".") for pat in patterns if pat != WHITELIST_WILDCARD)


def is_item_enabled(item_path: str, checker_config: Optional[Dict] = None) -> bool:
    """Whether a global field, runtime.*, or servers.* check item is enabled."""
    cfg = checker_config or {}
    item = _norm_item(item_path)
    exclude = _parse_patterns(cfg.get("exclude"))
    if _matches(item, exclude):
        return False
    if item.startswith("runtime.") and isinstance(cfg.get("check_runtime"), bool):
        return cfg["check_runtime"]
    if item.startswith("servers.") and isinstance(cfg.get("check_servers"), bool):
        return cfg["check_servers"]
    whitelist = _parse_patterns(cfg.get("whitelist"), default=DEFAULT_DBMON_CONF_WHITELIST)
    return _matches(item, whitelist)


def active_dbconfig_files(checker_config: Optional[Dict] = None) -> Set[str]:
    """Return the exact set of dbconfig conf_files required by enabled checks."""
    files = {
        conf_file
        for conf_file, sec, keys in _FLAT_DBCONFIG_SECTIONS
        if any(is_item_enabled("{}.{}".format(sec, k), checker_config) for k in keys)
    }
    if is_item_enabled("servers.cache_backup_mode", checker_config):
        files.add("fullbackup")
    if any(is_item_enabled(f, checker_config) for f in _KEYMOD_FIELDS):
        files.add("keymod")
    return files


def needs_bkm_report(checker_config: Optional[Dict] = None) -> bool:
    return any(is_item_enabled(f, checker_config) for _rk, f in _BKM_REPORT_FIELDS)


def needs_any_global_check(checker_config: Optional[Dict] = None) -> bool:
    return any(is_item_enabled(f, checker_config) for f in ALL_GLOBAL_FIELDS)


def needs_server_shards(checker_config: Optional[Dict] = None) -> bool:
    return is_item_enabled("servers.server_shards", checker_config)


def needs_orphan_domains(checker_config: Optional[Dict] = None) -> bool:
    return is_item_enabled("servers.orphan", checker_config)


def merge_field_rules(custom: Optional[Dict[str, Dict]] = None) -> Dict[str, Dict[str, Any]]:
    rules: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_FIELD_RULES.items()}
    for raw_name, rule in (custom or {}).items():
        name = _norm_item(raw_name)
        if name:
            rules[name] = {**rules.get(name, {}), **dict(rule or {})}
    return rules


def resolve_item_severity(item: str, rules: Optional[Dict[str, Dict[str, Any]]]) -> str:
    """Resolve severity for a dbmon item: exact normalized key > parent prefix > abnormal."""
    if not rules:
        return SEVERITY_ABNORMAL
    norm = _norm_item(item)
    if not norm:
        return SEVERITY_ABNORMAL
    parts = norm.split(".")
    for idx in range(len(parts), 0, -1):
        prefix = ".".join(parts[:idx])
        rule = rules.get(prefix)
        if isinstance(rule, dict) and rule.get("severity") is not None:
            return normalize_severity(rule["severity"])
    return SEVERITY_ABNORMAL


def _absent_allowed(field_name: str, rule: Dict[str, Any], expected_norm: str) -> bool:
    policy = rule.get("allow_absent")
    if policy is None:
        return False
    if isinstance(policy, bool):
        return policy
    if policy == WHITELIST_WILDCARD:
        return True
    candidates = list(policy) if isinstance(policy, (list, tuple, set)) else [policy]
    return any(normalize_scalar(c, field_name) == expected_norm for c in candidates)


def _display(value: str, limit: int = 80) -> str:
    if value == "":
        return '""'
    return value if len(value) <= limit else value[: limit - 3] + "..."


def _fmt_drift(name: str, expected: str, disk: str) -> str:
    disk_text = ABSENT if disk == ABSENT else _display(disk)
    return "{}(expected={}, disk={})".format(name, _display(expected), disk_text)


_DISPLAY_TZ = timezone(timedelta(hours=8))


def _fmt_ts(ts: int) -> str:
    try:
        return datetime.fromtimestamp(ts, tz=_DISPLAY_TZ).isoformat(sep=" ", timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return str(ts)


def evaluate_runtime_findings(
    host_data: DbmonHostData, checker_config: Optional[Dict] = None
) -> List[Tuple[str, str]]:
    """Evaluate bk-dbmon process liveness and reload staleness with per-item severities."""
    rules = merge_field_rules((checker_config or {}).get("field_rules"))
    findings: List[Tuple[str, str]] = []
    if is_item_enabled("runtime.proc_alive", checker_config) and host_data.proc_alive is False:
        findings.append(
            (
                resolve_item_severity("runtime.proc_alive", rules),
                "[runtime] bk-dbmon process is not running (proc_alive=0)",
            )
        )
    if (
        is_item_enabled("runtime.restart_pending", checker_config)
        and host_data.proc_alive is True
        and host_data.conf_mtime > 0
        and host_data.proc_start_ts > 0
        and host_data.conf_mtime > host_data.proc_start_ts
    ):
        findings.append(
            (
                resolve_item_severity("runtime.restart_pending", rules),
                "[runtime] restart_pending: dbmon-config.yaml mtime({}) > bk-dbmon start_time({}), "
                "changes not yet reloaded".format(_fmt_ts(host_data.conf_mtime), _fmt_ts(host_data.proc_start_ts)),
            )
        )
    return findings


def evaluate_runtime(host_data: DbmonHostData, checker_config: Optional[Dict] = None) -> List[str]:
    """Evaluate bk-dbmon process liveness and reload staleness."""
    return [msg for _sev, msg in evaluate_runtime_findings(host_data, checker_config)]


def _build_global_candidates(
    dbconfigs: Dict[str, Dict[str, Any]],
    bkm_dbm_report: Optional[Dict[str, Any]],
    base_defaults: Optional[Dict[str, Any]],
    keylife_stat_dir: str,
) -> Dict[str, Any]:
    base = {**DEFAULT_BASE_CONFIG, **(base_defaults or {})}
    raw: Dict[str, Any] = {"base.{}".format(k): v for k, v in base.items()}
    raw["redis_keylife.stat_dir"] = keylife_stat_dir

    for conf_file, sec, keys in _FLAT_DBCONFIG_SECTIONS:
        conf_map = dbconfigs.get(conf_file)
        if isinstance(conf_map, dict):
            for key in keys:
                if key in conf_map:
                    raw["{}.{}".format(sec, key)] = conf_map[key]

    if isinstance(bkm_dbm_report, dict):
        for report_key, field_name in _BKM_REPORT_FIELDS:
            sub_cfg = bkm_dbm_report.get(report_key)
            if isinstance(sub_cfg, dict) and "data_id" in sub_cfg:
                raw[field_name] = sub_cfg["data_id"]

    keymod = dbconfigs.get("keymod")
    if isinstance(keymod, dict):
        if "cron" in keymod:
            raw["redis_keylife.cron"] = keymod["cron"]
        for prefix, yaml_sub, keys in _KEYLIFE_SUBKEYS:
            for key in keys:
                src = "{}.{}".format(prefix, key)
                if src in keymod:
                    raw["redis_keylife.{}.{}".format(yaml_sub, key)] = keymod[src]
                elif src in _KEYLIFE_DEFAULTS:
                    raw["redis_keylife.{}.{}".format(yaml_sub, key)] = _KEYLIFE_DEFAULTS[src]
    return raw


def resolve_expected_dbmon_global(
    dbconfigs: Dict[str, Dict[str, Any]],
    *,
    bkm_dbm_report: Optional[Dict[str, Any]] = None,
    base_defaults: Optional[Dict[str, Any]] = None,
    keylife_stat_dir: str = DEFAULT_KEY_LIFE_STAT_DIR,
    checker_config: Optional[Dict] = None,
) -> Dict[str, str]:
    """Build expected normalized scalar values for enabled global sections of dbmon-config.yaml."""
    raw = _build_global_candidates(dbconfigs, bkm_dbm_report, base_defaults, keylife_stat_dir)
    return {
        f: normalize_scalar(raw[f], f) for f in ALL_GLOBAL_FIELDS if f in raw and is_item_enabled(f, checker_config)
    }


def _lookup_yaml_field(yaml_conf: Dict[str, Any], field_path: str) -> Tuple[bool, Any]:
    parts = [field_path[len("base.") :]] if field_path.startswith("base.") else field_path.split(".")
    cur: Any = yaml_conf
    for part in parts[:-1]:
        if not isinstance(cur, dict) or not isinstance(cur.get(part), dict):
            return False, None
        cur = cur[part]
    leaf = parts[-1]
    return (True, cur[leaf]) if isinstance(cur, dict) and leaf in cur else (False, None)


def compare_dbmon_global_findings(
    expected: Dict[str, str],
    yaml_conf: Optional[Dict[str, Any]],
    *,
    field_rules: Optional[Dict[str, Dict]] = None,
) -> List[Tuple[str, str]]:
    """Compare expected global section fields against parsed dbmon-config.yaml with severities."""
    if not isinstance(yaml_conf, dict):
        return []
    rules = merge_field_rules(field_rules)
    drifts: List[Tuple[str, str]] = []
    for field_path in sorted(expected):
        want = expected[field_path]
        present, raw_disk = _lookup_yaml_field(yaml_conf, field_path)
        if not present:
            if not _absent_allowed(field_path, rules.get(field_path, {}), want):
                drifts.append((resolve_item_severity(field_path, rules), _fmt_drift(field_path, want, ABSENT)))
        else:
            have = normalize_scalar(raw_disk, field_path)
            if have != want:
                drifts.append((resolve_item_severity(field_path, rules), _fmt_drift(field_path, want, have)))
    return drifts


def compare_dbmon_global(
    expected: Dict[str, str],
    yaml_conf: Optional[Dict[str, Any]],
    *,
    field_rules: Optional[Dict[str, Dict]] = None,
) -> List[str]:
    """Compare expected global section fields against parsed dbmon-config.yaml."""
    return [msg for _sev, msg in compare_dbmon_global_findings(expected, yaml_conf, field_rules=field_rules)]


def _normalize_ports(raw_ports: Any) -> Optional[List[int]]:
    if not isinstance(raw_ports, list) or any(isinstance(p, bool) for p in raw_ports):
        return None
    try:
        return sorted({int(p) for p in raw_ports})
    except (TypeError, ValueError):
        return None


def _compare_server_entry(
    entry: Dict[str, Any],
    expected: ExpectedServerItem,
    enabled: Set[str],
    rules: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Tuple[str, str]]:
    issues: List[Tuple[str, str]] = []
    for key in ("bk_biz_id", "bk_cloud_id", "cluster_name", "cluster_type", "meta_role"):
        if key not in enabled:
            continue
        want = normalize_scalar(getattr(expected, key))
        sev = resolve_item_severity("servers.{}".format(key), rules)
        if key not in entry:
            issues.append((sev, _fmt_drift(key, want, ABSENT)))
        else:
            have = normalize_scalar(entry.get(key))
            if have != want:
                issues.append((sev, _fmt_drift(key, want, have)))

    if "server_ports" in enabled:
        want_ports = sorted({int(p) for p in expected.server_ports})
        disk_ports = _normalize_ports(entry.get("server_ports"))
        if disk_ports != want_ports:
            disk_repr = disk_ports if disk_ports is not None else entry.get("server_ports", ABSENT)
            issues.append(
                (
                    resolve_item_severity("servers.server_ports", rules),
                    "server_ports(expected={}, disk={})".format(want_ports, disk_repr),
                )
            )

    if "server_shards" in enabled and expected.cluster_type in SEG_RANGE_CLUSTER_TYPES:
        want_shards = {str(k): normalize_scalar(v) for k, v in (expected.server_shards or {}).items()}
        raw_shards = entry.get("server_shards")
        if raw_shards is None and not want_shards:
            disk_shards: Optional[Dict[str, str]] = {}
        elif isinstance(raw_shards, dict):
            disk_shards = {str(k): normalize_scalar(v) for k, v in raw_shards.items()}
        else:
            disk_shards = None
        if disk_shards != want_shards:
            disk_repr = (
                disk_shards if disk_shards is not None else (ABSENT if "server_shards" not in entry else raw_shards)
            )
            issues.append(
                (
                    resolve_item_severity("servers.server_shards", rules),
                    "server_shards(expected={}, disk={})".format(want_shards, disk_repr),
                )
            )

    if (
        "cache_backup_mode" in enabled
        and expected.cluster_type in CACHE_CLUSTER_TYPES
        and expected.cache_backup_mode is not None
    ):
        want_mode = normalize_scalar(expected.cache_backup_mode)
        has_mode = "cache_backup_mode" in entry
        have_mode = normalize_scalar(entry.get("cache_backup_mode")) if has_mode else ""
        if (not has_mode and want_mode != "") or (has_mode and have_mode != want_mode):
            issues.append(
                (
                    resolve_item_severity("servers.cache_backup_mode", rules),
                    _fmt_drift("cache_backup_mode", want_mode, have_mode if has_mode else ABSENT),
                )
            )

    return issues


def _select_server_entry(
    raw_servers: List[Any], expected: ExpectedServerItem
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    matching = [
        item
        for item in raw_servers
        if isinstance(item, dict) and str(item.get("cluster_domain") or "").strip() == expected.cluster_domain
    ]
    if not matching:
        return None, "missing_cluster_domain={}".format(expected.cluster_domain)
    if len(matching) == 1:
        return matching[0], None
    if not expected.server_ip:
        return None, "duplicate_cluster_domain={}(count={})".format(expected.cluster_domain, len(matching))
    ip_matching = [i for i in matching if str(i.get("server_ip") or "").strip() == expected.server_ip]
    if not ip_matching:
        disk_ips = [str(i.get("server_ip") or "").strip() or ABSENT for i in matching]
        return None, "server_ip_mismatch(expected={}, disk={})".format(expected.server_ip, disk_ips)
    if len(ip_matching) > 1:
        return None, "duplicate_cluster_domain={}(server_ip={}, count={})".format(
            expected.cluster_domain, expected.server_ip, len(ip_matching)
        )
    return ip_matching[0], None


def compare_dbmon_servers_findings(
    yaml_conf: Optional[Dict[str, Any]],
    expected: ExpectedServerItem,
    *,
    host_expected_domains: Optional[Iterable[str]] = None,
    checker_config: Optional[Dict] = None,
) -> List[Tuple[str, str]]:
    """Compare dbmon-config.yaml servers[] against expected topology with per-item severities."""
    if not isinstance(yaml_conf, dict):
        return []
    enabled = {sub for sub in SERVER_SUBITEMS if is_item_enabled("servers.{}".format(sub), checker_config)}
    if not enabled:
        return []

    raw_servers = yaml_conf.get("servers")
    if not isinstance(raw_servers, list):
        return [(SEVERITY_ABNORMAL, "servers_missing_or_invalid")]

    rules = merge_field_rules((checker_config or {}).get("field_rules"))
    issues: List[Tuple[str, str]] = []
    if (enabled - {"orphan"}) or is_item_enabled("servers.present", checker_config):
        entry, select_err = _select_server_entry(raw_servers, expected)
        if select_err:
            issues.append((SEVERITY_ABNORMAL, select_err))
        elif entry is not None:
            issues.extend(_compare_server_entry(entry, expected, enabled, rules=rules))

    if "orphan" in enabled and host_expected_domains is not None:
        expected_set = {str(d).strip() for d in host_expected_domains if str(d).strip()}
        disk_domains = {
            str(item.get("cluster_domain") or "").strip()
            for item in raw_servers
            if isinstance(item, dict) and str(item.get("cluster_domain") or "").strip()
        }
        orphans = sorted(disk_domains - expected_set)
        if orphans:
            issues.append(
                (
                    resolve_item_severity("servers.orphan", rules),
                    "orphan_cluster_domains={}".format(orphans),
                )
            )
    return issues


def compare_dbmon_servers(
    yaml_conf: Optional[Dict[str, Any]],
    expected: ExpectedServerItem,
    *,
    host_expected_domains: Optional[Iterable[str]] = None,
    checker_config: Optional[Dict] = None,
) -> List[str]:
    """Compare dbmon-config.yaml servers[] against expected cluster topology and host domains."""
    return [
        msg
        for _sev, msg in compare_dbmon_servers_findings(
            yaml_conf,
            expected,
            host_expected_domains=host_expected_domains,
            checker_config=checker_config,
        )
    ]
