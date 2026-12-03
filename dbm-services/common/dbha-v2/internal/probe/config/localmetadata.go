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

package config

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/pkg/dbtype"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
	"dbm-services/common/dbha-v2/pkg/process"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gopkg.in/yaml.v3"
)

// DefaultLocalHarvestInterval and DefaultLocalHarvestTimeout fill empty credential blocks at
// render time. They are not written into the sidecar: the sidecar keeps empty strings so the
// next admin that provides intervals still wins, instead of being pinned to 10s.
const (
	DefaultLocalHarvestInterval = 10 * time.Second
	DefaultLocalHarvestTimeout  = 5 * time.Second
	DefaultLocalGseConnTimeout  = 5 * time.Second
)

// defaultSidecarFileName is the fixed sidecar file name used when the operator does not pass
// --local-metadata-file. It lives in the same directory as probe.yaml.
const defaultSidecarFileName = "probe_meta_local.yaml"

// LocalInstanceGroup describes one group of DB instances sharing the same cluster type, machine
// type, role, and credentials on a host. AdminUser / AdminPassword only apply to mysql-proxy
// groups and authenticate the admin ports; data ports always use User / Password.
type LocalInstanceGroup struct {
	BkCloudID     *uint64 `yaml:"bkCloudID,omitempty"     mapstructure:"bkCloudID"`
	BkBizID       int64   `yaml:"bkBizID"                 mapstructure:"bkBizID"`
	ClusterType   string  `yaml:"clusterType"             mapstructure:"clusterType"`
	MachineType   string  `yaml:"machineType"             mapstructure:"machineType"`
	AccessLayer   string  `yaml:"accessLayer"             mapstructure:"accessLayer"`
	InstanceRole  string  `yaml:"instanceRole,omitempty"  mapstructure:"instanceRole"`
	SpiderRole    string  `yaml:"spiderRole,omitempty"    mapstructure:"spiderRole"`
	ClusterID     int     `yaml:"clusterID,omitempty"     mapstructure:"clusterID"`
	IP            string  `yaml:"ip"                      mapstructure:"ip"`
	Ports         []int   `yaml:"ports"                   mapstructure:"ports"`
	AdminPorts    []int   `yaml:"adminPorts,omitempty"    mapstructure:"adminPorts"`
	User          string  `yaml:"user,omitempty"          mapstructure:"user"`
	Password      string  `yaml:"password,omitempty"      mapstructure:"password"`
	AdminUser     string  `yaml:"adminUser,omitempty"     mapstructure:"adminUser"`
	AdminPassword string  `yaml:"adminPassword,omitempty" mapstructure:"adminPassword"`
	Status        string  `yaml:"status,omitempty"        mapstructure:"status"`
}

// LocalMetadataSpec is the top-level document persisted in the sidecar YAML file.
// Empty GSE / timing / health fields mean "do not override".
type LocalMetadataSpec struct {
	HarvestInterval     string               `yaml:"harvestInterval,omitempty"     mapstructure:"harvestInterval"`
	HarvestTimeout      string               `yaml:"harvestTimeout,omitempty"      mapstructure:"harvestTimeout"`
	HealthDiskWriteDirs []string             `yaml:"healthDiskWriteDirs,omitempty" mapstructure:"healthDiskWriteDirs"`
	GseEndpoint         string               `yaml:"gseEndpoint,omitempty"         mapstructure:"gseEndpoint"`
	GseDataID           uint64               `yaml:"gseDataID,omitempty"           mapstructure:"gseDataID"`
	GseConnTimeout      string               `yaml:"gseConnTimeout,omitempty"      mapstructure:"gseConnTimeout"`
	GseLocalSocketPort  uint                 `yaml:"gseLocalSocketPort,omitempty"  mapstructure:"gseLocalSocketPort"`
	Groups              []LocalInstanceGroup `yaml:"groups"                        mapstructure:"groups"`
}

// IsZero reports whether the spec carries nothing that would override admin payload. BkCloudID
// on individual groups does not participate: cloud_id is resolved separately and written into
// admin.bkCloudID / reporter.bkCloudID before rendering, not through the payload overlay.
func (s LocalMetadataSpec) IsZero() bool {
	return len(s.Groups) == 0 &&
		s.HarvestInterval == "" &&
		s.HarvestTimeout == "" &&
		len(s.HealthDiskWriteDirs) == 0 &&
		s.GseEndpoint == "" &&
		s.GseDataID == 0 &&
		s.GseConnTimeout == "" &&
		s.GseLocalSocketPort == 0
}

// IsMySQLProxy reports whether the group is a TendbHA mysql-proxy group, whose admin ports are
// routed to the mysqlProxyAdmin harvester block. An empty access layer is derived from the
// machine type first, matching how the group is rendered.
func (g LocalInstanceGroup) IsMySQLProxy() bool {
	accessLayer := g.AccessLayer
	if accessLayer == "" {
		accessLayer = DeriveAccessLayer(g.MachineType)
	}
	return isMysqlProxyEndpoint(g.ClusterType, g.MachineType, accessLayer)
}

// LogString returns a single-line, desensitized representation of one group for logging.
// Passwords never appear: a set password is shown as *** and an empty one as <empty>, so an
// empty-password login can be told apart. Keys use English colons per the logging convention.
func (g LocalInstanceGroup) LogString() string {
	var b strings.Builder
	fmt.Fprintf(&b, "cluster_type: %s, machine_type: %s", g.ClusterType, g.MachineType)
	if g.AccessLayer != "" {
		fmt.Fprintf(&b, ", access_layer: %s", g.AccessLayer)
	}
	if g.InstanceRole != "" {
		fmt.Fprintf(&b, ", instance_role: %s", g.InstanceRole)
	}
	if g.SpiderRole != "" {
		fmt.Fprintf(&b, ", spider_role: %s", g.SpiderRole)
	}
	fmt.Fprintf(&b, ", ip: %s, ports: %v", g.IP, g.Ports)
	if len(g.AdminPorts) > 0 {
		fmt.Fprintf(&b, ", admin_ports: %v", g.AdminPorts)
	}
	if g.User != "" {
		fmt.Fprintf(&b, ", user: %s", g.User)
	}
	fmt.Fprintf(&b, ", password: %s", maskedPassword(g.Password))
	if g.AdminUser != "" {
		fmt.Fprintf(&b, ", admin_user: %s, admin_password: %s", g.AdminUser, maskedPassword(g.AdminPassword))
	}
	if g.Status != "" {
		fmt.Fprintf(&b, ", status: %s", g.Status)
	}
	return b.String()
}

// DefaultLocalSpecPath returns the default sidecar file path: same directory as outputPath,
// file name fixed to probe_meta_local.yaml. It does not derive from the output file's stem.
func DefaultLocalSpecPath(outputPath string) string {
	return filepath.Join(filepath.Dir(outputPath), defaultSidecarFileName)
}

// ResolveSidecarStorageName computes the value to store in probe.yaml's localMetadataFile field.
// It resolves the sidecar's absolute write path first (relative to the process working dir),
// then computes a path relative to the probe.yaml directory. Same-directory yields just the file
// name; cross-directory keeps ../ prefix. If Rel fails, the absolute path is stored instead.
// filepath.Base is intentionally avoided: it would collapse var/custom_local.yaml to
// custom_local.yaml and the reader would look in the wrong directory.
func ResolveSidecarStorageName(sidecarPath, probeYAMLPath string) string {
	absSidecar, err := filepath.Abs(sidecarPath)
	if err != nil {
		return sidecarPath
	}
	absProbe, err := filepath.Abs(probeYAMLPath)
	if err != nil {
		return absSidecar
	}
	rel, err := filepath.Rel(filepath.Dir(absProbe), absSidecar)
	if err != nil {
		return absSidecar
	}
	return rel
}

// ResolveSidecarAbsPath turns the stored localMetadataFile value back into an absolute path.
// Absolute values are used as-is; relative values are joined to the probe.yaml directory.
func ResolveSidecarAbsPath(stored, probeYAMLPath string) string {
	if filepath.IsAbs(stored) {
		return stored
	}
	return filepath.Join(filepath.Dir(probeYAMLPath), stored)
}

// LoadLocalSpec reads and parses the sidecar YAML file.
// A missing file returns the os.ReadFile error so callers can tell "no sidecar" from a corrupt one.
func LoadLocalSpec(path string) (LocalMetadataSpec, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return LocalMetadataSpec{}, err
	}
	var spec LocalMetadataSpec
	if err := yaml.Unmarshal(data, &spec); err != nil {
		return LocalMetadataSpec{}, err
	}
	return spec, nil
}

// MarshalLocalSpec renders the spec to YAML bytes.
func MarshalLocalSpec(spec LocalMetadataSpec) ([]byte, error) {
	return yaml.Marshal(spec)
}

// WriteLocalSpecLocked marshals the spec and writes it to path using process.WriteSecretFileLocked.
// The caller must already hold the lock for path (acquired via process.LockPathFor +
// process.AcquireFileLock) so the sidecar write and the probe.yaml write share one atomic
// window. Returns whether the file content changed.
func WriteLocalSpecLocked(path string, spec LocalMetadataSpec) (bool, error) {
	data, err := MarshalLocalSpec(spec)
	if err != nil {
		return false, err
	}
	return process.WriteSecretFileLocked(path, data)
}

// RemoveLocalSpecLocked removes the sidecar file. The caller must already hold the lock.
// A missing file is not an error.
func RemoveLocalSpecLocked(path string) error {
	err := os.Remove(path)
	if err != nil && os.IsNotExist(err) {
		return nil
	}
	return err
}

// DeriveAccessLayer maps a machine type to proxy or storage when the operator left access_layer empty.
// proxy / spider / twemproxy / predixy are proxy-layer; everything else is storage.
func DeriveAccessLayer(machineType string) string {
	return string(deriveAccessLayer(machineType))
}

// NormalizeLocalGroup fills an empty access layer from the machine type.
func NormalizeLocalGroup(g *LocalInstanceGroup) {
	if g == nil || g.AccessLayer != "" || g.MachineType == "" {
		return
	}
	g.AccessLayer = DeriveAccessLayer(g.MachineType)
}

// GroupEndpointKey is the credential-conflict key for one local group.
// It follows newEndpointKey: spider_role fills an empty instance role, access_layer is derived
// when empty, and cluster_id joins the key only for DbTypes that split by cluster.
func GroupEndpointKey(g LocalInstanceGroup) string {
	k := groupEndpointKey(g)
	return fmt.Sprintf("%s|%s|%s|%s|%s|%d",
		k.ip, k.clusterType, k.machineType, k.instanceRole, k.accessLayer, k.clusterID)
}

func groupEndpointKey(g LocalInstanceGroup) endpointKey {
	role := g.InstanceRole
	if role == "" {
		role = g.SpiderRole
	}
	accessLayer := g.AccessLayer
	if accessLayer == "" {
		accessLayer = DeriveAccessLayer(g.MachineType)
	}
	return newEndpointKey(probeconfig.ProbeMetadataItem{
		IP:           g.IP,
		ClusterType:  g.ClusterType,
		MachineType:  g.MachineType,
		InstanceRole: role,
		AccessLayer:  accessLayer,
		ClusterID:    g.ClusterID,
	})
}

// LocalGroupMergedByCluster reports whether a local group is a merge candidate: its DbType must
// split endpoints by cluster id, and the group must carry a positive cluster id.
func LocalGroupMergedByCluster(g LocalInstanceGroup) bool {
	return groupEndpointKey(g).clusterID > 0
}

// groupCredentials are the fields that must match within a merged endpoint.
type groupCredentials struct {
	user, password           string
	adminUser, adminPassword string
}

func groupCredentialsOf(g LocalInstanceGroup) groupCredentials {
	return groupCredentials{
		user: g.User, password: g.Password,
		adminUser: g.AdminUser, adminPassword: g.AdminPassword,
	}
}

// ValidateLocalGroupCredentials rejects merge candidates with conflicting credentials.
func ValidateLocalGroupCredentials(groups []LocalInstanceGroup) error {
	type entry struct {
		cred     groupCredentials
		groupNum int
	}
	keys := make(map[string]entry)
	for i, g := range groups {
		if !LocalGroupMergedByCluster(g) {
			continue
		}
		gn := i + 1
		k := GroupEndpointKey(g)
		cred := groupCredentialsOf(g)
		if prev, ok := keys[k]; ok {
			if prev.cred != cred {
				return fmt.Errorf(
					"group %d endpoint key credentials differ from group %d", gn, prev.groupNum)
			}
		}
		keys[k] = entry{cred: cred, groupNum: gn}
	}
	return nil
}

// maskedPassword reports only whether a password is set, never its content.
func maskedPassword(password string) string {
	if password == "" {
		return "<empty>"
	}
	return "***"
}

func deriveAccessLayer(machineType string) haprobe.DbmMetadataAccessLayerType {
	switch haprobe.DbmMetadataMachineType(machineType) {
	case haprobe.DbmMetadataMachineTypeProxy,
		haprobe.DbmMetadataMachineTypeSpider,
		haprobe.DbmMetadataMachineTypeTwemProxy,
		haprobe.DbmMetadataMachineTypePredixy:
		return haprobe.DbmMetadataAccessLayerTypeProxy
	default:
		return haprobe.DbmMetadataAccessLayerTypeStorage
	}
}

// expandGroupToMetadata expands a group into one item per data and admin port. These items only
// keep payload.Metadata non-empty for the render-time warning; local endpoints ignore them.
func expandGroupToMetadata(g LocalInstanceGroup) []probeconfig.ProbeMetadataItem {
	role := g.InstanceRole
	if role == "" {
		role = g.SpiderRole
	}
	accessLayer := g.AccessLayer
	if accessLayer == "" {
		accessLayer = string(deriveAccessLayer(g.MachineType))
	}
	items := make([]probeconfig.ProbeMetadataItem, 0, len(g.Ports)+len(g.AdminPorts))
	for _, p := range g.Ports {
		items = append(items, probeconfig.ProbeMetadataItem{
			IP:           g.IP,
			Port:         p,
			ClusterType:  g.ClusterType,
			MachineType:  g.MachineType,
			InstanceRole: role,
			AccessLayer:  accessLayer,
			ClusterID:    g.ClusterID,
			User:         g.User,
			Password:     g.Password,
		})
	}
	for _, ap := range g.AdminPorts {
		items = append(items, probeconfig.ProbeMetadataItem{
			IP:           g.IP,
			AdminPort:    ap,
			ClusterType:  g.ClusterType,
			MachineType:  g.MachineType,
			InstanceRole: role,
			AccessLayer:  accessLayer,
			ClusterID:    g.ClusterID,
			User:         g.User,
			Password:     g.Password,
		})
	}
	return items
}

// OverridePayloadWithLocal applies local metadata overrides to the payload before rendering.
//
// Groups non-empty: payload.Metadata is replaced entirely with the locally expanded items;
// remote instances are discarded.
// Local rendering builds endpoints from groups; payload.Metadata is only used for render-time warnings.
// Only GSE and Health are overlaid field-by-field: empty sidecar fields mean "do not override",
// preserving admin or PayloadFromConfiguration values.
//
// Instance metadata and endpoint credentials are strictly local: a field set empty or never set
// on the command line stays empty and is never filled from a remote item, including the per-
// cluster Redis password admin resolves. The Redis harvester reads endpoint credentials only, so
// a Redis group without a password authenticates with an empty one. Block-level credentials are
// admin-wide settings, not instance metadata; the ProxyAdmin block is still the fallback for a
// mysql-proxy admin port whose group sets no admin_user.
//
// Credential block backfill and interval overlay happen inside GenProbeYAML (after routing,
// before the ProxyAdmin nil fallback), not here: this function returns before routing runs and
// cannot influence the fallback. Future providers that read block-level credentials must follow
// MySQL's endpoint-first pattern.
func OverridePayloadWithLocal(payload *probeconfig.ProbeConfigPayload, spec LocalMetadataSpec) {
	if spec.IsZero() {
		return
	}
	if len(spec.Groups) > 0 {
		items := make([]probeconfig.ProbeMetadataItem, 0)
		for _, g := range spec.Groups {
			items = append(items, expandGroupToMetadata(g)...)
		}
		payload.Metadata = items
	}
	if len(spec.HealthDiskWriteDirs) > 0 {
		payload.Health = &probeconfig.ProbeHealthConfig{DiskWriteDirs: spec.HealthDiskWriteDirs}
	}
	if spec.GseEndpoint != "" || spec.GseDataID != 0 || spec.GseConnTimeout != "" || spec.GseLocalSocketPort != 0 {
		if spec.GseEndpoint != "" {
			payload.Gse.Endpoint = spec.GseEndpoint
		}
		if spec.GseDataID != 0 {
			payload.Gse.DataID = spec.GseDataID
		}
		if spec.GseConnTimeout != "" {
			payload.Gse.ConnTimeout = spec.GseConnTimeout
		}
		if spec.GseLocalSocketPort != 0 {
			payload.Gse.LocalSocketPort = spec.GseLocalSocketPort
		}
	}
}

// ResolveLocalCloudID determines the explicit cloud_id from groups, the previous sidecar, and
// --cloud-id. A non-nil result is written back onto every group that omitted cloud_id, including
// an explicit 0. Groups that disagree with each other or with a changed --cloud-id return an error.
func ResolveLocalCloudID(
	groups, existing []LocalInstanceGroup, flagCloudID uint64, flagChanged bool,
) (*uint64, error) {
	resolved, err := initialCloudID(existing, flagCloudID, flagChanged)
	if err != nil {
		return nil, err
	}
	for i := range groups {
		if groups[i].BkCloudID == nil {
			continue
		}
		value := *groups[i].BkCloudID
		if resolved == nil {
			resolved = &value
			continue
		}
		if *resolved == value {
			continue
		}
		if flagChanged {
			return nil, fmt.Errorf("group %d cloud_id %d differs from --cloud-id %d", i+1, value, flagCloudID)
		}
		return nil, fmt.Errorf("group %d cloud_id %d differs from group cloud_id %d", i+1, value, *resolved)
	}
	if resolved == nil {
		return nil, nil
	}
	for i := range groups {
		if groups[i].BkCloudID != nil {
			continue
		}
		value := *resolved
		groups[i].BkCloudID = &value
	}
	return resolved, nil
}

func initialCloudID(existing []LocalInstanceGroup, flagCloudID uint64, flagChanged bool) (*uint64, error) {
	if flagChanged {
		value := flagCloudID
		return &value, nil
	}
	var resolved *uint64
	for i := range existing {
		if existing[i].BkCloudID == nil {
			continue
		}
		value := *existing[i].BkCloudID
		if resolved == nil {
			resolved = &value
			continue
		}
		if *resolved != value {
			return nil, fmt.Errorf(
				"group %d cloud_id %d differs from group cloud_id %d", i+1, value, *resolved)
		}
	}
	return resolved, nil
}

// backfillLocalCredentials creates empty credential blocks for routed endpoints that have no
// admin-side credentials, then applies interval/timeout overrides from the spec. Newly created
// blocks with no interval (neither from spec nor payload) get DefaultLocalHarvestInterval /
// DefaultLocalHarvestTimeout so the rendered probe.yaml always has a usable interval. These
// defaults only enter the rendered YAML; the sidecar keeps empty strings so a future admin
// interval still wins.
func backfillLocalCredentials(
	payload *probeconfig.ProbeConfigPayload, spec LocalMetadataSpec,
	mysqlEndpoints, mysqlProxyAdminEndpoints, redisEndpoints []DbEndpointConfig,
	extraEndpoints map[string][]DbEndpointConfig,
) {
	defInterval := DefaultLocalHarvestInterval.String()
	defTimeout := DefaultLocalHarvestTimeout.String()

	mysqlCreated := len(mysqlEndpoints) > 0 && payload.MySQL == nil
	if mysqlCreated {
		payload.MySQL = &probeconfig.ProbeMySQLConfig{}
	}
	if payload.MySQL != nil {
		applyIntervalOverride(&payload.MySQL.Interval, &payload.MySQL.Timeout,
			spec.HarvestInterval, spec.HarvestTimeout, defInterval, defTimeout, mysqlCreated)
	}

	proxyCreated := len(mysqlProxyAdminEndpoints) > 0 && payload.ProxyAdmin == nil
	if proxyCreated {
		payload.ProxyAdmin = &probeconfig.ProbeProxyAdminConfig{}
	}
	if payload.ProxyAdmin != nil {
		applyIntervalOverride(&payload.ProxyAdmin.Interval, &payload.ProxyAdmin.Timeout,
			spec.HarvestInterval, spec.HarvestTimeout, defInterval, defTimeout, proxyCreated)
	}

	redisCreated := len(redisEndpoints) > 0 && payload.Redis == nil
	if redisCreated {
		payload.Redis = &probeconfig.ProbeRedisConfig{}
	}
	if payload.Redis != nil {
		applyIntervalOverride(&payload.Redis.Interval, &payload.Redis.Timeout,
			spec.HarvestInterval, spec.HarvestTimeout, defInterval, defTimeout, redisCreated)
	}

	for name := range extraEndpoints {
		norm := dbtype.NormalizeBlockName(name)
		cred, ok := payload.Harvesters[norm]
		if !ok {
			cred = probeconfig.ProbeHarvesterConfig{}
		}
		applyIntervalOverride(&cred.Interval, &cred.Timeout,
			spec.HarvestInterval, spec.HarvestTimeout, defInterval, defTimeout, !ok)
		if payload.Harvesters == nil {
			payload.Harvesters = make(map[string]probeconfig.ProbeHarvesterConfig)
		}
		payload.Harvesters[norm] = cred
	}
}

// applyIntervalOverride sets spec interval/timeout on the block when non-empty, and fills
// defaults for newly created empty blocks that still have no interval/timeout.
func applyIntervalOverride(
	interval, timeout *string,
	specInterval, specTimeout, defInterval, defTimeout string,
	newEmptyBlock bool,
) {
	if specInterval != "" {
		*interval = specInterval
	}
	if specTimeout != "" {
		*timeout = specTimeout
	}
	if newEmptyBlock {
		if *interval == "" {
			*interval = defInterval
		}
		if *timeout == "" {
			*timeout = defTimeout
		}
	}
}

// warnLocalProxyAdminWithoutCredentials reports admin endpoints without usable credentials.
func warnLocalProxyAdminWithoutCredentials(
	endpoints []DbEndpointConfig, block *probeconfig.ProbeProxyAdminConfig,
) {
	if block != nil && block.User != "" {
		return
	}
	for _, ep := range endpoints {
		if ep.User == "" {
			logger.Warn("mysql-proxy admin port has no credentials, ip: %s, admin_ports: %v",
				ep.Ip, ep.AdminPorts)
		}
	}
}
