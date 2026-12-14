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

import "time"

const (
	appName     = "dbha-cli"
	shellPrompt = "dbha-cli> "

	cmdUseServers      = "servers"
	cmdUseSummary      = "summary"
	cmdUseSwitchQueue  = "switch-queue"
	cmdUseSwitchLog    = "switch-log"
	cmdUseStatus       = "status"
	cmdUseProbeVersion = "probe-version"
	cmdUseVersion      = "version"
	cmdUseShell        = "shell"
	cmdUseExit         = "exit"
	cmdUseNext         = "next"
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
	flagOutput          = "output"
	flagOutputShort     = "o"

	flagLimit        = "limit"
	flagCursor       = "cursor"
	flagAll          = "all"
	flagApp          = "app"
	flagIP           = "ip"
	flagPort         = "port"
	flagStart        = "start"
	flagEnd          = "end"
	flagSwID         = "sw-id"
	flagBkBizID      = "bk-biz-id"
	flagBkCloudID    = "bk-cloud-id"
	flagHarvestType  = "harvest-type"
	flagRaw          = "raw"
	flagActiveWithin = "active-within"
	flagSwitchWithin = "switch-within"
	flagVersion      = "version"
	flagList         = "list"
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
		"Run without a subcommand on a terminal, or run 'shell', to enter the interactive shell."

	cmdShortServers      = "List live HA servers (admin/analysis/receiver)"
	cmdShortSummary      = "Show an overview of HA servers, probe reports and recent switches"
	cmdShortSwitchQueue  = "List the switch queue of a business (Admin API)"
	cmdShortSwitchLog    = "Show the switch log of an instance"
	cmdShortStatus       = "Show the latest probe report of an instance"
	cmdShortProbeVersion = "Show probe versions in use"
	cmdShortVersion      = "Print version information of dbha-cli"
	cmdShortShell        = "Start the interactive shell"
	cmdShortExit         = "Exit the shell"
	cmdShortNext         = "Fetch the next page of the last paginated command"

	cmdLongSwitchLog = "With --sw-id the Admin switchlogs API is used (it requires --sw-id, --ip and --port).\n" +
		"Without --sw-id, t_db_switching_log is queried by --ip and --port with keyset pagination.\n" +
		"sw-id is the switch record uid shown by switch-queue; it differs from the string switch_id column."
	cmdLongProbeVersion = "By default probes are aggregated by version. --list lists every probe (machine) " +
		"with keyset pagination."
)

const (
	flagUsageConfig          = "config file path"
	flagUsageAdminEndpoint   = "Admin web address, e.g. http://127.0.0.1:50060"
	flagUsageAdminTimeout    = "Admin HTTP timeout, e.g. 30s"
	flagUsageStorageEndpoint = "storage MySQL address, e.g. 127.0.0.1:3306"
	flagUsageStorageUser     = "storage MySQL user"
	flagUsageStoragePassword = "storage MySQL password (prefer DBHACLI_STORAGE_PASSWORD)"
	flagUsageStorageTimeout  = "storage connect and query timeout, e.g. 10s"
	flagUsageOutput          = "output format: table or json"

	flagUsageLimit        = "items per page (1-1000)"
	flagUsageCursor       = "cursor returned by the previous page"
	flagUsageAll          = "fetch all pages and stream them (json becomes JSON Lines)"
	flagUsageApp          = "bk_biz_id of the business (required)"
	flagUsageIP           = "instance ip"
	flagUsagePort         = "instance port"
	flagUsageStart        = "only switches started after this RFC3339 time"
	flagUsageEnd          = "only switches finished before this RFC3339 time"
	flagUsageSwID         = "switch record uid from switch-queue; uses the Admin API"
	flagUsageBkBizID      = "filter by bk_biz_id"
	flagUsageBkCloudID    = "bk_cloud_id"
	flagUsageHarvestType  = "harvest type: default, heartbeat or repldelay"
	flagUsageRaw          = "include host and data JSON (json output)"
	flagUsageActiveWithin = "only count rows updated within this duration (0 means all)"
	flagUsageSummaryAct   = "window for counting a reporting instance as active"
	flagUsageSwitchWithin = "window for counting switches"
	flagUsageVersion      = "filter by probe version"
	flagUsageList         = "list every probe instead of aggregating by version"
)
