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

package cmds

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/pkg/dbtype"
	"dbm-services/common/dbha-v2/pkg/process"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"github.com/spf13/cobra"
)

var (
	// localModeTrackedFlags lists the local-mode flags whose Changed state parseLocalModeInput records.
	localModeTrackedFlags = []string{
		FlagInstance, FlagBizID, FlagClusterType, FlagMachineType, FlagAccessLayer,
		FlagInstanceRole, FlagSpiderRole, FlagClusterID, FlagIP, FlagPort, FlagAdminPort,
		FlagUser, FlagPasswd, FlagAdminUser, FlagAdminPasswd, FlagStatus,
		FlagLocalMetadataFile, FlagClearLocalMetadata,
		FlagGseEndpoint, FlagGseDataID, FlagGseConnTimeout, FlagGseLocalSocketPort,
		FlagHarvestInterval, FlagHarvestTimeout, FlagHealthDiskWriteDirs,
	}

	// groupFieldFlags set fields of a group, so they only take effect when this run defines groups.
	groupFieldFlags = []string{
		FlagBizID, FlagAccessLayer, FlagInstanceRole, FlagSpiderRole, FlagClusterID, FlagIP,
		FlagAdminPort, FlagUser, FlagPasswd, FlagStatus, FlagAdminUser, FlagAdminPasswd,
	}

	// singleGroupFlags only describe the single shortcut group and cannot be combined with --instance.
	singleGroupFlags = []string{
		FlagClusterType, FlagMachineType, FlagPort, FlagAdminPort,
		FlagInstanceRole, FlagSpiderRole, FlagAccessLayer, FlagClusterID,
	}

	// overlayFlags override GSE, harvest timing, and health dirs; passing any of them enters local mode.
	overlayFlags = []string{
		FlagGseEndpoint, FlagGseDataID, FlagGseConnTimeout, FlagGseLocalSocketPort,
		FlagHarvestInterval, FlagHarvestTimeout, FlagHealthDiskWriteDirs,
	}
)

// gen-config flag names shared by command registration and flag parsing.
const (
	FlagCloudID = "cloud-id"

	FlagInstance     = "instance"
	FlagBizID        = "biz-id"
	FlagClusterType  = "cluster-type"
	FlagMachineType  = "machine-type"
	FlagAccessLayer  = "access-layer"
	FlagInstanceRole = "instance-role"
	FlagSpiderRole   = "spider-role"
	FlagClusterID    = "cluster-id"
	FlagIP           = "ip"
	FlagPort         = "port"
	FlagAdminPort    = "admin-port"
	FlagUser         = "user"
	FlagPasswd       = "passwd"
	FlagAdminUser    = "admin-user"
	FlagAdminPasswd  = "admin-passwd"
	FlagStatus       = "status"

	FlagLocalMetadataFile  = "local-metadata-file"
	FlagClearLocalMetadata = "clear-local-metadata"

	FlagGseEndpoint        = "gse-endpoint"
	FlagGseDataID          = "gse-data-id"
	FlagGseConnTimeout     = "gse-conn-timeout"
	FlagGseLocalSocketPort = "gse-local-socket-port"

	FlagHarvestInterval     = "harvest-interval"
	FlagHarvestTimeout      = "harvest-timeout"
	FlagHealthDiskWriteDirs = "health-disk-write-dirs"
)

// Environment variables consulted when neither the group nor the flag sets a password.
const (
	envProbePasswd      = "DBHA_PROBE_PASSWD"
	envProbeAdminPasswd = "DBHA_PROBE_ADMIN_PASSWD"
)

// localModeInput collects all local-metadata-sidecar CLI flags and their Changed state.
type localModeInput struct {
	instances []string
	groups    []config.LocalInstanceGroup

	// cloud-id is shared between the admin-fetch path and the local cloud_id resolution.
	cloudID        uint64
	cloudIDChanged bool

	// Single-group shortcuts.
	bizID        int64
	clusterType  string
	machineType  string
	accessLayer  string
	instanceRole string
	spiderRole   string
	clusterID    int
	ip           string
	port         string
	adminPort    string
	user         string
	passwd       string
	adminUser    string
	adminPasswd  string
	status       string

	// Sidecar control.
	localMetadataFile  string
	clearLocalMetadata bool

	// GSE overrides.
	gseEndpoint        string
	gseDataID          uint64
	gseConnTimeout     string
	gseLocalSocketPort uint

	// Harvest overrides.
	harvestInterval string
	harvestTimeout  string

	// Health override.
	healthDiskWriteDirs string

	// Changed tracks which flags were explicitly set.
	changed map[string]bool
}

func (l *localModeInput) isChanged(name string) bool {
	return l.changed[name]
}

// parseLocalModeInput reads all local-mode flags from cmd, recording Changed state.
func parseLocalModeInput(cmd *cobra.Command) localModeInput {
	in := localModeInput{changed: make(map[string]bool)}
	in.instances, _ = cmd.Flags().GetStringArray(FlagInstance)

	in.bizID, _ = cmd.Flags().GetInt64(FlagBizID)
	in.clusterType, _ = cmd.Flags().GetString(FlagClusterType)
	in.machineType, _ = cmd.Flags().GetString(FlagMachineType)
	in.accessLayer, _ = cmd.Flags().GetString(FlagAccessLayer)
	in.instanceRole, _ = cmd.Flags().GetString(FlagInstanceRole)
	in.spiderRole, _ = cmd.Flags().GetString(FlagSpiderRole)
	in.clusterID, _ = cmd.Flags().GetInt(FlagClusterID)
	in.ip, _ = cmd.Flags().GetString(FlagIP)
	in.port, _ = cmd.Flags().GetString(FlagPort)
	in.adminPort, _ = cmd.Flags().GetString(FlagAdminPort)
	in.user, _ = cmd.Flags().GetString(FlagUser)
	in.passwd, _ = cmd.Flags().GetString(FlagPasswd)
	in.adminUser, _ = cmd.Flags().GetString(FlagAdminUser)
	in.adminPasswd, _ = cmd.Flags().GetString(FlagAdminPasswd)
	in.status, _ = cmd.Flags().GetString(FlagStatus)

	in.localMetadataFile, _ = cmd.Flags().GetString(FlagLocalMetadataFile)
	in.clearLocalMetadata, _ = cmd.Flags().GetBool(FlagClearLocalMetadata)

	in.gseEndpoint, _ = cmd.Flags().GetString(FlagGseEndpoint)
	in.gseDataID, _ = cmd.Flags().GetUint64(FlagGseDataID)
	in.gseConnTimeout, _ = cmd.Flags().GetString(FlagGseConnTimeout)
	in.gseLocalSocketPort, _ = cmd.Flags().GetUint(FlagGseLocalSocketPort)

	in.harvestInterval, _ = cmd.Flags().GetString(FlagHarvestInterval)
	in.harvestTimeout, _ = cmd.Flags().GetString(FlagHarvestTimeout)

	in.healthDiskWriteDirs, _ = cmd.Flags().GetString(FlagHealthDiskWriteDirs)

	// cloud-id is shared with the admin-fetch path.
	in.cloudID, _ = cmd.Flags().GetUint64(FlagCloudID)
	in.cloudIDChanged = cmd.Flags().Changed(FlagCloudID)

	for _, name := range localModeTrackedFlags {
		in.changed[name] = cmd.Flags().Changed(name)
	}
	return in
}

// hasInstanceFlags reports whether this run defines groups: --instance, or any of the
// instance-defining shortcuts passed explicitly, even with an empty value.
func (l *localModeInput) hasInstanceFlags() bool {
	return len(l.instances) > 0 ||
		l.isChanged(FlagClusterType) || l.isChanged(FlagMachineType) || l.isChanged(FlagPort)
}

// hasSingleGroupShortcuts reports whether single-group-only shortcuts were passed explicitly.
func (l *localModeInput) hasSingleGroupShortcuts() bool {
	return l.firstChanged(singleGroupFlags) != ""
}

// firstChanged returns the first flag in names that was passed explicitly, or "".
func (l *localModeInput) firstChanged(names []string) string {
	for _, name := range names {
		if l.isChanged(name) {
			return name
		}
	}
	return ""
}

// hasClearLocalMetadata reports whether --clear-local-metadata was passed.
func (l *localModeInput) hasClearLocalMetadata() bool {
	return l.clearLocalMetadata
}

// hasOverlayFlags reports whether harvest, health, or GSE flags were explicitly set.
func (l *localModeInput) hasOverlayFlags() bool {
	return l.firstChanged(overlayFlags) != ""
}

// isLocalMode determines whether this gen-config run is in local metadata mode.
// Local mode is entered when instance or overlay flags are passed, or the existing probe.yaml
// has a non-empty localMetadataFile and --clear-local-metadata is not passed.
func (l *localModeInput) isLocalMode(disk config.Configuration, hasFile bool) bool {
	if l.hasInstanceFlags() || l.hasOverlayFlags() {
		return true
	}
	if l.hasClearLocalMetadata() {
		return false
	}
	if hasFile && disk.LocalMetadataFile != "" {
		return true
	}
	return false
}

// parseInstanceGroups builds LocalInstanceGroup slices from --instance flags or the
// single-group shortcuts. Single-group-only shortcuts are rejected next to --instance because
// they cannot be told apart per group. Top-level group fields (biz-id, ip, user, passwd,
// admin-user, admin-passwd, status) fill in fields a group does not set itself.
func parseInstanceGroups(in localModeInput) ([]config.LocalInstanceGroup, error) {
	if len(in.instances) == 0 {
		if !in.hasSingleGroupShortcuts() {
			return nil, nil
		}
		g, err := buildGroupFromShortcuts(in)
		if err != nil {
			return nil, err
		}
		return []config.LocalInstanceGroup{g}, nil
	}

	if in.hasSingleGroupShortcuts() {
		return nil, fmt.Errorf(
			"--%s cannot be combined with single-group shortcuts (--%s); "+
				"set them per group with keys such as access_layer= and cluster_id=",
			FlagInstance, strings.Join(singleGroupFlags, ", --"))
	}

	groups := make([]config.LocalInstanceGroup, 0, len(in.instances))
	for i, raw := range in.instances {
		g, seen, err := parseInstanceKV(raw, i+1)
		if err != nil {
			return nil, err
		}
		applyGroupDefaults(&g, in, seen)
		config.NormalizeLocalGroup(&g)
		groups = append(groups, g)
	}
	return groups, nil
}

// buildGroupFromShortcuts constructs a single group from the top-level shortcut flags.
// Credentials, biz id, ip, and status come from applyGroupDefaults so explicit empty values and
// the environment fallback follow the same rules as --instance groups.
func buildGroupFromShortcuts(in localModeInput) (config.LocalInstanceGroup, error) {
	g := config.LocalInstanceGroup{
		ClusterType:  in.clusterType,
		MachineType:  in.machineType,
		AccessLayer:  in.accessLayer,
		InstanceRole: in.instanceRole,
		SpiderRole:   in.spiderRole,
		ClusterID:    in.clusterID,
	}
	ports, err := parsePortList(in.port, FlagPort, true)
	if err != nil {
		return config.LocalInstanceGroup{}, err
	}
	g.Ports = ports
	adminPorts, err := parsePortList(in.adminPort, FlagAdminPort, true)
	if err != nil {
		return config.LocalInstanceGroup{}, err
	}
	g.AdminPorts = adminPorts
	applyGroupDefaults(&g, in, nil)
	config.NormalizeLocalGroup(&g)
	return g, nil
}

// parseInstanceKV parses one --instance value: comma-separated key=value pairs.
// Port lists use semicolons (port=3306;3307). Keys cannot repeat. It also returns the set of
// keys the group wrote, so an explicit key, even with an empty value, is not overridden by a
// top-level default.
func parseInstanceKV(raw string, groupNum int) (config.LocalInstanceGroup, map[string]struct{}, error) {
	g := config.LocalInstanceGroup{}
	seen := make(map[string]struct{})
	for _, pair := range strings.Split(raw, ",") {
		pair = strings.TrimSpace(pair)
		if pair == "" {
			continue
		}
		idx := strings.IndexByte(pair, '=')
		if idx < 0 {
			return config.LocalInstanceGroup{}, nil,
				fmt.Errorf("group %d: invalid key=value pair: %q", groupNum, pair)
		}
		key := strings.TrimSpace(pair[:idx])
		val := strings.TrimSpace(pair[idx+1:])
		if key == "" {
			return config.LocalInstanceGroup{}, nil,
				fmt.Errorf("group %d: empty key in pair: %q", groupNum, pair)
		}
		if _, dup := seen[key]; dup {
			return config.LocalInstanceGroup{}, nil,
				fmt.Errorf("group %d: duplicate key: %q", groupNum, key)
		}
		seen[key] = struct{}{}
		if err := applyInstanceKV(&g, key, val, groupNum); err != nil {
			return config.LocalInstanceGroup{}, nil, err
		}
	}
	for _, pair := range [][2]string{{"passwd", "passwd_env"}, {"admin_passwd", "admin_passwd_env"}} {
		_, hasValue := seen[pair[0]]
		_, hasEnv := seen[pair[1]]
		if hasValue && hasEnv {
			return config.LocalInstanceGroup{}, nil,
				fmt.Errorf("group %d: %s and %s are mutually exclusive", groupNum, pair[0], pair[1])
		}
	}
	return g, seen, nil
}

// applyInstanceKV sets one key=value pair on the group.
func applyInstanceKV(g *config.LocalInstanceGroup, key, val string, gn int) error {
	switch key {
	case "cloud_id":
		v, err := strconv.ParseUint(val, 10, 64)
		if err != nil {
			return fmt.Errorf("group %d: invalid cloud_id: %q", gn, val)
		}
		g.BkCloudID = &v
	case "biz_id":
		v, err := strconv.ParseInt(val, 10, 64)
		if err != nil {
			return fmt.Errorf("group %d: invalid biz_id: %q", gn, val)
		}
		g.BkBizID = v
	case "cluster_type":
		g.ClusterType = val
	case "machine_type":
		g.MachineType = val
	case "access_layer":
		g.AccessLayer = val
	case "instance_role":
		g.InstanceRole = val
	case "spider_role":
		g.SpiderRole = val
	case "cluster_id":
		v, err := strconv.Atoi(val)
		if err != nil {
			return fmt.Errorf("group %d: invalid cluster_id: %q", gn, val)
		}
		g.ClusterID = v
	case "ip":
		g.IP = val
	case "port":
		ports, err := parsePortList(val, "port", false)
		if err != nil {
			return fmt.Errorf("group %d: %w", gn, err)
		}
		g.Ports = ports
	case "admin_port":
		ports, err := parsePortList(val, "admin_port", false)
		if err != nil {
			return fmt.Errorf("group %d: %w", gn, err)
		}
		g.AdminPorts = ports
	case "user", "passwd", "passwd_env", "admin_user", "admin_passwd", "admin_passwd_env":
		return applyInstanceCredentialKV(g, key, val, gn)
	case "status":
		g.Status = val
	default:
		return fmt.Errorf("group %d: unknown key: %q", gn, key)
	}
	return nil
}

// applyInstanceCredentialKV sets one credential key of an --instance group. passwd_env and
// admin_passwd_env read the named environment variable; their exclusion with passwd and
// admin_passwd is checked once the whole group is parsed, so the key order does not matter.
func applyInstanceCredentialKV(g *config.LocalInstanceGroup, key, val string, gn int) error {
	switch key {
	case "user":
		g.User = val
	case "passwd":
		g.Password = val
	case "admin_user":
		g.AdminUser = val
	case "admin_passwd":
		g.AdminPassword = val
	case "passwd_env", "admin_passwd_env":
		pwd, err := readPasswdEnv(key, val)
		if err != nil {
			return fmt.Errorf("group %d: %w", gn, err)
		}
		if key == "passwd_env" {
			g.Password = pwd
		} else {
			g.AdminPassword = pwd
		}
	}
	return nil
}

// applyGroupDefaults fills group fields from the top-level flags. A field stops at the first
// source that set it explicitly, even to an empty value: the group key (seen), then the flag
// (Changed), then the environment for passwords. Nothing is ever filled from admin.
func applyGroupDefaults(g *config.LocalInstanceGroup, in localModeInput, seen map[string]struct{}) {
	has := func(key string) bool {
		_, ok := seen[key]
		return ok
	}
	if !has("biz_id") && in.isChanged(FlagBizID) {
		g.BkBizID = in.bizID
	}
	if !has("ip") && in.isChanged(FlagIP) {
		g.IP = in.ip
	}
	if !has("user") && in.isChanged(FlagUser) {
		g.User = in.user
	}
	if !has("passwd") && !has("passwd_env") {
		g.Password = flagOrEnv(in, FlagPasswd, in.passwd, envProbePasswd)
	}
	if !has("status") && in.isChanged(FlagStatus) {
		g.Status = in.status
	}
	applyAdminDefaults(g, in, has)
}

// applyAdminDefaults fills the admin-port credentials of a mysql-proxy group. The admin password
// defaults only reach a group that ends up with admin_user, so an ambient
// DBHA_PROBE_ADMIN_PASSWD never produces a password without a user.
func applyAdminDefaults(g *config.LocalInstanceGroup, in localModeInput, has func(string) bool) {
	if !g.IsMySQLProxy() {
		return
	}
	if !has("admin_user") && in.isChanged(FlagAdminUser) {
		g.AdminUser = in.adminUser
	}
	if g.AdminUser == "" || has("admin_passwd") || has("admin_passwd_env") {
		return
	}
	g.AdminPassword = flagOrEnv(in, FlagAdminPasswd, in.adminPasswd, envProbeAdminPasswd)
}

// flagOrEnv returns the flag value when the flag was passed explicitly, even empty; otherwise
// the environment variable, or "" when it is not set.
func flagOrEnv(in localModeInput, flag, flagValue, envName string) string {
	if in.isChanged(flag) {
		return flagValue
	}
	pwd, _ := os.LookupEnv(envName)
	return pwd
}

// readPasswdEnv reads a password from the environment variable named by an *_env key.
func readPasswdEnv(key, varName string) (string, error) {
	if varName == "" {
		return "", fmt.Errorf("%s is empty", key)
	}
	pwd, ok := os.LookupEnv(varName)
	if !ok {
		return "", fmt.Errorf("%s variable not set: %s", key, varName)
	}
	return pwd, nil
}

// parsePortList splits a port string into ports 1-65535. Ranges are not supported.
// allowComma is true for shortcut flags and --clear-port; --instance values use semicolons only.
func parsePortList(s, fieldName string, allowComma bool) ([]int, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil, nil
	}
	seen := make(map[int]struct{})
	var ports []int
	for _, token := range strings.FieldsFunc(s, func(r rune) bool {
		return r == ';' || (allowComma && r == ',')
	}) {
		token = strings.TrimSpace(token)
		if token == "" {
			continue
		}
		port, err := strconv.Atoi(token)
		if err != nil {
			return nil, fmt.Errorf("%s has an invalid port: %q", fieldName, token)
		}
		if port < 1 || port > 65535 {
			return nil, fmt.Errorf("%s is out of range 1-65535: %d", fieldName, port)
		}
		if _, dup := seen[port]; dup {
			continue
		}
		seen[port] = struct{}{}
		ports = append(ports, port)
	}
	if len(ports) == 0 {
		return nil, fmt.Errorf("%s has no valid port: %q", fieldName, s)
	}
	return ports, nil
}

// validateInstanceGroups checks required fields, port conflicts, and credential rules.
func validateInstanceGroups(groups []config.LocalInstanceGroup) error {
	dataPorts := make(map[string]int)  // "ip:port" -> group number
	adminPorts := make(map[string]int) // "ip:adminPort" -> group number
	for i, g := range groups {
		gn := i + 1
		if g.ClusterType == "" {
			return fmt.Errorf("group %d: cluster_type is required", gn)
		}
		if g.MachineType == "" {
			return fmt.Errorf("group %d: machine_type is required", gn)
		}
		if len(g.Ports) == 0 {
			return fmt.Errorf("group %d: at least one data port is required", gn)
		}
		dt := dbtype.DbTypeOf(haprobe.DbmMetadataClusterType(g.ClusterType))
		if dt == haprobe.DbTypeNone {
			return fmt.Errorf("group %d: unrecognized cluster_type: %q", gn, g.ClusterType)
		}
		if g.AccessLayer != "" && g.AccessLayer != "proxy" && g.AccessLayer != "storage" {
			return fmt.Errorf("group %d: access_layer must be proxy or storage, got: %q", gn, g.AccessLayer)
		}
		if g.AccessLayer == "proxy" && g.MachineType == "proxy" && len(g.AdminPorts) == 0 {
			return fmt.Errorf("group %d: admin_port is required for mysql-proxy", gn)
		}
		if err := validateGroupCredentials(g, gn, dt); err != nil {
			return err
		}
		for _, p := range g.Ports {
			key := fmt.Sprintf("%s:%d", g.IP, p)
			if prev, ok := dataPorts[key]; ok {
				return fmt.Errorf("group %d port %d conflicts with group %d, ip: %s",
					gn, p, prev, g.IP)
			}
			dataPorts[key] = gn
		}
		for _, ap := range g.AdminPorts {
			key := fmt.Sprintf("%s:%d", g.IP, ap)
			if prev, ok := adminPorts[key]; ok {
				return fmt.Errorf("group %d admin_port %d conflicts with group %d, ip: %s",
					gn, ap, prev, g.IP)
			}
			adminPorts[key] = gn
		}
	}
	return validateEndpointKeyCredentials(groups)
}

// validateGroupCredentials checks the credential rules of one group. Only user names are
// required; an explicitly empty password is a valid value. The checks look at values, not at
// which keys were written, because they also run on groups inherited from the sidecar.
func validateGroupCredentials(g config.LocalInstanceGroup, gn int, dt haprobe.DbType) error {
	if dt == haprobe.DbTypeMySql && g.User == "" {
		return fmt.Errorf("group %d: user is required for mysql cluster_type", gn)
	}
	if !g.IsMySQLProxy() && (g.AdminUser != "" || g.AdminPassword != "") {
		return fmt.Errorf("group %d: admin_user/admin_passwd only apply to mysql-proxy", gn)
	}
	if g.AdminPassword != "" && g.AdminUser == "" {
		return fmt.Errorf("group %d: admin_passwd requires admin_user", gn)
	}
	return nil
}

// validateEndpointKeyCredentials ensures groups sharing the same endpoint key
// (ip, cluster_type, machine_type, instance_role, access_layer) have identical credentials.
func validateEndpointKeyCredentials(groups []config.LocalInstanceGroup) error {
	type keyCred struct {
		user, password           string
		adminUser, adminPassword string
	}
	type keyEntry struct {
		cred     keyCred
		groupNum int
	}
	keys := make(map[string]keyEntry)
	for i, g := range groups {
		gn := i + 1
		k := config.GroupEndpointKey(g)
		cred := keyCred{
			user: g.User, password: g.Password, adminUser: g.AdminUser, adminPassword: g.AdminPassword,
		}
		if prev, ok := keys[k]; ok {
			if prev.cred != cred {
				return fmt.Errorf(
					"group %d endpoint key credentials differ from group %d", gn, prev.groupNum)
			}
		}
		keys[k] = keyEntry{cred: cred, groupNum: gn}
	}
	return nil
}

// resolveLocalSpec merges the existing sidecar spec with the current CLI input.
// Groups: replaced when instance flags are passed, inherited otherwise.
// Harvest/GSE/Health: only overwritten when the flag Changed is true.
func resolveLocalSpec(
	existing config.LocalMetadataSpec, in localModeInput, groups []config.LocalInstanceGroup,
) config.LocalMetadataSpec {
	spec := existing
	if len(groups) > 0 {
		spec.Groups = groups
	}
	if in.isChanged(FlagHarvestInterval) {
		spec.HarvestInterval = in.harvestInterval
	}
	if in.isChanged(FlagHarvestTimeout) {
		spec.HarvestTimeout = in.harvestTimeout
	}
	if in.isChanged(FlagHealthDiskWriteDirs) {
		spec.HealthDiskWriteDirs = parseCommaList(in.healthDiskWriteDirs)
	}
	if in.isChanged(FlagGseEndpoint) {
		spec.GseEndpoint = in.gseEndpoint
	}
	if in.isChanged(FlagGseDataID) {
		spec.GseDataID = in.gseDataID
	}
	if in.isChanged(FlagGseConnTimeout) {
		spec.GseConnTimeout = in.gseConnTimeout
	}
	if in.isChanged(FlagGseLocalSocketPort) {
		spec.GseLocalSocketPort = in.gseLocalSocketPort
	}
	return spec
}

// parseCommaList splits a comma-separated string into trimmed non-empty tokens.
func parseCommaList(s string) []string {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	var out []string
	for _, token := range strings.Split(s, ",") {
		token = strings.TrimSpace(token)
		if token != "" {
			out = append(out, token)
		}
	}
	return out
}

// resolveSidecarPath determines the absolute sidecar write path and the value to
// store in probe.yaml's localMetadataFile. When --local-metadata-file is passed,
// it is used; otherwise the existing probe.yaml value is inherited; otherwise the
// default path (same dir as probe.yaml) is used.
func resolveSidecarPath(in localModeInput, disk config.Configuration, outputPath string) (absPath, storedName string) {
	absOutput := absPathOf(outputPath)
	switch {
	case in.isChanged(FlagLocalMetadataFile) && in.localMetadataFile != "":
		absPath = absPathOf(in.localMetadataFile)
		storedName = config.ResolveSidecarStorageName(absPath, absOutput)
	case disk.LocalMetadataFile != "":
		absPath = absPathOf(config.ResolveSidecarAbsPath(disk.LocalMetadataFile, absOutput))
		storedName = disk.LocalMetadataFile
	default:
		absPath = config.DefaultLocalSpecPath(absOutput)
		storedName = "probe_meta_local.yaml"
	}
	return absPath, storedName
}

func absPathOf(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	return abs
}

func previewProbeYAMLPath() (string, error) {
	cwd, err := os.Getwd()
	if err != nil {
		return "", err
	}
	return filepath.Join(cwd, "probe.yaml"), nil
}

// validateLocalModeFlags checks local-mode entry conditions and mutual exclusion.
// Returns the parsed groups (nil when not in local instance mode) and an error.
func validateLocalModeFlags(in localModeInput) ([]config.LocalInstanceGroup, error) {
	if in.hasClearLocalMetadata() {
		if in.hasInstanceFlags() {
			return nil, fmt.Errorf(
				"--%s cannot be combined with instance parameters", FlagClearLocalMetadata)
		}
		if in.hasSingleGroupShortcuts() {
			return nil, fmt.Errorf(
				"--%s cannot be combined with single-group shortcuts", FlagClearLocalMetadata)
		}
		if name := in.firstChanged(groupFieldFlags); name != "" {
			return nil, fmt.Errorf("--%s cannot be combined with --%s", FlagClearLocalMetadata, name)
		}
		// Overlay flags would re-enter local mode and keep localMetadataFile while the clear
		// deletes the sidecar, leaving probe.yaml pointing at a missing file.
		if name := in.firstChanged(overlayFlags); name != "" {
			return nil, fmt.Errorf("--%s cannot be combined with --%s", FlagClearLocalMetadata, name)
		}
		return nil, nil
	}

	// Checked before building groups: a lone --access-layer would otherwise build an incomplete
	// shortcut group and surface as "cluster_type is required" instead of this hint.
	if !in.hasInstanceFlags() {
		if name := in.firstChanged(groupFieldFlags); name != "" {
			return nil, fmt.Errorf(
				"--%s requires instance parameters (--%s, or --%s/--%s/--%s); "+
					"groups are replaced as a whole, pass all groups again",
				name, FlagInstance, FlagClusterType, FlagMachineType, FlagPort)
		}
	}

	groups, err := parseInstanceGroups(in)
	if err != nil {
		return nil, err
	}
	if err := validateAdminFlags(in, groups); err != nil {
		return nil, err
	}
	return groups, nil
}

// validateAdminFlags rejects --admin-user / --admin-passwd that no group would use, so an
// explicit flag is never dropped silently. DBHA_PROBE_ADMIN_PASSWD is ambient and not checked.
func validateAdminFlags(in localModeInput, groups []config.LocalInstanceGroup) error {
	if !in.isChanged(FlagAdminUser) && !in.isChanged(FlagAdminPasswd) {
		return nil
	}
	hasProxy, hasAdminUser := false, false
	for _, g := range groups {
		if !g.IsMySQLProxy() {
			continue
		}
		hasProxy = true
		if g.AdminUser != "" {
			hasAdminUser = true
		}
	}
	if !hasProxy {
		return fmt.Errorf("--%s/--%s only apply to mysql-proxy groups", FlagAdminUser, FlagAdminPasswd)
	}
	if in.isChanged(FlagAdminPasswd) && !hasAdminUser {
		return fmt.Errorf("--%s requires --%s or admin_user in the group", FlagAdminPasswd, FlagAdminUser)
	}
	return nil
}

// localModeState carries the resolved local-mode context through the gen-config stages.
// When local mode is not active, isLocal is false and all other fields are zero.
type localModeState struct {
	isLocal        bool
	isClear        bool
	spec           config.LocalMetadataSpec
	diskSpec       config.LocalMetadataSpec
	diskSpecExists bool
	sidecarAbs     string
	sidecarName    string // value to store in probe.yaml's localMetadataFile
	cloudID        *uint64
}

// buildLocalModeState runs Stage 1 local-mode resolution: reads the sidecar file,
// resolves cloud_id, and computes the sidecar paths. It returns a zero state when
// local mode is not active. When isClear is true, the sidecar is not parsed.
func buildLocalModeState(
	in localModeInput, disk config.Configuration, hasFile bool, outputPath string,
) (localModeState, error) {
	isLocal := in.isLocalMode(disk, hasFile)
	isClear := in.hasClearLocalMetadata()

	if !isLocal && !isClear {
		return localModeState{}, nil
	}

	st := localModeState{isLocal: isLocal, isClear: isClear}

	if isClear {
		// Clear: compute sidecar abs path for deletion, don't parse.
		st.sidecarAbs, st.sidecarName = resolveSidecarPath(in, disk, outputPath)
		return st, nil
	}

	st.sidecarAbs, st.sidecarName = resolveSidecarPath(in, disk, outputPath)
	spec, exists, err := loadExistingSidecar(st.sidecarAbs, disk.LocalMetadataFile != "", in.hasInstanceFlags())
	if err != nil {
		return localModeState{}, err
	}
	if exists {
		st.diskSpec = cloneLocalSpec(spec)
		st.diskSpecExists = true
		st.spec = spec
	}
	st.spec = resolveLocalSpec(st.spec, in, in.groups)
	cloudID, err := config.ResolveLocalCloudID(
		st.spec.Groups, st.diskSpec.Groups, in.cloudID, in.cloudIDChanged)
	if err != nil {
		return localModeState{}, err
	}
	st.cloudID = cloudID
	return st, nil
}

func loadExistingSidecar(path string, pathRecorded, hasNewGroups bool) (config.LocalMetadataSpec, bool, error) {
	spec, err := config.LoadLocalSpec(path)
	if err == nil {
		return spec, true, nil
	}
	if os.IsNotExist(err) {
		if pathRecorded && !hasNewGroups {
			return config.LocalMetadataSpec{}, false, fmt.Errorf("local metadata file missing, file: %s", path)
		}
		return config.LocalMetadataSpec{}, false, nil
	}
	return config.LocalMetadataSpec{}, false, fmt.Errorf(
		"local metadata file parse failed, file: %s, errmsg: %s", path, err)
}

func cloneLocalSpec(spec config.LocalMetadataSpec) config.LocalMetadataSpec {
	out := spec
	out.HealthDiskWriteDirs = copyStrings(spec.HealthDiskWriteDirs)
	if spec.Groups == nil {
		return out
	}
	out.Groups = make([]config.LocalInstanceGroup, len(spec.Groups))
	for i, g := range spec.Groups {
		out.Groups[i] = g
		if g.BkCloudID != nil {
			value := *g.BkCloudID
			out.Groups[i].BkCloudID = &value
		}
		out.Groups[i].Ports = copyInts(g.Ports)
		out.Groups[i].AdminPorts = copyInts(g.AdminPorts)
	}
	return out
}

// hasSidecarWrite reports whether this run needs to write or delete the sidecar file.
func (st localModeState) hasSidecarWrite() bool {
	return st.isLocal || st.isClear
}

// shouldDeleteSidecar reports whether the sidecar should be deleted.
func (st localModeState) shouldDeleteSidecar() bool {
	return st.isClear
}

// shouldWriteSidecar reports whether the sidecar should be written.
func (st localModeState) shouldWriteSidecar() bool {
	return st.isLocal && !st.spec.IsZero()
}

// sidecarLockPath returns the lock path for the sidecar file.
func (st localModeState) sidecarLockPath() (string, error) {
	return process.LockPathFor(st.sidecarAbs)
}
