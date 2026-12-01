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

package probe

import (
	"dbm-services/common/dbha-v2/internal/probe/cmds"
	"dbm-services/common/dbha-v2/pkg/version"

	"github.com/spf13/cobra"
)

// VersionCmd is used to show the version of this process.
var VersionCmd = &cobra.Command{
	Use:   "version",
	Short: "Print Version Information",
	Run: func(cmd *cobra.Command, args []string) {
		version.Print("DBHA Probe")
	},
}

// HealthCmd is used to show the health information of this process.
var HealthCmd = &cobra.Command{
	Use:   "health",
	Short: "Show the health information of this process",
	RunE:  cmds.HealthCmdRunE,
}

// StartCmd is used to start this process in background (daemon mode).
var StartCmd = &cobra.Command{
	Use:   "start",
	Short: "Start this process.",
	RunE:  cmds.StartCmdRunE,
}

// DaemonStartCmd is used to start this process with a guard that restarts it on abnormal exit.
var DaemonStartCmd = &cobra.Command{
	Use:   "daemon-start",
	Short: "Start this process with guard (auto-restart on crash).",
	RunE:  cmds.DaemonStartCmdRunE,
}

// StopCmd is used to stop this process.
var StopCmd = &cobra.Command{
	Use:   "stop",
	Short: "Stop this process.",
	RunE:  cmds.StopCmdRunE,
}

// RestartCmd is used to restart this process.
var RestartCmd = &cobra.Command{
	Use:   "restart",
	Short: "Restart this process.",
	RunE:  cmds.RestartCmdRunE,
}

// ReloadCmd is used to reload this process.
var ReloadCmd = &cobra.Command{
	Use:   "reload",
	Short: "Reload this process.",
	RunE:  cmds.ReloadCmdRunE,
}

// GenConfigCmd is used to generate probe configuration file from admin server.
var GenConfigCmd = &cobra.Command{
	Use:   "gen-config",
	Short: "Generate probe configuration file from admin server.",
	RunE:  cmds.GenConfigCmdRunE,
}

// EnsureCmd ensures probe is running as guard+worker (for schtasks/crontab).
var EnsureCmd = &cobra.Command{
	Use:   "ensure",
	Short: "Ensure probe is running (chdir InstallRoot, lock, daemon-start if needed).",
	Long: "Intended for Scheduled Task / crontab. Does not register tasks. " +
		"Lock contention always exits 0, regardless of --from-cron.",
	RunE: cmds.EnsureCmdRunE,
}

// EnsureKeepaliveCmd ensures the keepalive ping process is running.
var EnsureKeepaliveCmd = &cobra.Command{
	Use:   "ensure-keepalive",
	Short: "Ensure keepalive ping process is running (for schtasks/crontab).",
	Long:  "Requires root flag --ping-http-addr. Chdirs to InstallRoot and takes a ensure lock. Use --from-cron for cron.",
	RunE:  cmds.EnsureKeepaliveCmdRunE,
}

// CollectPauseCmd temporarily stops collecting the given ports.
var CollectPauseCmd = &cobra.Command{
	Use:   "collect-pause [ports]",
	Short: "Temporarily stop collecting the given ports (host-only reporting until it expires).",
	Long: "Ports are positional. Separate them with spaces or commas; a semicolon works " +
		"too but the shell needs it quoted, so prefer spaces or commas in scripts. A dash " +
		"introduces an inclusive range, e.g. 3306 6379,6380 30000-30010. Without a port " +
		"every collected port is paused. A running probe applies the change on the next " +
		"collection round of each group; if it is not running, it applies on the next start.",
	RunE: cmds.CollectPauseCmdRunE,
}

// CollectResumeCmd resumes collecting the paused ports.
var CollectResumeCmd = &cobra.Command{
	Use:   "collect-resume [ports]",
	Short: "Resume collecting the paused ports.",
	Long: "Ports are positional and use the same syntax as collect-pause: separate them " +
		"with spaces or commas, quote a semicolon. Without a port every paused port is resumed.",
	RunE: cmds.CollectResumeCmdRunE,
}

func init() {
	registerGenConfigFlags()
	registerLocalGroupFlags()
	registerLocalOverlayFlags()

	CollectPauseCmd.Flags().Duration(
		"duration",
		cmds.DefaultPauseDuration,
		"How long the ports stay paused; a positive value with a unit, e.g. 100s, 10m, 1h "+
			"(default 10m; a bare number is rejected)",
	)
	CollectPauseCmd.Flags().Bool(
		"show",
		false,
		"Print the ports that are still paused and exit without changing anything",
	)

	EnsureCmd.Flags().BoolVar(&cmds.FromCron, "from-cron", false,
		"Kept for schtasks/crontab compatibility; currently does not change ensure behavior")
	EnsureKeepaliveCmd.Flags().BoolVar(&cmds.FromCron, "from-cron", false,
		"Invoked by schtasks/crontab; skip restart when keepalive is already running")
	// --ping-http-addr is the root persistent flag; ensure-keepalive reads it from the command line.
}

// registerGenConfigFlags registers the gen-config flags for fetching from admin and writing the file.
func registerGenConfigFlags() {
	GenConfigCmd.Flags().String("admin-endpoints", "",
		"Admin service endpoints, separated by ; (e.g. host1:port1;host2:port2)")
	GenConfigCmd.Flags().Uint64(cmds.FlagCloudID, 0, "Cloud ID (bk_cloud_id)")
	GenConfigCmd.Flags().String("local-ip", "", "Probe local IP address")
	GenConfigCmd.Flags().String(
		"local-ip-interface",
		"",
		"Preferred local interface name when auto-detecting --local-ip (default: use built-in default)",
	)
	GenConfigCmd.Flags().StringP("output", "o", "", "Output config file path (default: stdout)")
	GenConfigCmd.Flags().Duration(
		"timeout",
		cmds.DefaultGenConfigTimeout,
		"Timeout for fetching config from admin (non-positive falls back to default)",
	)
	GenConfigCmd.Flags().Duration(
		"lock-timeout",
		cmds.DefaultGenConfigLockTimeout,
		"Timeout for waiting the output config file lock (non-positive falls back to default)",
	)
	GenConfigCmd.Flags().String(
		"clear-port",
		"",
		"Ports to exclude from collection, persisted as clearPorts; empty value clears the list",
	)
	GenConfigCmd.Flags().Bool(
		"reload",
		false,
		"After writing the config file, signal the running probe to reload it",
	)
}

// registerLocalGroupFlags registers the flags that define local metadata instance groups.
func registerLocalGroupFlags() {
	// Local metadata sidecar: multi-group instance definitions.
	GenConfigCmd.Flags().StringArray(
		cmds.FlagInstance,
		nil,
		"Local instance group as key=value pairs (repeatable); keys: "+
			"cloud_id,biz_id,cluster_type,machine_type,access_layer,instance_role,"+
			"spider_role,cluster_id,ip,port,admin_port,user,passwd,passwd_env,"+
			"admin_user,admin_passwd,admin_passwd_env,status; "+
			"port lists use semicolons, e.g. port=3306;3307",
	)

	// Single-group shortcuts (only when --instance is not used).
	GenConfigCmd.Flags().Int64(cmds.FlagBizID, 0, "Business ID (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagClusterType, "", "Cluster type (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagMachineType, "", "Machine type (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagAccessLayer, "", "Access layer: proxy or storage (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagInstanceRole, "", "Instance role (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagSpiderRole, "", "Spider role (single-group shortcut)")
	GenConfigCmd.Flags().Int(cmds.FlagClusterID, 0, "Cluster ID (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagIP, "", "Instance IP (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagPort, "", "Data ports, comma/semicolon separated (single-group shortcut)")
	GenConfigCmd.Flags().String(
		cmds.FlagAdminPort, "", "Admin ports, comma/semicolon separated (single-group shortcut)")
	GenConfigCmd.Flags().String(cmds.FlagUser, "",
		"DB user (single-group shortcut / group default); local mode never inherits endpoint "+
			"credentials from admin")
	GenConfigCmd.Flags().String(cmds.FlagPasswd, "",
		"DB password (single-group shortcut / group default; falls back to DBHA_PROBE_PASSWD); "+
			"local mode never inherits endpoint credentials from admin, so pass it for Redis that needs one")
	GenConfigCmd.Flags().String(cmds.FlagAdminUser, "",
		"mysql-proxy admin-port user (group default); without it admin ports use admin's proxy-admin account")
	GenConfigCmd.Flags().String(cmds.FlagAdminPasswd, "",
		"mysql-proxy admin-port password (group default; falls back to DBHA_PROBE_ADMIN_PASSWD); "+
			"requires an admin user")
	GenConfigCmd.Flags().String(cmds.FlagStatus, "", "Instance status (single-group shortcut / group default)")
}

// registerLocalOverlayFlags registers the sidecar control flags and the non-instance overrides
// (GSE, harvest timing, health dirs) stored in the local metadata sidecar.
func registerLocalOverlayFlags() {
	// Sidecar file control.
	GenConfigCmd.Flags().String(
		cmds.FlagLocalMetadataFile,
		"",
		"Path to the local metadata sidecar file (stored in probe.yaml's localMetadataFile)",
	)
	GenConfigCmd.Flags().Bool(
		cmds.FlagClearLocalMetadata,
		false,
		"Delete the sidecar file and clear localMetadataFile from probe.yaml",
	)

	// GSE reporter overrides (only written to sidecar when Changed).
	GenConfigCmd.Flags().String(cmds.FlagGseEndpoint, "", "GSE reporter endpoint override")
	GenConfigCmd.Flags().Uint64(cmds.FlagGseDataID, 0, "GSE reporter data ID override")
	GenConfigCmd.Flags().String(cmds.FlagGseConnTimeout, "", "GSE reporter connect timeout override (e.g. 5s)")
	GenConfigCmd.Flags().Uint(cmds.FlagGseLocalSocketPort, 0, "GSE local socket port override (Windows)")

	// Harvest interval/timeout overrides (only written to sidecar when Changed).
	GenConfigCmd.Flags().String(cmds.FlagHarvestInterval, "", "Harvest interval override (e.g. 10s)")
	GenConfigCmd.Flags().String(cmds.FlagHarvestTimeout, "", "Harvest timeout override (e.g. 5s)")

	// Health check disk write dirs override.
	GenConfigCmd.Flags().String(
		cmds.FlagHealthDiskWriteDirs,
		"",
		"Disk write verification dirs, comma separated (override health diskWriteDirs)",
	)
}
