package atomredis

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/redisconf"
)

const upgradeStopMarkerFileName = ".dbactuator_upgrade_stop_marker.json"

// upgradeStopMarker records that the current Bamboo workflow node validated and initiated
// stopping a local Redis storage port during redis_version_update, together with its
// pre-stop replication snapshot so a retry of the exact same node can resume safely if
// the instance finished exiting after a previous stop timeout.
type upgradeStopMarker struct {
	RootID       string       `json:"root_id"`
	NodeID       string       `json:"node_id"`
	UID          string       `json:"uid"`
	Port         int          `json:"port"`
	TargetPkg    string       `json:"target_pkg"`
	Role         string       `json:"role"`
	ReplSnapshot replSnapshot `json:"repl_snapshot"`
	StoppedAt    string       `json:"stopped_at"`
}

func stopMarkerPath(port int) string {
	if confFile, err := redisconf.ConfFileOf(port); err == nil && confFile != "" {
		return filepath.Join(filepath.Dir(confFile), upgradeStopMarkerFileName)
	}
	return filepath.Join(consts.GetRedisDataDir(), "redis", strconv.Itoa(port), upgradeStopMarkerFileName)
}

func (job *RedisVersionUpdate) writeStopMarker(port int) error {
	if job.runtime == nil {
		return nil
	}
	rootID := strings.TrimSpace(job.runtime.RootID)
	nodeID := strings.TrimSpace(job.runtime.NodeID)
	if rootID == "" || nodeID == "" {
		if job.runtime.Logger != nil {
			job.runtime.Logger.Warn(
				"port(%d) skip writing upgrade stop marker: runtime root_id(%q) or node_id(%q) is empty",
				port, job.runtime.RootID, job.runtime.NodeID)
		}
		return nil
	}
	marker := upgradeStopMarker{
		RootID:       rootID,
		NodeID:       nodeID,
		UID:          strings.TrimSpace(job.runtime.UID),
		Port:         port,
		TargetPkg:    job.params.GePkgBaseName(),
		Role:         job.params.Role,
		ReplSnapshot: job.replSnapshots[port],
		StoppedAt:    time.Now().Format(time.RFC3339),
	}
	data, err := json.MarshalIndent(marker, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal stop marker for port(%d) failed: %w", port, err)
	}
	data = append(data, '\n')

	markerPath := stopMarkerPath(port)
	dir := filepath.Dir(markerPath)
	tmpFile, err := os.CreateTemp(dir, ".dbactuator_upgrade_stop_marker.*.tmp")
	if err != nil {
		return fmt.Errorf("create temp stop marker in %s for port(%d) failed: %w", dir, port, err)
	}
	tmpPath := tmpFile.Name()
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	if _, err = tmpFile.Write(data); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("write temp stop marker(%s) for port(%d) failed: %w", tmpPath, port, err)
	}
	if err = tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("sync temp stop marker(%s) for port(%d) failed: %w", tmpPath, port, err)
	}
	if err = tmpFile.Close(); err != nil {
		return fmt.Errorf("close temp stop marker(%s) for port(%d) failed: %w", tmpPath, port, err)
	}
	if err = os.Chmod(tmpPath, 0644); err != nil {
		return fmt.Errorf("chmod temp stop marker(%s) for port(%d) failed: %w", tmpPath, port, err)
	}
	if err = os.Rename(tmpPath, markerPath); err != nil {
		return fmt.Errorf("rename stop marker(%s -> %s) for port(%d) failed: %w", tmpPath, markerPath, port, err)
	}
	cleanupTmp = false
	if job.runtime.Logger != nil {
		job.runtime.Logger.Info("port(%d) wrote upgrade stop marker(%s) root_id=%s node_id=%s",
			port, markerPath, marker.RootID, marker.NodeID)
	}
	return nil
}

func (job *RedisVersionUpdate) loadMatchingStopMarker(port int) (*upgradeStopMarker, bool, error) {
	if job.runtime == nil {
		return nil, false, nil
	}
	rootID := strings.TrimSpace(job.runtime.RootID)
	nodeID := strings.TrimSpace(job.runtime.NodeID)
	if rootID == "" || nodeID == "" {
		return nil, false, nil
	}
	markerPath := stopMarkerPath(port)
	raw, err := os.ReadFile(markerPath)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, false, nil
		}
		return nil, false, fmt.Errorf("read stop marker(%s) for port(%d) failed: %w", markerPath, port, err)
	}
	var marker upgradeStopMarker
	if err = json.Unmarshal(raw, &marker); err != nil {
		return nil, false, fmt.Errorf("parse stop marker(%s) for port(%d) failed: %w", markerPath, port, err)
	}
	if marker.RootID != rootID || marker.NodeID != nodeID || marker.Port != port {
		if job.runtime.Logger != nil {
			job.runtime.Logger.Warn(
				"port(%d) ignoring stop marker(%s): identity mismatch (marker=%s/%s/%d current=%s/%s/%d)",
				port, markerPath, marker.RootID, marker.NodeID, marker.Port, rootID, nodeID, port)
		}
		return nil, false, nil
	}
	return &marker, true, nil
}

func (job *RedisVersionUpdate) removeStopMarker(port int) {
	markerPath := stopMarkerPath(port)
	if err := os.Remove(markerPath); err != nil && !os.IsNotExist(err) {
		if job.runtime != nil && job.runtime.Logger != nil {
			job.runtime.Logger.Warn("port(%d) remove stop marker(%s) failed,err:%v", port, markerPath, err)
		}
	}
}
