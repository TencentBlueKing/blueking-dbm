/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

// Package main implements the dbha-cli command-line entrypoint.
package main

import (
	"time"

	"dbm-services/common/dbha-v2/internal/cli/handler"
)

const (
	appName = "dbha-cli"

	cmdUseServers      = "servers"
	cmdUseSummary      = "summary"
	cmdUseSwitchQueue  = "switch-queue"
	cmdUseSwitchLog    = "switch-log"
	cmdUseStatus       = "status"
	cmdUseProbeVersion = "probe-version"
	cmdUseVersion      = "version"
)

const (
	flagConfig          = "config"
	flagConfigShort     = "c"
	flagAdminEndpoint   = "admin-endpoint"
	flagAdminTimeout    = "admin-timeout"
	flagStorageEndpoint = "storage-endpoint"
	flagStorageUser     = "storage-user"
	flagStoragePassword = "storage-password"
	flagStorageTimeout  = "storage-timeout"
	flagTimezone        = "timezone"
	flagOutput          = "output"
	flagOutputShort     = "o"

	flagLimit        = "limit"
	flagCursor       = "cursor"
	flagAll          = "all"
	flagNoPager      = "no-pager"
	flagApp          = "app"
	flagIP           = "ip"
	flagPort         = "port"
	flagStart        = "start"
	flagEnd          = "end"
	flagSwID         = "sw-id"
	flagUID          = "uid"
	flagCluster      = "cluster"
	flagClusterID    = "cluster-id"
	flagLevel        = "level"
	flagActionScope  = "action-scope"
	flagBkBizID      = "bk-biz-id"
	flagBkCloudID    = "bk-cloud-id"
	flagHarvestType  = "harvest-type"
	flagRaw          = "raw"
	flagActiveWithin = "active-within"
	flagSwitchWithin = "switch-within"
	flagVersion      = "version"
	flagList         = "list"
	flagLike         = "like"
)

const (
	defaultSummaryActiveWithin = 5 * time.Minute
	defaultSummarySwitchWithin = 24 * time.Hour
	defaultProbeActiveWithin   = time.Hour
)

const (
	cmdShortRoot = "DBHA v2 status inspection tool"
	cmdLongRoot  = "Inspect dbha-v2: HA servers, switch queue and logs, probe reports and probe versions.\n" +
		"Admin Web APIs are used when available; otherwise the HA storage MySQL is queried read-only.\n" +
		"Run a subcommand directly to inspect the target cluster or instance."

	cmdShortServers      = "List live HA servers (admin/analysis/receiver)"
	cmdShortSummary      = "Show an overview of HA servers, probe reports and recent switches"
	cmdShortSwitchQueue  = "List recent switches, or one business via the Admin API"
	cmdShortSwitchLog    = "List recent switch logs, or the log of one instance"
	cmdShortStatus       = "List recent probe reports, or one instance"
	cmdShortProbeVersion = "Show probe versions in use"
	cmdShortVersion      = "Print version information of dbha-cli"

	cmdLongSwitchQueue = cmdShortSwitchQueue + ".\n" +
		"Snapshots expand to instance rows. --all stops at 100000 rows.\n" +
		"Resume with --cursor, with or without --all. A new --limit applies after the interrupted page.\n" +
		"Admin may stop early on empty snapshots. Missing start or finish times display the current time."
	cmdLongSwitchLog = "--sw-id is the string switch_id. --uid is the integer snapshot id shown as UID " +
		"by switch-queue.\n" +
		"With --uid, --ip and --port, and no other filter, the Admin switchlogs API is used.\n" +
		"Any other filter queries t_db_switching_log read-only. A numeric --sw-id is not a snapshot id."
	cmdLongProbeVersion = "By default probes are aggregated by version. --list lists every probe (machine) " +
		"with keyset pagination."
	cmdPagerHelp = "\n\nOn interactive terminals, paged tables open a viewer if more pages exist or rows overflow.\n" +
		"Enter scrolls one screen, then advances at the bottom. PageUp/PageDown scroll within a page.\n" +
		"Left/Up: previous page; Right/Down: next page; Home: first page; r: retry; q: quit.\n" +
		"Resume from the current page start, or the next page at the bottom. Cursors are not encrypted.\n" +
		"Use --no-pager for scripts attached to a terminal. JSON and --all never open the viewer."
)

const (
	flagUsageConfig          = "config file path"
	flagUsageAdminEndpoint   = "Admin web address, e.g. http://127.0.0.1:50060"
	flagUsageAdminTimeout    = "Admin HTTP timeout, e.g. 30s"
	flagUsageStorageEndpoint = "storage MySQL address, e.g. 127.0.0.1:3306"
	flagUsageStorageUser     = "storage MySQL user"
	flagUsageStoragePassword = "storage MySQL password (prefer DBHACLI_STORAGE_PASSWORD)"
	flagUsageStorageTimeout  = "storage connect and query timeout, e.g. 10s"
	flagUsageTimezone        = "time zone name (IANA), e.g. Asia/Shanghai; defaults to host local time zone"
	flagUsageOutput          = "output format: table or json"

	flagUsageLimit = "items per page (1-1000); defaults to terminal-height adaptive size in interactive table mode, " +
		"otherwise defaults to 10"
	flagUsageCursor       = "cursor from the previous page; refetch when an old cursor cannot resume"
	flagUsageAll          = "fetch all pages and stream them, at most 100000 rows; json becomes JSON Lines"
	flagUsageNoPager      = "disable the interactive table viewer"
	flagUsageApp          = "bk_biz_id; omit to query storage, or pass a positive id for Admin"
	flagUsageIP           = "instance ip; narrows the default list"
	flagUsagePort         = "instance port; narrows the default list"
	flagUsageStart        = "only switches started after this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageEnd          = "only switches finished before this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageSwID         = "string switch_id (SWITCH_ID column); not the integer snapshot id"
	flagUsageUID          = "snapshot id (switch-queue UID); with --ip, --port and no other filter uses Admin"
	flagUsageCluster      = "cluster name"
	flagUsageClusterID    = "cluster id; 0 means unset"
	flagUsageLevel        = "log level: info, warn, error, fail or success"
	flagUsageActionScope  = "action scope: cluster, host or db_instance"
	flagUsageLogStart     = "only log lines created at or after this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageLogEnd       = "only log lines created before this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageStatusStart  = "only status rows reported at or after this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageStatusEnd    = "only status rows reported before this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageProbeStart   = "only probe reports reported at or after this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageProbeEnd     = "only probe reports reported before this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageSummaryStart = "count active reports and switches at or after this RFC3339 time, e.g. " +
		handler.FilterTimeExamples
	flagUsageSummaryEnd = "count active reports and switches before this RFC3339 time, e.g. " +
		handler.FilterTimeExamples
	flagUsageServerStart  = "only HA servers started at or after this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageServerEnd    = "only HA servers started before this RFC3339 time, e.g. " + handler.FilterTimeExamples
	flagUsageBkBizID      = "filter by bk_biz_id"
	flagUsageBkCloudID    = "filter by bk_cloud_id (including 0); omit to include all clouds"
	flagUsageHarvestType  = "harvest type: default, heartbeat or repldelay"
	flagUsageRaw          = "include host and data JSON; requires both --ip and --port"
	flagUsageActiveWithin = "only count rows updated within this duration (0 means all)"
	flagUsageSummaryAct   = "window for counting a reporting instance as active (0 means all)"
	flagUsageSwitchWithin = "window for counting switches"
	flagUsageVersion      = "filter by probe version"
	flagUsageList         = "list every probe instead of aggregating by version"
	flagUsageStatusLike   = "case-insensitive match on status fields; updated_at excludes the time zone"
	flagUsageProbeLike    = "case-insensitive substring match on all probe-version output fields"
	flagUsageLogLike      = "case-insensitive match on log fields; created_time excludes the time zone"
	flagUsageQueueLike    = "case-insensitive substring match on switch-queue fields except switch_version"
	flagUsageServerLike   = "case-insensitive substring match on all servers output fields"
)
