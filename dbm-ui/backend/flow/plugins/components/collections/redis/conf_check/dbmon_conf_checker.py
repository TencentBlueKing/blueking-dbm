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
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from django.conf import settings
from django.utils.translation import gettext as _

from backend import env
from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName
from backend.configuration.models.system import SystemSettings
from backend.db_meta.enums import ClusterType, InstanceStatus
from backend.db_meta.models import Cluster, ProxyInstance, StorageInstance
from backend.db_report.enums import ReportStateType
from backend.db_services.redis.util import is_seg_range_shard_type
from backend.flow.consts import DEFAULT_DB_MODULE_ID, ConfigTypeEnum, DirEnum
from backend.flow.utils.redis.redis_proxy_util import get_twemproxy_cluster_server_shards

from .base import BaseConfChecker, CheckTarget, ConfCheckResult
from .dbmon_conf_parse import (
    DbmonHostData,
    ExpectedServerItem,
    active_dbconfig_files,
    compare_dbmon_global_findings,
    compare_dbmon_servers_findings,
    evaluate_runtime_findings,
    needs_any_global_check,
    needs_bkm_report,
    needs_orphan_domains,
    needs_server_shards,
    parse_dbmon_host_block,
    resolve_expected_dbmon_global,
)
from .registry import redis_conf_checker
from .script_templates import DBMON_CONF_DEFAULT_PORT, build_dbmon_conf_check_snippet
from .storage_conf_parse import SEVERITY_ABNORMAL, SEVERITY_WARNING, resolve_row_severity

logger = logging.getLogger("flow")

MAX_WORKERS = getattr(settings, "CONCURRENT_NUMBER", 10)
MAX_DRIFTS_IN_MSG = 20
DBMON_CTX_KEY = "dbmon_ctx"
HOST_DOMAINS_KEY = "host_expected_domains"
HOST_DOMAINS_ERR_KEY = "host_expected_domains_error"


@dataclass
class DbmonClusterContext:
    cluster_id: int
    bk_biz_id: int
    bk_cloud_id: int
    cluster_domain: str
    cluster_name: str
    cluster_type: str
    dbconfigs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    dbconfig_errors: Dict[str, str] = field(default_factory=dict)
    bkm_dbm_report: Optional[Dict[str, Any]] = None
    bkm_report_error: str = ""
    server_shards_by_ip: Dict[str, Dict[str, str]] = field(default_factory=dict)
    shards_error: str = ""


def query_dbmon_conf_item(cluster: Cluster, conf_file: str) -> Dict[str, Any]:
    """Query one cluster-level dbmon config file (fullbackup/binlogbackup/...)."""
    resp = DBConfigApi.query_conf_item(
        params={
            "bk_biz_id": str(cluster.bk_biz_id),
            "level_name": LevelName.CLUSTER,
            "level_value": cluster.immute_domain,
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "conf_file": conf_file,
            "conf_type": ConfigTypeEnum.Config,
            "namespace": cluster.cluster_type,
            "format": FormatType.MAP,
        }
    )
    return dict((resp or {}).get("content") or {})


def _load_host_expected_domains(host_keys: Set[Tuple[int, str]]) -> Dict[Tuple[int, str], Set[str]]:
    """Query all RUNNING storage and proxy cluster domains on the batch's storage hosts."""
    domains_by_host: Dict[Tuple[int, str], Set[str]] = {hk: set() for hk in host_keys}
    host_ips = sorted({ip for _cloud, ip in host_keys})
    if not host_ips:
        return domains_by_host

    for model in (StorageInstance, ProxyInstance):
        for cloud_id, ip, domain in model.objects.filter(
            machine__ip__in=host_ips, status=InstanceStatus.RUNNING
        ).values_list("machine__bk_cloud_id", "machine__ip", "cluster__immute_domain"):
            if ip and domain and (cloud_id, ip) in domains_by_host:
                domains_by_host[(cloud_id, ip)].add(domain)
    return domains_by_host


def _populate_dbconfigs(clusters: List[Cluster], contexts: Dict[int, DbmonClusterContext], files: List[str]) -> None:
    if not files:
        return
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {
            executor.submit(query_dbmon_conf_item, cluster, conf_file): (cluster, conf_file)
            for cluster in clusters
            for conf_file in files
        }
        for future in as_completed(future_map):
            cluster, conf_file = future_map[future]
            try:
                contexts[cluster.id].dbconfigs[conf_file] = future.result()
            except Exception as e:  # pylint: disable=broad-except
                logger.error("dbmon_conf dbconfig(%s) query failed for %s: %s", conf_file, cluster.immute_domain, e)
                contexts[cluster.id].dbconfig_errors[conf_file] = str(e)


def load_dbmon_contexts(
    targets: List[CheckTarget], checker_config: Optional[Dict] = None
) -> Tuple[Dict[int, DbmonClusterContext], Optional[Dict[Tuple[int, str], Set[str]]], str]:
    """Load only the dbconfig files and db_meta topology required by active dbmon_conf checks."""
    clusters = list(Cluster.objects.filter(id__in={t.cluster_id for t in targets})) if targets else []
    if not clusters:
        return {}, None, ""

    bkm_report, bkm_err = None, ""
    if needs_bkm_report(checker_config):
        try:
            raw_bkm = SystemSettings.get_setting_value(key="BKM_DBM_REPORT", default=None)
            if isinstance(raw_bkm, dict):
                bkm_report = raw_bkm
            else:
                bkm_err = "invalid_or_missing_BKM_DBM_REPORT"
        except Exception as e:  # pylint: disable=broad-except
            logger.error("dbmon_conf BKM_DBM_REPORT query failed: %s", e)
            bkm_err = str(e)

    contexts = {
        c.id: DbmonClusterContext(
            cluster_id=c.id,
            bk_biz_id=c.bk_biz_id,
            bk_cloud_id=c.bk_cloud_id,
            cluster_domain=c.immute_domain,
            cluster_name=c.name,
            cluster_type=c.cluster_type,
            bkm_dbm_report=bkm_report,
            bkm_report_error=bkm_err,
        )
        for c in clusters
    }

    _populate_dbconfigs(clusters, contexts, sorted(active_dbconfig_files(checker_config)))

    if needs_server_shards(checker_config):
        for c in clusters:
            if not is_seg_range_shard_type(c.cluster_type):
                continue
            try:
                shards_map = get_twemproxy_cluster_server_shards(
                    bk_biz_id=c.bk_biz_id, cluster_id=c.id, other_to_master={}
                )
                contexts[c.id].server_shards_by_ip = {str(ip): dict(s) for ip, s in (shards_map or {}).items()}
            except Exception as e:  # pylint: disable=broad-except
                logger.error("dbmon_conf server_shards query failed for %s: %s", c.immute_domain, e)
                contexts[c.id].shards_error = str(e)

    host_domains: Optional[Dict[Tuple[int, str], Set[str]]] = None
    host_domains_error = ""
    if needs_orphan_domains(checker_config):
        try:
            host_domains = _load_host_expected_domains({(t.bk_cloud_id, t.ip) for t in targets})
            for t in targets:
                domain = t.extra.get("cluster_domain") or (
                    contexts[t.cluster_id].cluster_domain if t.cluster_id in contexts else ""
                )
                if domain:
                    host_domains.setdefault((t.bk_cloud_id, t.ip), set()).add(domain)
        except Exception as e:  # pylint: disable=broad-except
            logger.error("dbmon_conf host running domains query failed: %s", e)
            host_domains = None
            host_domains_error = str(e)

    return contexts, host_domains, host_domains_error


@redis_conf_checker
class DbmonConfChecker(BaseConfChecker):
    """Inspect storage-host bk-dbmon runtime, global dbmon-config.yaml sections, and servers[] topology."""

    name = "dbmon_conf"
    requires_host_script = True
    cluster_types = [
        ClusterType.TendisPredixyRedisCluster.value,
        ClusterType.TendisPredixyTendisplusCluster.value,
        ClusterType.TendisTwemproxyRedisInstance.value,
        ClusterType.TwemproxyTendisSSDInstance.value,
        ClusterType.TendisRedisInstance.value,
    ]

    def collect_targets(self, cluster) -> List[CheckTarget]:
        if "storageinstance_set" in getattr(cluster, "_prefetched_objects_cache", {}):
            storages = cluster.storageinstance_set.all()
        else:
            storages = cluster.storageinstance_set.select_related("machine").all()

        by_ip: Dict[str, List] = defaultdict(list)
        for inst in storages:
            if inst.status == InstanceStatus.RUNNING:
                by_ip[inst.machine.ip].append(inst)

        return [
            CheckTarget(
                cluster_id=cluster.id,
                bk_cloud_id=cluster.bk_cloud_id,
                ip=ip,
                port=DBMON_CONF_DEFAULT_PORT,
                extra={
                    "bk_biz_id": cluster.bk_biz_id,
                    "cluster_domain": cluster.immute_domain,
                    "cluster_name": cluster.name,
                    "cluster_type": cluster.cluster_type,
                    "meta_role": min(by_ip[ip], key=lambda item: item.port).instance_role,
                    "server_ports": sorted({inst.port for inst in by_ip[ip]}),
                },
            )
            for ip in sorted(by_ip)
        ]

    def host_script_snippet(self, targets_on_host: List[CheckTarget]) -> Optional[str]:
        return build_dbmon_conf_check_snippet(port=targets_on_host[0].port) if targets_on_host else None

    def prepare_evaluation(self, targets: List[CheckTarget], checker_config: Optional[Dict] = None) -> None:
        contexts, host_domains, host_domains_error = load_dbmon_contexts(targets, checker_config=checker_config)
        for target in targets:
            target.extra[DBMON_CTX_KEY] = contexts.get(target.cluster_id)
            if host_domains is not None:
                target.extra[HOST_DOMAINS_KEY] = host_domains.get((target.bk_cloud_id, target.ip))
            if host_domains_error:
                target.extra[HOST_DOMAINS_ERR_KEY] = host_domains_error

    def evaluate(
        self,
        target: CheckTarget,
        drs_result: Optional[str],
        host_block: Optional[Dict],
        checker_config: Optional[Dict] = None,
        drs_error: Optional[str] = None,
    ) -> List[ConfCheckResult]:
        data: DbmonHostData = parse_dbmon_host_block(host_block)
        ctx: Optional[DbmonClusterContext] = target.extra.get(DBMON_CTX_KEY)
        config = checker_config or {}

        findings: List[Tuple[str, str]] = []
        if data.collection_error:
            findings.append((SEVERITY_ABNORMAL, "[collect] {}".format(_("主机采集失败({})").format(data.collection_error))))
        else:
            if data.conf_error:
                findings.append((SEVERITY_ABNORMAL, "[collect] conf={}".format(data.conf_error)))
            findings.extend(evaluate_runtime_findings(data, config))
            if data.yaml_conf is not None:
                findings.extend(self._global_findings(data, ctx, config))
                findings.extend(self._servers_findings(target, data, ctx, config))

        if findings:
            row_sev = resolve_row_severity(sev for sev, _text in findings)
            has_mixed = row_sev == SEVERITY_ABNORMAL and any(sev == SEVERITY_WARNING for sev, _text in findings)
            rendered = [
                "[warn]{}".format(text) if (has_mixed and sev == SEVERITY_WARNING) else text for sev, text in findings
            ]
            if row_sev == SEVERITY_WARNING:
                state = ReportStateType.WARNING.value
                msg = _("存储主机 {} bk-dbmon配置预警: {}").format(target.address, "; ".join(rendered))
            else:
                state = ReportStateType.ABNORMAL.value
                msg = _("存储主机 {} bk-dbmon配置异常: {}").format(target.address, "; ".join(rendered))
            return [
                ConfCheckResult(
                    ip=target.ip,
                    port=target.port,
                    state=state,
                    msg=msg,
                )
            ]
        return [
            ConfCheckResult(
                ip=target.ip,
                port=target.port,
                state=ReportStateType.NORMAL.value,
                msg=_("存储主机 {} bk-dbmon配置一致: 进程/全局配置/servers拓扑检查通过").format(target.address),
            )
        ]

    @staticmethod
    def _global_findings(
        data: DbmonHostData, ctx: Optional[DbmonClusterContext], config: Dict[str, Any]
    ) -> List[Tuple[str, str]]:
        if not needs_any_global_check(config):
            return []
        if ctx is None:
            return [(SEVERITY_ABNORMAL, "[conf] {}".format(_("集群上下文缺失, 无法比对dbconfig")))]

        findings: List[Tuple[str, str]] = [
            (SEVERITY_ABNORMAL, "[conf] {}".format(_("dbconfig({})查询失败({})").format(cf, ctx.dbconfig_errors[cf])))
            for cf in sorted(active_dbconfig_files(config))
            if cf in ctx.dbconfig_errors
        ]
        if needs_bkm_report(config) and ctx.bkm_report_error:
            findings.append(
                (SEVERITY_ABNORMAL, "[conf] {}".format(_("BKM_DBM_REPORT查询失败({})").format(ctx.bkm_report_error)))
            )

        expected = resolve_expected_dbmon_global(
            ctx.dbconfigs,
            bkm_dbm_report=ctx.bkm_dbm_report,
            base_defaults={"agent_address": env.MYSQL_CROND_AGENT_ADDRESS, "beat_path": env.MYSQL_CROND_BEAT_PATH},
            keylife_stat_dir=DirEnum.REDIS_KEY_LIFE_DIR.value,
            checker_config=config,
        )
        drifts = compare_dbmon_global_findings(expected, data.yaml_conf, field_rules=config.get("field_rules"))
        abnormal_drifts = [msg for sev, msg in drifts if sev != SEVERITY_WARNING]
        warning_drifts = [msg for sev, msg in drifts if sev == SEVERITY_WARNING]
        budget = MAX_DRIFTS_IN_MSG
        if abnormal_drifts:
            shown = abnormal_drifts[:budget]
            budget -= len(shown)
            text = ", ".join(shown)
            if len(abnormal_drifts) > len(shown):
                text += " ... and {} more".format(len(abnormal_drifts) - len(shown))
            findings.append((SEVERITY_ABNORMAL, "[conf] {}".format(text)))
        if warning_drifts:
            shown = warning_drifts[:budget]
            if shown:
                text = ", ".join(shown)
                if len(warning_drifts) > len(shown):
                    text += " ... and {} more".format(len(warning_drifts) - len(shown))
            else:
                text = "{} more".format(len(warning_drifts))
            findings.append((SEVERITY_WARNING, "[conf] {}".format(text)))
        return findings

    @staticmethod
    def _servers_findings(
        target: CheckTarget, data: DbmonHostData, ctx: Optional[DbmonClusterContext], config: Dict[str, Any]
    ) -> List[Tuple[str, str]]:
        findings: List[Tuple[str, str]] = []
        eff_config = config
        if ctx is not None and ctx.shards_error and needs_server_shards(config):
            findings.append(
                (SEVERITY_ABNORMAL, "[servers] {}".format(_("server_shards查询失败({})").format(ctx.shards_error)))
            )
            excl = config.get("exclude") or []
            if isinstance(excl, str):
                excl = [x.strip() for x in excl.split(",") if x.strip()]
            eff_config = {**config, "exclude": list(excl) + ["servers.server_shards"]}

        extra = target.extra
        if extra.get(HOST_DOMAINS_ERR_KEY) and needs_orphan_domains(config):
            findings.append(
                (SEVERITY_ABNORMAL, "[servers] {}".format(_("主机运行集群列表查询失败({})").format(extra[HOST_DOMAINS_ERR_KEY])))
            )

        expected_item = ExpectedServerItem(
            cluster_domain=ctx.cluster_domain if ctx else str(extra.get("cluster_domain") or ""),
            bk_biz_id=str(ctx.bk_biz_id if ctx else extra.get("bk_biz_id", "")),
            bk_cloud_id=ctx.bk_cloud_id if ctx else target.bk_cloud_id,
            cluster_name=ctx.cluster_name if ctx else str(extra.get("cluster_name") or ""),
            cluster_type=ctx.cluster_type if ctx else str(extra.get("cluster_type") or ""),
            meta_role=str(extra.get("meta_role") or ""),
            server_ip=target.ip,
            server_ports=list(extra.get("server_ports") or []),
            server_shards=ctx.server_shards_by_ip.get(target.ip, {}) if ctx else {},
            cache_backup_mode=ctx.dbconfigs["fullbackup"].get("cache_backup_mode", "")
            if (ctx and "fullbackup" in ctx.dbconfigs)
            else None,
        )
        issues = compare_dbmon_servers_findings(
            data.yaml_conf,
            expected_item,
            host_expected_domains=extra.get(HOST_DOMAINS_KEY),
            checker_config=eff_config,
        )
        abnormal_issues = [msg for sev, msg in issues if sev != SEVERITY_WARNING]
        warning_issues = [msg for sev, msg in issues if sev == SEVERITY_WARNING]
        if abnormal_issues:
            findings.append((SEVERITY_ABNORMAL, "[servers] {}".format(", ".join(abnormal_issues))))
        if warning_issues:
            findings.append((SEVERITY_WARNING, "[servers] {}".format(", ".join(warning_issues))))
        return findings
