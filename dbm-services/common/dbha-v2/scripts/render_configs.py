#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2023 腾讯蓝鲸
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Render dbha-v2 etc/*.yaml from templates and an rc key-value file."""

from typing import Dict, List, Match, Optional, Tuple

import argparse
import re
import socket
import struct
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:
    # fcntl is Unix-only; on Windows the interface-ioctl fallback is unavailable,
    # so _get_iface_ipv4 degrades to returning None (the UDP-based primary path in
    # _guess_primary_ipv4 still works). This import guard does not affect Linux,
    # where fcntl imports normally and the ioctl fallback is preserved.
    fcntl = None

_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
_UNQUOTED_VALUE_PLACEHOLDER_RE = re.compile(r":\s*\{\{([A-Z0-9_]+)\}\}\s*(?:#.*)?$", re.MULTILINE)
_KEY_LINE_RE = re.compile(r"^([A-Z0-9_]+)=(.*)$")

# APM listen defaults (server: admin/receiver/analysis).
_DEFAULT_ADMIN_APM_LISTEN_PORT = 50080
_DEFAULT_RECEIVER_APM_LISTEN_PORT = 50081
_DEFAULT_ANALYSIS_APM_LISTEN_PORT = 50082

# receiver -> probe endpoint default.
_DEFAULT_RECEIVER_SOURCE_PROBE_PORT = 50052

# admin network ports.
_DEFAULT_ADMIN_GRPC_LISTEN_PORT = 50051
_DEFAULT_ADMIN_WEB_LISTEN_PORT = 50060

# probe install directory default (must match deploy.sh -t target).
_DEFAULT_PROBE_INSTALL_DIR = "/usr/local/dbha-v2"

# probe reporter local socket port default; "0" means unset -> probe falls back to
# the GSE domain socket at runtime (used by Windows probes to report via local TCP).
_DEFAULT_PROBE_REPORTER_LOCAL_SOCKET_PORT = "0"
_DEFAULT_ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT = "0"

# Periodic config sync defaults. "0s" leaves sync off, which is what a deployment upgraded from
# an rc predating these keys must keep doing: enabling it silently would start unattended
# rewrites of probe.yaml on every existing machine.
_DEFAULT_PROBE_ADMIN_SYNC_INTERVAL = "0s"
_DEFAULT_PROBE_ADMIN_BK_CLOUD_ID = "0"

# Collect and harvest fields added to probe.yaml when templates were merged or
# extended after existing deployments were rendered. An rc that omits a key keeps
# the previous effective behavior: 8 task goroutines, 10s host metric sampling,
# 3s/20s/10s MySQL timings, cluster id 0, empty endpoint accounts (without
# migrating legacy unused block-level PROBE_REDIS_PASSWORD), and a
# mysqlProxyAdmin block with no ports.
# A key the rc already sets, including an explicit blank, is left unchanged so
# unquoted blanks still fail the blank check instead of being rewritten.
_PROBE_HARVEST_FIELD_DEFAULTS = {
    "PROBE_COLLECT_TASK_GOROUTINES": "8",
    "PROBE_COLLECT_HOST_METRIC_INTERVAL": "10s",
    "PROBE_MYSQL_HEARTBEAT_INTERVAL": "3s",
    "PROBE_MYSQL_REPL_DELAY_INTERVAL": "20s",
    "PROBE_MYSQL_TIMEOUT": "10s",
    "PROBE_MYSQL_EP_CLUSTER_ID": "0",
    "PROBE_MYSQL_EP_USER": "",
    "PROBE_MYSQL_EP_PASSWORD": "",
    "PROBE_REDIS_EP_INSTANCE_ROLE": "",
    "PROBE_REDIS_EP_CLUSTER_ID": "0",
    "PROBE_REDIS_EP_USER": "",
    "PROBE_REDIS_EP_PASSWORD": "",
    "PROBE_MYSQL_PROXY_ADMIN_USER": "",
    "PROBE_MYSQL_PROXY_ADMIN_PASSWORD": "",
    "PROBE_MYSQL_PROXY_ADMIN_INTERVAL": "20s",
    "PROBE_MYSQL_PROXY_ADMIN_HEARTBEAT_INTERVAL": "3s",
    "PROBE_MYSQL_PROXY_ADMIN_REPL_DELAY_INTERVAL": "20s",
    "PROBE_MYSQL_PROXY_ADMIN_TIMEOUT": "5s",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PROTO": "tcp",
    "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_TYPE": "",
    "PROBE_MYSQL_PROXY_ADMIN_EP_MACHINE_TYPE": "",
    "PROBE_MYSQL_PROXY_ADMIN_EP_INSTANCE_ROLE": "",
    "PROBE_MYSQL_PROXY_ADMIN_EP_ACCESS_LAYER": "",
    "PROBE_MYSQL_PROXY_ADMIN_EP_IP": "127.0.0.1",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PORTS": "[]",
    "PROBE_MYSQL_PROXY_ADMIN_EP_ADMIN_PORTS": "[]",
    "PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_ID": "0",
    "PROBE_MYSQL_PROXY_ADMIN_EP_USER": "",
    "PROBE_MYSQL_PROXY_ADMIN_EP_PASSWORD": "",
}

# Admin metadata cache freshness defaults. Empty means the admin binary applies its own
# defaults (10m / 24h), so the rendered file does not pin values the code may revise.
_DEFAULT_ADMIN_PROBE_METADATA_CACHE_MAX_AGE = "10m"
_DEFAULT_ADMIN_PROBE_METADATA_TOMBSTONE_AGE = "24h"

# Default concurrent DBM metadata sync requests. Matches the analysis config default.
_DEFAULT_ANALYSIS_DBM_API_METADATA_CONCURRENCY = "4"

# workflow.readDbMetricOffsetDuration per-DB-type windows. Older rc files lack these keys; fill
# the defaults so an upgrade renders.
_READ_DB_METRIC_OFFSET_COMMON_KEY = "ANALYSIS_WORKFLOW_READ_DB_METRIC_OFFSET_DURATION_COMMON"
_READ_DB_METRIC_OFFSET_REDIS_KEY = "ANALYSIS_WORKFLOW_READ_DB_METRIC_OFFSET_DURATION_REDIS"
_DEFAULT_READ_DB_METRIC_OFFSET_COMMON = "-30s"
_DEFAULT_READ_DB_METRIC_OFFSET_REDIS = "-15s"

# Slower switch-related DBM APIs use an individual timeout. Existing rc files predate
# these keys; fill them so an upgrade renders instead of failing on missing placeholders.
_DBM_API_TIMEOUT_DEFAULTS = {
    "COMMON_DBM_API_SWAP_MYSQL_ROLE_TIMEOUT": "30s",
    "COMMON_DBM_API_SWAP_TENDIS_CLUSTER_TIMEOUT": "30s",
    "COMMON_DBM_API_DOMAIN_GET_TIMEOUT": "30s",
    "COMMON_DBM_API_DOMAIN_DELETE_TIMEOUT": "30s",
    "COMMON_DBM_API_CLB_DEREGISTER_TIMEOUT": "30s",
    "COMMON_DBM_API_POLARIS_UNBIND_TIMEOUT": "30s",
}

# receiver MySQL sink session binlog mode. Empty or missing rc values become server.
_DEFAULT_RECEIVER_SINK_MYSQL_BINLOG_MODE = "server"

# Receiver kafka batch and mysql sink tuning. Existing server rc files predate
# these keys. Filling them silently keeps upgrade renders from failing.
# batchSize is 50. The other values match the previous template literals and
# keep the previous runtime behavior. maxMessageAge had no literal; 1m matches
# the runtime treatment of 0.
_RECEIVER_TUNING_DEFAULTS = {
    "RECEIVER_SOURCE_KAFKA_MAX_MESSAGE_AGE": "1m",
    "RECEIVER_SOURCE_KAFKA_BATCH_SIZE": "50",
    "RECEIVER_SOURCE_KAFKA_BATCH_MAX_BYTES": "4194304",
    "RECEIVER_SOURCE_KAFKA_BATCH_LINGER": "0s",
    "RECEIVER_SOURCE_KAFKA_CHANNEL_BUFFER_SIZE": "256",
    "RECEIVER_SOURCE_KAFKA_MAX_PROCESSING_TIME": "1s",
    "RECEIVER_SINK_MYSQL_OMIT_DATA_DB_TYPES": '["mysql"]',
    "RECEIVER_SINK_MYSQL_BATCH_CHUNK_SIZE": "200",
    "RECEIVER_SINK_MYSQL_CHUNK_MAX_BYTES": "1048576",
    "RECEIVER_SINK_MYSQL_WRITE_RETRY_TIMEOUT": "30s",
    "RECEIVER_SINK_MYSQL_INTERPOLATE_PARAMS": "true",
    "RECEIVER_SINK_MYSQL_MAX_OPEN_CONNS": "0",
    "RECEIVER_SINK_MYSQL_MAX_IDLE_CONNS": "16",
    "RECEIVER_SINK_MYSQL_CONN_MAX_LIFETIME": "5m",
}

# Switch-time metadata cache status update defaults. Match config defaults; an rc written
# before these placeholders existed must still render.
_DEFAULT_ENABLE_CACHE_STATUS_SYNC = "true"
_DEFAULT_CACHE_STATUS_SYNC_TIMEOUT = "5s"

# Switch log handler defaults. Match config defaults; an rc written before these
# placeholders existed must still render.
_SWITCH_LOG_DEFAULTS = {
    "ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_SWITCH_LOG_OPEN_CHECK_TIMEOUT": "10s",
    "ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_SWITCH_LOG_BATCH_SIZE": "64",
    "ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_SWITCH_LOG_FLUSH_INTERVAL": "200ms",
    "ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_SWITCH_LOG_QUEUE_SIZE": "64000",
    "ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_SWITCH_LOG_CLOSE_TIMEOUT": "60s",
}

# analysis workflow.retention defaults. Values match DefaultRetentionConfig. An rc written
# before the retention placeholders existed would otherwise fail rendering.
_RETENTION_DEFAULTS = {
    "ANALYSIS_WORKFLOW_RETENTION_ENABLED": "true",
    "ANALYSIS_WORKFLOW_RETENTION_METADATA_RETENTION": "336h",
    "ANALYSIS_WORKFLOW_RETENTION_STATUS_RETENTION": "336h",
    "ANALYSIS_WORKFLOW_RETENTION_INTERVAL": "6h",
    "ANALYSIS_WORKFLOW_RETENTION_DRAIN_INTERVAL": "5m",
    "ANALYSIS_WORKFLOW_RETENTION_SCAN_WINDOW_ROWS": "20000",
    "ANALYSIS_WORKFLOW_RETENTION_MAX_ROWS_PER_ROUND": "10000",
    "ANALYSIS_WORKFLOW_RETENTION_BATCH_SIZE": "500",
    "ANALYSIS_WORKFLOW_RETENTION_BATCH_SLEEP": "200ms",
    "ANALYSIS_WORKFLOW_RETENTION_SCAN_TIMEOUT": "10s",
    "ANALYSIS_WORKFLOW_RETENTION_HEALTH_CHECK_TIMEOUT": "10s",
    "ANALYSIS_WORKFLOW_RETENTION_DELETE_TIMEOUT": "10s",
    "ANALYSIS_WORKFLOW_RETENTION_SLOW_DELETE_THRESHOLD": "1s",
    "ANALYSIS_WORKFLOW_RETENTION_ROUND_TIME_BUDGET": "60s",
    "ANALYSIS_WORKFLOW_RETENTION_METADATA_HEALTH_WINDOW": "10m",
    "ANALYSIS_WORKFLOW_RETENTION_STATUS_HEALTH_WINDOW": "5m",
    "ANALYSIS_WORKFLOW_RETENTION_STALL_ALERT_AFTER": "24h",
}

# IP detection and fallback.
_IP_DETECT_UDP_CONNECT_PORT = 80
_DEFAULT_LOOPBACK_IPV4 = "127.0.0.1"
_FALLBACK_NET_IFACE = "eth1"

# rc parsing helpers.
_YAML_FILE_SUFFIX = "_YAML_FILE"

_MODULE_SERVER = "server"
_MODULE_PROBE = "probe"
_MODULE_TEMPLATES = {
    _MODULE_SERVER: ("admin.yaml", "analysis.yaml", "receiver.yaml"),
    _MODULE_PROBE: ("probe.yaml",),
}

_PROBE_INSTALL_DIR_ALLOWED_RE = re.compile(r"^[A-Za-z0-9_./~-]+$")


def validate_probe_install_dir(install_dir: str) -> None:
    """Validate probe install directory; rules align with Go validateProbeWorkdir."""
    if ".." in install_dir:
        raise ValueError("path traversal")

    if not (
        install_dir.startswith("/")
        or install_dir.startswith("~")
        or install_dir.startswith(".")
    ):
        raise ValueError("invalid prefix")

    if not _PROBE_INSTALL_DIR_ALLOWED_RE.match(install_dir):
        raise ValueError("invalid character")


def parse_rc(content: str) -> Dict[str, str]:
    """Parse one KEY=value per line; quoted values must fit on a single line."""
    result: Dict[str, str] = {}

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _KEY_LINE_RE.match(stripped)
        if not m:
            continue

        key, rest = m.group(1), m.group(2).strip()
        if rest.startswith('"'):
            result[key] = _parse_double_quoted_line(rest)
        else:
            result[key] = _unescape_rc_value(rest)
    return result


def load_rc(path: Path) -> Dict[str, str]:
    return parse_rc(path.read_text(encoding="utf-8"))


def apply_admin_apm_listen_address_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """If ADMIN_APM_LISTEN_ADDRESS is unset or empty, set http://<primary IPv4>:50080."""
    _apply_apm_listen_address_default(
        values, ip_detect_host,
        key="ADMIN_APM_LISTEN_ADDRESS",
        port=_DEFAULT_ADMIN_APM_LISTEN_PORT,
    )


def apply_receiver_apm_listen_address_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """If RECEIVER_APM_LISTEN_ADDRESS is unset or empty, set http://<primary IPv4>:50081."""
    _apply_apm_listen_address_default(
        values, ip_detect_host,
        key="RECEIVER_APM_LISTEN_ADDRESS",
        port=_DEFAULT_RECEIVER_APM_LISTEN_PORT,
    )


def apply_analysis_apm_listen_address_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """If ANALYSIS_APM_LISTEN_ADDRESS is unset or empty, set http://<primary IPv4>:50082."""
    _apply_apm_listen_address_default(
        values, ip_detect_host,
        key="ANALYSIS_APM_LISTEN_ADDRESS",
        port=_DEFAULT_ANALYSIS_APM_LISTEN_PORT,
    )


def apply_detector_check_probe_process_cmd_default(values: Dict[str, str]) -> None:
    """Fill PROBE_INSTALL_DIR and ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD when unset."""
    install_dir = values.get("PROBE_INSTALL_DIR", "").strip() or _DEFAULT_PROBE_INSTALL_DIR
    try:
        validate_probe_install_dir(install_dir)
    except ValueError as exc:
        sys.stderr.write("invalid PROBE_INSTALL_DIR, errmsg: {}\n".format(exc))
        sys.exit(1)

    if not values.get("PROBE_INSTALL_DIR", "").strip():
        values["PROBE_INSTALL_DIR"] = install_dir
    if not values.get("ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD", "").strip():
        values["ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD"] = (
            "cd {} && ./bin/dbha-probe health -j".format(install_dir)
        )


def warn_scan_whitelist_without_api(values: Dict[str, str]) -> bool:
    """Warn when the scan whitelist is on but the DBHA v1 whitelist API is empty.

    An empty switch renders as YAML null, which keeps the analysis default (true).
    Rendering continues; analysis refuses to start with this combination.
    Returns True when the warning was written.
    """
    switch = values.get("ANALYSIS_WORKFLOW_ENABLE_WHITE_LIST_FOR_SCAN", "").strip().lower()
    if switch not in ("", "true"):
        return False
    if values.get("COMMON_DBHAV1_API_BLACK_WHITELIST_GET_API", "").strip():
        return False

    sys.stderr.write(
        "warning: COMMON_DBHAV1_API_BLACK_WHITELIST_GET_API is empty while "
        "ANALYSIS_WORKFLOW_ENABLE_WHITE_LIST_FOR_SCAN is true, analysis will refuse to start; "
        "set the api or set the scan switch to false\n"
    )
    return True


def apply_probe_reporter_local_socket_port_default(values: Dict[str, str]) -> None:
    """Inject a default of "0" for PROBE_REPORTER_LOCAL_SOCKET_PORT when the rc omits it.

    probe.yaml is a shared Linux/Windows template that now references this
    placeholder. Existing Linux rc files predate the key; without a default the
    placeholder would stay unrendered and render_configs.py would treat it as an
    undefined placeholder and exit 1, breaking upgrades of existing deployments.
    Injecting "0" (meaning unset -> runtime falls back to the domain socket) keeps
    Linux behavior unchanged while allowing Windows rc files to set a real port.
    """
    if not values.get("PROBE_REPORTER_LOCAL_SOCKET_PORT", "").strip():
        values["PROBE_REPORTER_LOCAL_SOCKET_PORT"] = _DEFAULT_PROBE_REPORTER_LOCAL_SOCKET_PORT


def apply_receiver_sink_mysql_binlog_mode_default(values: Dict[str, str]) -> None:
    """Inject server for RECEIVER_SINK_MYSQL_BINLOG_MODE when the rc omits it.

    receiver.yaml now references this placeholder. Existing server rc
    files predate the key; without a default the placeholder would stay
    unrendered and render_configs.py would treat it as an undefined placeholder
    and exit 1, breaking upgrades. Injecting server matches the receiver
    runtime default and leaves session binlog settings unchanged.
    stderr still reports the fill so operators can see the key was absent.
    """
    if not values.get("RECEIVER_SINK_MYSQL_BINLOG_MODE", "").strip():
        values["RECEIVER_SINK_MYSQL_BINLOG_MODE"] = _DEFAULT_RECEIVER_SINK_MYSQL_BINLOG_MODE
        sys.stderr.write(
            "RECEIVER_SINK_MYSQL_BINLOG_MODE not set, using server\n"
        )


def apply_receiver_tuning_defaults(values: Dict[str, str]) -> None:
    """Fill receiver kafka and mysql sink tuning placeholders when the rc omits them.

    receiver.yaml now references these placeholders. Existing server rc files predate
    the keys; without defaults the placeholders would stay unrendered and
    render_configs.py would exit 1. batchSize is filled as 50. The other values
    match the previous template literals, except maxMessageAge, which the receiver
    treats as 1m when unset.
    A key the rc already sets is left unchanged, and nothing is written to stderr.
    """
    for key, default in _RECEIVER_TUNING_DEFAULTS.items():
        if not values.get(key, "").strip():
            values[key] = default


def apply_probe_harvest_field_defaults(values: Dict[str, str]) -> None:
    """Fill collect and harvest placeholders added to probe.yaml when the rc omits them.

    Existing probe rc files predate these keys. Without a default the placeholder
    stays unrendered and render_configs.py exits 1. Filled values match
    dbha-v2.probe.rc.example and pre-merge probe.yaml literals. A key the rc
    already sets, including an explicit blank, is left unchanged, and nothing is
    written to stderr.
    """
    for key, default in _PROBE_HARVEST_FIELD_DEFAULTS.items():
        if key not in values:
            values[key] = default


def apply_probe_health_disk_write_dirs_default(values: Dict[str, str]) -> None:
    """Inject a default of "[]" for PROBE_HEALTH_DISK_WRITE_DIRS when the rc omits it.

    probe.yaml now references this placeholder for the health disk-write check.
    Existing probe rc files predate the key; without a default the placeholder
    would stay unrendered and render_configs.py would treat it as an undefined
    placeholder and exit 1, breaking upgrades of existing deployments. Injecting
    "[]" keeps existing probe configs valid.
    """
    if not values.get("PROBE_HEALTH_DISK_WRITE_DIRS", "").strip():
        values["PROBE_HEALTH_DISK_WRITE_DIRS"] = "[]"


def apply_admin_probe_health_disk_write_dirs_default(values: Dict[str, str]) -> None:
    """Inject a default of "[]" for AD's probeHealth.diskWriteDirs when the rc omits it.

    admin.yaml now references ADMIN_PROBE_HEALTH_DISK_WRITE_DIRS for the
    probeHealth.diskWriteDirs block returned to probe via GetProbeConfig.
    Existing server rc files predate the key; without a default the placeholder
    would stay unrendered and render_configs.py would treat it as an undefined
    placeholder and exit 1, breaking upgrades of existing deployments. Injecting
    "[]" keeps existing server configs valid, consistent with
    the probe-side apply_probe_health_disk_write_dirs_default behavior.
    """
    if not values.get("ADMIN_PROBE_HEALTH_DISK_WRITE_DIRS", "").strip():
        values["ADMIN_PROBE_HEALTH_DISK_WRITE_DIRS"] = "[]"


def apply_admin_probe_gse_local_socket_port_default(values: Dict[str, str]) -> None:
    """Inject a default of "0" for ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT when the rc omits it.

    admin.yaml now references this placeholder for probe GSE defaults returned via
    GetProbeConfig. Existing server rc files predate the key; without a default the
    placeholder would stay unrendered and break upgrades of existing deployments.
    """
    if not values.get("ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT", "").strip():
        values["ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT"] = _DEFAULT_ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT


def apply_admin_probe_metadata_defaults(values: Dict[str, str]) -> None:
    """Fill the probeMetadata placeholders when the rc omits them.

    admin.yaml now carries a probeMetadata block. Server rc files written before it exists
    would leave the placeholders unrendered, which render_configs.py rejects, so an upgrade
    would fail on every existing deployment.
    """
    if not values.get("ADMIN_PROBE_METADATA_CACHE_MAX_AGE", "").strip():
        values["ADMIN_PROBE_METADATA_CACHE_MAX_AGE"] = _DEFAULT_ADMIN_PROBE_METADATA_CACHE_MAX_AGE
    if not values.get("ADMIN_PROBE_METADATA_TOMBSTONE_AGE", "").strip():
        values["ADMIN_PROBE_METADATA_TOMBSTONE_AGE"] = _DEFAULT_ADMIN_PROBE_METADATA_TOMBSTONE_AGE


def apply_analysis_retention_defaults(values: Dict[str, str]) -> None:
    """Fill workflow.retention placeholders when the rc omits them.

    analysis.yaml now carries a retention block. Server rc files written before it exists
    would leave the placeholders unrendered, which render_configs.py rejects, so an upgrade
    would fail on every existing deployment. Filled values match DefaultRetentionConfig.
    A key the rc already sets is left unchanged, and nothing is written to stderr.
    """
    for key, default in _RETENTION_DEFAULTS.items():
        if not values.get(key, "").strip():
            values[key] = default


def apply_analysis_metadata_sync_defaults(values: Dict[str, str]) -> None:
    """Fill the metadata sync concurrency placeholder when an old rc omits it."""
    if not values.get("ANALYSIS_WORKFLOW_DBM_API_METADATA_CONCURRENCY", "").strip():
        values["ANALYSIS_WORKFLOW_DBM_API_METADATA_CONCURRENCY"] = (
            _DEFAULT_ANALYSIS_DBM_API_METADATA_CONCURRENCY
        )


def apply_analysis_read_db_metric_offset_defaults(values: Dict[str, str]) -> None:
    """Fill the per-DB-type status look-back windows when an old rc omits them.

    A missing window gets its default; a key the rc already sets is left unchanged.
    """
    if not values.get(_READ_DB_METRIC_OFFSET_COMMON_KEY, "").strip():
        values[_READ_DB_METRIC_OFFSET_COMMON_KEY] = _DEFAULT_READ_DB_METRIC_OFFSET_COMMON
    if not values.get(_READ_DB_METRIC_OFFSET_REDIS_KEY, "").strip():
        values[_READ_DB_METRIC_OFFSET_REDIS_KEY] = _DEFAULT_READ_DB_METRIC_OFFSET_REDIS


def apply_dbm_api_timeout_defaults(values: Dict[str, str]) -> None:
    """Fill per-API DBM timeout placeholders when an old rc omits them."""
    for key, default in _DBM_API_TIMEOUT_DEFAULTS.items():
        if not values.get(key, "").strip():
            values[key] = default


def apply_cache_status_sync_defaults(values: Dict[str, str]) -> None:
    """Fill switchflow.common cache-status-sync keys when an old rc omits them."""
    if not values.get("ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_ENABLE_CACHE_STATUS_SYNC", "").strip():
        values["ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_ENABLE_CACHE_STATUS_SYNC"] = (
            _DEFAULT_ENABLE_CACHE_STATUS_SYNC
        )
    if not values.get("ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_CACHE_STATUS_SYNC_TIMEOUT", "").strip():
        values["ANALYSIS_WORKFLOW_SWITCHFLOW_COMMON_CACHE_STATUS_SYNC_TIMEOUT"] = (
            _DEFAULT_CACHE_STATUS_SYNC_TIMEOUT
        )


def apply_switch_log_defaults(values: Dict[str, str]) -> None:
    """Fill switchflow.common switch-log placeholders when an old rc omits them."""
    for key, default in _SWITCH_LOG_DEFAULTS.items():
        if not values.get(key, "").strip():
            values[key] = default


def apply_probe_admin_sync_defaults(values: Dict[str, str], ip_detect_host: str) -> None:
    """Fill the probe admin block placeholders when the rc omits them.

    The interval defaults to "0s", leaving periodic sync off: an existing deployment upgrading
    to this template must not silently start rewriting its probe.yaml. Endpoints default to
    empty for the same reason, since sync also requires at least one.
    """
    endpoints = values.get("PROBE_ADMIN_ENDPOINTS", "").strip()
    values["PROBE_ADMIN_ENDPOINTS"] = _format_yaml_endpoint_list(endpoints)

    if not values.get("PROBE_ADMIN_BK_CLOUD_ID", "").strip():
        values["PROBE_ADMIN_BK_CLOUD_ID"] = _DEFAULT_PROBE_ADMIN_BK_CLOUD_ID
    if not values.get("PROBE_ADMIN_SYNC_INTERVAL", "").strip():
        values["PROBE_ADMIN_SYNC_INTERVAL"] = _DEFAULT_PROBE_ADMIN_SYNC_INTERVAL
    if not values.get("PROBE_ADMIN_LOCAL_IP", "").strip():
        values["PROBE_ADMIN_LOCAL_IP"] = _guess_primary_ipv4(ip_detect_host)


def _format_yaml_endpoint_list(raw: str) -> str:
    """Turn a comma/space separated endpoint list into quoted YAML flow-sequence items."""
    items = [item for item in re.split(r"[,;\s]+", raw) if item]
    return ", ".join('"{}"'.format(item) for item in items)


def _apply_apm_listen_address_default(
    values: Dict[str, str], ip_detect_host: str, key: str, port: int,
) -> None:
    """Shared helper: fill http://<primary IPv4>:<port> when *key* is unset or empty.

    Also handles the ``:NNNN`` shorthand by prepending the detected IPv4 host.
    """
    raw = values.get(key, "").strip()
    if not raw:
        host = _guess_primary_ipv4(ip_detect_host)
        values[key] = "http://{}:{}".format(host, port)
        sys.stderr.write(
            "{} unset, using default listen, port: {}\n".format(key, port)
        )
        return

    # Support ":port" shorthand — auto-detect host (same as gRPC listen address).
    if raw.startswith(":") and raw[1:].isdigit():
        host = _guess_primary_ipv4(ip_detect_host)
        values[key] = "http://{}{}".format(host, raw)
        sys.stderr.write(
            "{} missing host, using detected address with port from rc\n".format(key)
        )


def apply_receiver_source_probe_endpoint_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """If RECEIVER_SOURCE_PROBE_ENDPOINT is unset or empty, set host:port for probe source."""
    raw = values.get("RECEIVER_SOURCE_PROBE_ENDPOINT", "").strip()
    if raw:
        return
    host = _guess_primary_ipv4(ip_detect_host)
    values["RECEIVER_SOURCE_PROBE_ENDPOINT"] = "{}:{}".format(host, _DEFAULT_RECEIVER_SOURCE_PROBE_PORT)
    sys.stderr.write(
        "RECEIVER_SOURCE_PROBE_ENDPOINT unset, using default endpoint, port: {}\n".format(
            _DEFAULT_RECEIVER_SOURCE_PROBE_PORT
        )
    )


def apply_admin_grpc_listen_address_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """Unset/empty, or ':port' only: fill host using same IPv4 detection as APM/probe defaults."""
    raw = values.get("ADMIN_GRPC_LISTEN_ADDRESS", "").strip()
    if not raw:
        host = _guess_primary_ipv4(ip_detect_host)
        values["ADMIN_GRPC_LISTEN_ADDRESS"] = "{}:{}".format(host, _DEFAULT_ADMIN_GRPC_LISTEN_PORT)
        sys.stderr.write(
            "ADMIN_GRPC_LISTEN_ADDRESS unset, using default listen, port: {}\n".format(
                _DEFAULT_ADMIN_GRPC_LISTEN_PORT
            )
        )
        return
    if raw.startswith(":") and raw[1:].isdigit():
        host = _guess_primary_ipv4(ip_detect_host)
        values["ADMIN_GRPC_LISTEN_ADDRESS"] = "{}{}".format(host, raw)
        sys.stderr.write(
            "ADMIN_GRPC_LISTEN_ADDRESS missing host, using detected address with port from rc\n"
        )


def apply_admin_web_listen_address_default(values: Dict[str, str], ip_detect_host: str) -> None:
    """If ADMIN_WEB_LISTEN_ADDRESS is unset or empty, set http://<primary IPv4>:50060."""
    _apply_apm_listen_address_default(
        values, ip_detect_host,
        key="ADMIN_WEB_LISTEN_ADDRESS",
        port=_DEFAULT_ADMIN_WEB_LISTEN_PORT,
    )


def render_template(template_text: str, values: Dict[str, str]) -> str:
    # Use regex one-pass substitution to avoid secondary expansion when a value
    # itself contains {{ANOTHER_KEY}} literals.
    return _PLACEHOLDER_RE.sub(lambda m: _placeholder_replace(m, values), template_text)


def find_missing_placeholders(text: str) -> List[str]:
    return sorted(set(_PLACEHOLDER_RE.findall(text)))


def find_blank_unquoted_placeholders(template_text: str, values: Dict[str, str]) -> List[str]:
    """Return sorted placeholder names that sit in unquoted YAML scalar/sequence slots and are blank in *values*."""
    blank = set()
    for key in _UNQUOTED_VALUE_PLACEHOLDER_RE.findall(template_text):
        if key in values and not values[key].strip():
            blank.add(key)
    return sorted(blank)


def try_parse_yaml(path: Path, text: str) -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        return

    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        sys.stderr.write(
            "yaml validation failed for {}, errmsg: {}\n".format(path.name, exc)
        )
        sys.exit(1)


_RECEIVER_SHARD_FILE_KEYS = (
    "RECEIVER_SOURCE_PROBE_SHARD_FILE",
    "RECEIVER_SOURCE_KAFKA_SHARD_FILE",
    "RECEIVER_SINK_MYSQL_SHARD_FILE",
)
_RECEIVER_SHARD_BLOCK_TOKENS = (
    "RECEIVER_SOURCE_PROBE_BLOCK",
    "RECEIVER_SOURCE_KAFKA_BLOCK",
    "RECEIVER_SINK_MYSQL_BLOCK",
)
_PROBE_SHARD_FILE_KEYS = (
    "PROBE_MYSQL_SHARD_FILE",
    "PROBE_REDIS_SHARD_FILE",
)
_PROBE_SHARD_BLOCK_TOKENS = (
    "PROBE_MYSQL_SHARD_BLOCK",
    "PROBE_REDIS_SHARD_BLOCK",
)
_PROBE_REDIS_START_MARKER = "# dbha:redis-harvester-start"
_PROBE_REDIS_END_MARKER = "# dbha:redis-harvester-end"


def reject_yaml_snippet_file_keys(values: Dict[str, str]) -> None:
    """Exit when an rc still sets any non-empty *_YAML_FILE key."""
    found = sorted(
        key for key in values if key.endswith(_YAML_FILE_SUFFIX) and values.get(key, "").strip()
    )
    if not found:
        return
    sys.stderr.write(
        "yaml snippet files are not supported, keys: {}; "
        "inline values into the template instead\n".format(", ".join(found))
    )
    sys.exit(1)


def reject_receiver_shard_file_keys(values: Dict[str, str]) -> None:
    """Exit when a server rc still points at a receiver shard file."""
    found = [key for key in _RECEIVER_SHARD_FILE_KEYS if values.get(key, "").strip()]
    if not found:
        return
    sys.stderr.write(
        "receiver shard files are not supported, keys: {}; "
        "receiver uses etc/templates/receiver.yaml only\n".format(", ".join(found))
    )
    sys.exit(1)


def reject_receiver_shard_blocks(template_name: str, template_text: str) -> None:
    """Exit when receiver.yaml still contains removed shard block placeholders."""
    found = [
        token for token in _RECEIVER_SHARD_BLOCK_TOKENS if "{{" + token + "}}" in template_text
    ]
    if not found:
        return
    sys.stderr.write(
        "receiver template still uses unsupported shard blocks, file: {}, blocks: {}\n".format(
            template_name, ", ".join(found)
        )
    )
    sys.exit(1)


def reject_probe_shard_file_keys(values: Dict[str, str]) -> None:
    """Exit when a probe rc still points at a probe shard file."""
    found = [key for key in _PROBE_SHARD_FILE_KEYS if values.get(key, "").strip()]
    if not found:
        return
    sys.stderr.write(
        "probe shard files are not supported, keys: {}; "
        "probe uses etc/templates/probe.yaml only\n".format(", ".join(found))
    )
    sys.exit(1)


def reject_probe_shard_blocks(template_name: str, template_text: str) -> None:
    """Exit when probe.yaml still contains removed shard block placeholders."""
    found = [
        token for token in _PROBE_SHARD_BLOCK_TOKENS if "{{" + token + "}}" in template_text
    ]
    if not found:
        return
    sys.stderr.write(
        "probe template still uses unsupported shard blocks, file: {}, blocks: {}\n".format(
            template_name, ", ".join(found)
        )
    )
    sys.exit(1)


def apply_probe_redis_section(template_name: str, template_text: str, enabled: bool) -> str:
    """Unwrap or remove the marked harvester.redis section in probe.yaml."""
    lines = template_text.splitlines(True)
    starts = [idx for idx, line in enumerate(lines) if line.strip() == _PROBE_REDIS_START_MARKER]
    ends = [idx for idx, line in enumerate(lines) if line.strip() == _PROBE_REDIS_END_MARKER]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        sys.stderr.write(
            "probe template has missing or invalid redis harvester markers, file: {}\n".format(
                template_name
            )
        )
        sys.exit(1)

    start_idx, end_idx = starts[0], ends[0]
    if enabled:
        return "".join(lines[:start_idx] + lines[start_idx + 1 : end_idx] + lines[end_idx + 1 :])

    before = lines[:start_idx]
    after = lines[end_idx + 1 :]
    while before and not before[-1].strip() and after and not after[0].strip():
        before.pop()
    return "".join(before + after)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render dbha-v2 YAML configs from templates using an rc file.",
    )
    parser.add_argument(
        "--rc",
        type=Path,
        default=Path("etc/dbha-v2.rc"),
        help="rc file path (default: etc/dbha-v2.rc)",
    )
    parser.add_argument(
        "--template-dir",
        type=Path,
        default=Path("etc/templates"),
        help="directory with *.yaml templates (default: etc/templates)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("etc"),
        help="output directory for rendered YAML (default: etc)",
    )
    parser.add_argument(
        "--no-validate-yaml",
        action="store_true",
        help="skip PyYAML syntax check when PyYAML is installed",
    )
    parser.add_argument(
        "--ip-detect-udp-connect-host",
        required=True,
        metavar="HOST",
        help=(
            "host for the UDP connect trick when inferring primary outbound IPv4 "
            "(e.g. a reachable resolver or gateway)"
        ),
    )
    parser.add_argument(
        "--module",
        required=True,
        choices=(_MODULE_SERVER, _MODULE_PROBE),
        help=(
            "which module to render: 'server' renders admin/analysis/receiver, "
            "'probe' renders probe only"
        ),
    )
    args = parser.parse_args()

    if not args.rc.is_file():
        sys.stderr.write("rc file not found: {}\n".format(args.rc))
        sys.exit(1)

    if not args.template_dir.is_dir():
        sys.stderr.write("template-dir not found: {}\n".format(args.template_dir))
        sys.exit(1)

    values = load_rc(args.rc)
    ip_detect_host = args.ip_detect_udp_connect_host

    reject_yaml_snippet_file_keys(values)

    # Module-scoped validation and default injection: only touch the keys that
    # the selected module's templates actually consume.
    if args.module == _MODULE_SERVER:
        reject_receiver_shard_file_keys(values)
        apply_admin_apm_listen_address_default(values, ip_detect_host)
        apply_receiver_apm_listen_address_default(values, ip_detect_host)
        apply_analysis_apm_listen_address_default(values, ip_detect_host)
        apply_detector_check_probe_process_cmd_default(values)
        warn_scan_whitelist_without_api(values)
        apply_receiver_source_probe_endpoint_default(values, ip_detect_host)
        apply_admin_grpc_listen_address_default(values, ip_detect_host)
        apply_admin_web_listen_address_default(values, ip_detect_host)
        apply_admin_probe_gse_local_socket_port_default(values)
        apply_admin_probe_metadata_defaults(values)
        apply_admin_probe_health_disk_write_dirs_default(values)
        apply_analysis_retention_defaults(values)
        apply_analysis_metadata_sync_defaults(values)
        apply_analysis_read_db_metric_offset_defaults(values)
        apply_dbm_api_timeout_defaults(values)
        apply_receiver_sink_mysql_binlog_mode_default(values)
        apply_receiver_tuning_defaults(values)
        apply_cache_status_sync_defaults(values)
        apply_switch_log_defaults(values)
    else:
        reject_probe_shard_file_keys(values)
        apply_probe_reporter_local_socket_port_default(values)
        apply_probe_admin_sync_defaults(values, ip_detect_host)
        apply_probe_health_disk_write_dirs_default(values)
        apply_probe_harvest_field_defaults(values)

    selected_names = _MODULE_TEMPLATES[args.module]
    templates = [args.template_dir / name for name in selected_names]
    missing_templates = [str(p) for p in templates if not p.is_file()]
    if missing_templates:
        sys.stderr.write(
            "missing template files for module {}: {}\n".format(
                args.module, ", ".join(missing_templates)
            )
        )
        sys.exit(1)

    missing_report: List[str] = []
    blank_report: List[str] = []
    rendered_results: List[Tuple[Path, str]] = []
    for tpl in templates:
        text = tpl.read_text(encoding="utf-8")
        if args.module == _MODULE_SERVER and tpl.name == "receiver.yaml":
            reject_receiver_shard_blocks(tpl.name, text)
        if args.module == _MODULE_PROBE and tpl.name == "probe.yaml":
            reject_probe_shard_blocks(tpl.name, text)
            text = apply_probe_redis_section(tpl.name, text, _redis_shard_enabled(values))
            for token in find_blank_unquoted_placeholders(text, values):
                blank_report.append("{}: {}".format(tpl.name, token))
        rendered = render_template(text, values)
        for token in find_missing_placeholders(rendered):
            missing_report.append("{}: {}".format(tpl.name, token))
        rendered_results.append((args.out_dir / tpl.name, rendered))

    if missing_report:
        sys.stderr.write("undefined placeholders:\n")
        for line in missing_report:
            sys.stderr.write("  {}\n".format(line))
        sys.exit(1)

    if blank_report:
        sys.stderr.write("blank required placeholders:\n")
        for line in blank_report:
            sys.stderr.write("  {}\n".format(line))
        sys.exit(1)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for out_path, rendered in rendered_results:
        out_path.write_text(rendered, encoding="utf-8")
        if not args.no_validate_yaml:
            try_parse_yaml(out_path, rendered)

def _guess_primary_ipv4(ip_detect_host: str) -> str:
    """Best-effort primary IPv4 (outbound route); fallback loopback."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((ip_detect_host, _IP_DETECT_UDP_CONNECT_PORT))
            addr, _ = sock.getsockname()
            return addr
        finally:
            sock.close()
    except OSError:
        iface_addr = _get_iface_ipv4(_FALLBACK_NET_IFACE)
        return iface_addr if iface_addr else _DEFAULT_LOOPBACK_IPV4


def _get_iface_ipv4(ifname: str) -> Optional[str]:
    """Return IPv4 for interface *ifname* (Linux ioctl); None if unavailable."""
    if fcntl is None:
        return None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            ifreq = struct.pack("256s", ifname.encode("utf-8")[:15])
            res = fcntl.ioctl(sock.fileno(), 0x8915, ifreq)  # SIOCGIFADDR
            return socket.inet_ntoa(res[20:24])
        finally:
            sock.close()
    except OSError:
        return None


def _unescape(raw: str, stop_at_quote: bool = False) -> Tuple[str, int]:
    """Unescape \\n \\t \\" \\\\ in *raw*.

    When *stop_at_quote* is True, parsing stops at the first unescaped ``"``;
    returns ``(unescaped_text, index_of_closing_quote)``.
    When False, the entire string is consumed and *index* equals ``len(raw)``.
    """
    escape_map = {
        "n": "\n",
        "t": "\t",
        "\\": "\\",
        '"': '"',
    }

    out: List[str] = []
    i = 0

    while i < len(raw):
        c = raw[i]
        if stop_at_quote and c == '"':
            return "".join(out), i

        if c == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt in escape_map:
                out.append(escape_map[nxt])
                i += 2
                continue
            # Unknown escape: keep the backslash verbatim, and let the next char
            # be processed in the next iteration (same behavior as before).
            out.append("\\")
            i += 1
            continue

        out.append(c)
        i += 1
    return "".join(out), i


def _unescape_rc_value(raw: str) -> str:
    """Unescape \\n \\t \\" \\\\ inside an rc value body (no outer quotes)."""
    text, _ = _unescape(raw)
    return text


def _parse_double_quoted_line(s: str) -> str:
    """Parse a full line value that starts with ``"``; ends at last unescaped ``"``."""
    if not s.startswith('"'):
        return _unescape_rc_value(s)
    text, end = _unescape(s[1:], stop_at_quote=True)
    # end is relative to s[1:], so actual index in s is end + 1
    close_idx = end + 1
    if close_idx != len(s) - 1:
        raise ValueError("unexpected characters after closing quote")
    return text


def _redis_shard_enabled(values: Dict[str, str]) -> bool:
    """When false, omit harvester.redis from probe.yaml. Value must be set in rc."""
    raw = values.get("PROBE_REDIS_SHARD_ENABLED", "").strip()
    if not raw:
        sys.stderr.write("missing rc key: PROBE_REDIS_SHARD_ENABLED\n")
        sys.exit(1)

    v = raw.lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False

    sys.stderr.write(
        "invalid rc value for PROBE_REDIS_SHARD_ENABLED, value: {}; "
        "use 1, true, yes, on, 0, false, no, or off\n".format(raw)
    )
    sys.exit(1)


def _placeholder_replace(m: Match, values: Dict[str, str]) -> str:
    key = m.group(1)
    return values[key] if key in values else m.group(0)


if __name__ == "__main__":
    main()
